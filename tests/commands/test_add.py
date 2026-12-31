from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from click.testing import CliRunner

from jihwija.cli import main
from jihwija.commands import add
from jihwija.lib.ansible.inventory import group_for_host, inventory_hosts
from jihwija.lib.io.file import load_yaml, write_yaml

INVENTORY = {
    "all": {
        "vars": {"ansible_user": "operator"},
        "children": {
            "controller": {"hosts": {"server": {"ansible_host": "192.168.10.10", "k3s_host": True}}},
            "workers": {"hosts": {"worker-1": {"ansible_host": "192.168.10.11"}}},
        },
    },
}

SETTINGS = {
    "k3s_lan_cidr": "192.168.10.0/24",
    "k3s_cluster_cidr": "10.244.0.0/16",
    "k3s_service_cidr": "10.43.0.0/16",
}


def project(root: Path, *, inventory: dict | None = INVENTORY) -> Path:
    """Create a project root with initialized inventory and group vars."""
    if inventory is not None:
        write_yaml(root / "ansible" / "inventory.yml", inventory, backup=False)
        write_yaml(root / "ansible" / "group_vars" / "all.yml", SETTINGS, backup=False)
    return root


class AddNodeTests(TestCase):
    def invoke(self, root: Path, *args: str, input: str | None = None):
        """Run `jihwija add node` against a temporary project root."""
        with patch.object(add, "require_root"):
            return CliRunner().invoke(
                main, ["add", "node", *args], input=input, env={"JIHWIJA_ROOT": str(root)},
            )

    def test_requires_inventory(self) -> None:
        """Refuse to add a node before `jihwija init` has written an inventory."""
        with TemporaryDirectory() as directory, \
                patch.object(add, "preflight_host") as preflight:
            result = self.invoke(project(Path(directory), inventory=None), "worker-2", "192.168.10.12")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("ConfigurationError: Run `jihwija init INVENTORY` first.", result.output)
        preflight.assert_not_called()

    def test_rejects_address_outside_lan(self) -> None:
        """Reject a node IP that is not inside the configured LAN."""
        with TemporaryDirectory() as directory:
            result = self.invoke(project(Path(directory)), "worker-2", "10.0.0.5")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("NetworkError: Address 10.0.0.5 is outside the configured LAN", result.output)

    def test_rejects_conflicting_hostname_or_ip(self) -> None:
        """Reject an existing hostname with a new IP or a duplicate IP."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            mismatch = self.invoke(root, "worker-1", "192.168.10.12")
            duplicate = self.invoke(root, "worker-2", "192.168.10.11")

        self.assertEqual(mismatch.exit_code, 1)
        self.assertIn("InventoryError: Host 'worker-1' already uses 192.168.10.11.", mismatch.output)
        self.assertEqual(duplicate.exit_code, 1)
        self.assertIn("NetworkError: Address 192.168.10.11 is already used by 'worker-1'.", duplicate.output)

    def test_adds_and_provisions_worker_with_options(self) -> None:
        """Save the worker to inventory, run setup-k3s, reconcile GPU discovery and list nodes."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            with patch.object(add, "preflight_host") as preflight, \
                    patch.object(add, "run_ansible_playbook") as playbook, \
                    patch.object(add, "deploy_gpu_discovery") as gpu, \
                    patch.object(add, "kubectl") as kubectl:
                result = self.invoke(
                    root,
                    "worker-2", "192.168.10.12",
                    "--group", "workers",
                    "--ansible-user", "alice",
                    "--service-node",
                    "--flannel-interface", "eth0",
                    "--dhcp-interface", "",
                    "--dhcp-definition", "",
                )

            self.assertEqual(result.exit_code, 0, result.output)
            preflight.assert_called_once_with("192.168.10.12", "alice", require_amd64=True)
            playbook.assert_called_once_with("setup-k3s.yml")
            gpu.assert_called_once_with()
            kubectl.assert_called_once_with("get", "nodes", "-o", "wide")

            saved = load_yaml(root / "ansible" / "inventory.yml")
            hosts = inventory_hosts(saved)
            self.assertEqual(group_for_host(saved, "worker-2"), "workers")
            self.assertEqual(hosts["worker-2"], {
                "ansible_host": "192.168.10.12",
                "ansible_user": "alice",
                "is_jihwija_service_node": True,
                "k3s_flannel_iface": "eth0",
            })

    def test_prompts_for_defaults_when_options_omitted(self) -> None:
        """Use prompted defaults when no flags are supplied."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            with patch.object(add, "preflight_host") as preflight, \
                    patch.object(add, "run_ansible_playbook"), \
                    patch.object(add, "deploy_gpu_discovery"), \
                    patch.object(add, "kubectl"):
                # group, user, flannel, dhcp iface, dhcp def
                result = self.invoke(root, "worker-2", "192.168.10.12", input="\n\n\n\n\n")

            self.assertEqual(result.exit_code, 0, result.output)
            preflight.assert_called_once_with("192.168.10.12", "operator", require_amd64=False)
            saved = load_yaml(root / "ansible" / "inventory.yml")
            self.assertEqual(group_for_host(saved, "worker-2"), "nodes")
            self.assertEqual(inventory_hosts(saved)["worker-2"], {
                "ansible_host": "192.168.10.12",
                "ansible_user": "operator",
            })

    def test_retains_inventory_when_provisioning_fails(self) -> None:
        """Keep the saved worker entry and report recovery steps if Ansible fails."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            with patch.object(add, "preflight_host"), \
                    patch.object(add, "run_ansible_playbook",
                                 side_effect=CalledProcessError(2, "ansible-playbook")), \
                    patch.object(add, "deploy_gpu_discovery") as gpu, \
                    patch.object(add, "kubectl") as kubectl:
                result = self.invoke(
                    root,
                    "worker-2", "192.168.10.12",
                    "--group", "workers",
                    "--ansible-user", "operator",
                    "--flannel-interface", "",
                    "--dhcp-interface", "",
                    "--dhcp-definition", "",
                )

            self.assertEqual(result.exit_code, 1)
            self.assertIn("inventory entry was retained", result.output)
            gpu.assert_not_called()
            kubectl.assert_not_called()
            saved = load_yaml(root / "ansible" / "inventory.yml")
            self.assertIn("worker-2", inventory_hosts(saved))
