from itertools import chain, repeat
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from click.testing import CliRunner

from jihwija.cli import main
from jihwija.commands import install
from jihwija.lib.errors import ConfigurationError, JihwijaError
from jihwija.lib.kubernetes import services
from jihwija.lib.nvidia import common as nvidia


def project(root: Path, *, inventory: bool = True, nvidia: bool = True) -> Path:
    """Create the minimal project layout install k3s reads."""
    if inventory:
        (root / "ansible").mkdir()
        (root / "ansible" / "inventory.yml").write_text("all: {}\n")
    (root / "jihwija-services").mkdir()
    resources = ["namespace.yaml", *(["nvidia-device-plugin.yaml"] if nvidia else [])]
    (root / "jihwija-services" / "kustomization.yaml").write_text(
        "resources:\n" + "".join(f"  - {resource}\n" for resource in resources)
    )
    return root


class InstallK3sTests(TestCase):
    def invoke(self, root: Path):
        """Run `jihwija install k3s` against a temporary project root."""
        return CliRunner().invoke(main, ["install", "k3s"], env={"JIHWIJA_ROOT": str(root)})

    def test_requires_inventory(self) -> None:
        """Refuse to install before `jihwija init` has written an inventory."""
        with TemporaryDirectory() as directory, patch.object(install, "require_root"), \
                patch.object(install, "run_ansible_playbook") as playbook:
            result = self.invoke(project(Path(directory), inventory=False))

        self.assertEqual(result.exit_code, 1)
        self.assertIn("jihwija init INVENTORY", result.output)
        playbook.assert_not_called()

    def test_installs_k3s_and_gpu_discovery(self) -> None:
        """Run the playbook, apply GPU discovery, wait for it and list the nodes."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            with patch.object(install, "require_root"), \
                    patch.object(install, "run_ansible_playbook") as playbook, \
                    patch.object(nvidia, "wait_for_workloads") as wait, \
                    patch.object(nvidia, "kubectl") as apply, \
                    patch.object(install, "kubectl") as kubectl:
                result = self.invoke(root)

        self.assertEqual(result.exit_code, 0, result.output)
        playbook.assert_called_once_with("setup-k3s.yml")
        manifest = root / "jihwija-services" / "nvidia-device-plugin.yaml"
        apply.assert_called_once_with("apply", "-f", str(manifest))
        kubectl.assert_called_once_with("get", "nodes", "-o", "wide")
        wait.assert_called_once_with(
            "nvidia", "nvidia-device-plugin", "app.kubernetes.io/instance=nvidia-device-plugin", "10m",
        )

    def test_skips_disabled_gpu_discovery(self) -> None:
        """Leave GPU discovery alone when the service is disabled."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory), nvidia=False)
            with patch.object(install, "require_root"), \
                    patch.object(install, "run_ansible_playbook"), \
                    patch.object(nvidia, "wait_for_workloads") as wait, \
                    patch.object(nvidia, "kubectl") as apply, \
                    patch.object(install, "kubectl") as kubectl:
                result = self.invoke(root)

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Skipping disabled service: nvidia", result.output)
        apply.assert_not_called()
        kubectl.assert_called_once_with("get", "nodes", "-o", "wide")
        wait.assert_not_called()

    def test_reports_failures(self) -> None:
        """Turn a failed playbook into a CLI error without deploying services."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            with patch.object(install, "require_root"), \
                    patch.object(install, "run_ansible_playbook",
                                 side_effect=CalledProcessError(2, "ansible-playbook")), \
                    patch.object(install, "deploy_gpu_discovery") as deploy:
                result = self.invoke(root)

        self.assertEqual(result.exit_code, 1)
        self.assertIn("returned non-zero exit status 2", result.output)
        deploy.assert_not_called()


class WaitForWorkloadsTests(TestCase):
    def test_parse_duration(self) -> None:
        """Accept kubectl-style durations and reject anything else."""
        self.assertEqual(services.parse_duration("90"), 90)
        self.assertEqual(services.parse_duration("10m"), 600)
        self.assertEqual(services.parse_duration("1h"), 3600)
        with self.assertRaises(ConfigurationError):
            services.parse_duration("10 minutes")

    def test_waits_for_workloads_then_rollouts(self) -> None:
        """Poll until the controllers exist, then check each rollout."""
        listings = iter(["", "daemonset.apps/nvidia-device-plugin\n"])

        def kubectl(*args, capture=False):
            if args[0] == "get":
                return SimpleNamespace(stdout=next(listings))
            return SimpleNamespace(stdout="")

        with patch.object(services, "kubectl", side_effect=kubectl) as mocked, \
                patch.object(services.time, "sleep"):
            services.wait_for_workloads("nvidia", "nvidia-device-plugin", "app=x", "10m")

        mocked.assert_called_with(
            "rollout", "status", "daemonset.apps/nvidia-device-plugin",
            "-n", "nvidia-device-plugin", "--timeout=10m",
        )

    def test_times_out_without_workloads(self) -> None:
        """Fail once the deadline passes with no controllers found."""
        clock = chain([0.0], repeat(700.0))
        with patch.object(services, "kubectl", return_value=SimpleNamespace(stdout="")), \
                patch.object(services.time, "sleep"), \
                patch.object(services.time, "monotonic", side_effect=lambda: next(clock)):
            with self.assertRaisesRegex(JihwijaError, "0 of 1 expected nvidia"):
                services.wait_for_workloads("nvidia", "nvidia-device-plugin", "app=x", "10m")
