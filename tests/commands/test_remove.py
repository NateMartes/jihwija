from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import call, patch

from click.testing import CliRunner

from jihwija.cli import main
from jihwija.commands import remove
from jihwija.lib.ansible.inventory import inventory_hosts
from jihwija.lib.io.file import load_yaml, write_yaml

INVENTORY = {
    "all": {
        "vars": {"ansible_user": "operator"},
        "children": {
            "controller": {
                "hosts": {
                    "server": {
                        "ansible_host": "192.168.10.10",
                        "k3s_host": True,
                        "is_jihwija_service_node": True,
                        "is_default_gateway": True,
                    },
                },
            },
            "workers": {
                "hosts": {
                    "worker-1": {"ansible_host": "192.168.10.11"},
                },
            },
        },
    },
}


def project(root: Path, *, inventory: dict | None = INVENTORY) -> Path:
    """Create a project root, optionally containing an initialized inventory."""
    if inventory is not None:
        write_yaml(root / "ansible" / "inventory.yml", inventory, backup=False)
    return root


class RemoveNodeTests(TestCase):
    def invoke(self, root: Path, *args: str, input: str | None = None):
        """Run `jihwija remove node` against a temporary project root."""
        with patch.object(remove, "require_root"):
            return CliRunner().invoke(
                main, ["remove", "node", *args], input=input, env={"JIHWIJA_ROOT": str(root)},
            )

    def test_requires_inventory(self) -> None:
        """Refuse to remove a node before `jihwija init` has written an inventory."""
        with TemporaryDirectory() as directory:
            result = self.invoke(project(Path(directory), inventory=None), "worker-1", "--yes")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("ConfigurationError: Run `jihwija init INVENTORY` first.", result.output)

    def test_already_absent_node_exits_cleanly(self) -> None:
        """Succeed when the node is absent from both inventory and cluster."""
        with TemporaryDirectory() as directory, \
                patch.object(remove, "kubectl", return_value=SimpleNamespace(returncode=1)):
            result = self.invoke(project(Path(directory)), "worker-2", "--yes")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("already absent from the cluster and inventory", result.output)

    def test_uninventoried_cluster_node_errors(self) -> None:
        """Fail when a node still exists in the cluster but is missing from inventory."""
        with TemporaryDirectory() as directory, \
                patch.object(remove, "kubectl", return_value=SimpleNamespace(returncode=0)):
            result = self.invoke(project(Path(directory)), "worker-2", "--yes")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("InventoryError: Node 'worker-2' is not in the inventory.", result.output)

    def test_refuses_protected_node(self) -> None:
        """Refuse to remove K3s server, gateway, or service nodes."""
        with TemporaryDirectory() as directory:
            result = self.invoke(project(Path(directory)), "server", "--yes")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("Refusing to remove protected node server", result.output)
        self.assertIn("K3s server", result.output)
        self.assertIn("default gateway", result.output)
        self.assertIn("Jihwija service node", result.output)

    def test_cancels_without_confirmation(self) -> None:
        """Leave the node untouched when the operator declines confirmation."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            with patch.object(remove, "kubectl") as kubectl, \
                    patch.object(remove, "run_ansible_playbook") as playbook:
                result = self.invoke(root, "worker-1", input="n\n")

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Cancelled.", result.output)
            kubectl.assert_not_called()
            playbook.assert_not_called()
            self.assertIn("worker-1", inventory_hosts(load_yaml(root / "ansible" / "inventory.yml")))

    def test_removes_worker_node(self) -> None:
        """Cordon, drain, uninstall agent, delete node, and remove it from inventory."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            with patch.object(remove, "kubectl", return_value=SimpleNamespace(returncode=0)) as kubectl, \
                    patch.object(remove, "run_ansible_playbook") as playbook:
                result = self.invoke(
                    root, "worker-1", "--yes", "--delete-emptydir-data", "--drain-timeout", "5m",
                )

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(kubectl.call_args_list, [
                call("get", "node", "worker-1", capture=True, check=False),
                call("cordon", "worker-1"),
                call("drain", "worker-1", "--ignore-daemonsets", "--timeout=5m", "--delete-emptydir-data"),
                call("delete", "node", "worker-1", "--ignore-not-found"),
                call("get", "nodes", "-o", "wide"),
            ])
            playbook.assert_called_once_with("remove-k3s-node.yml", ["--limit", "worker-1"])
            self.assertNotIn("worker-1", inventory_hosts(load_yaml(root / "ansible" / "inventory.yml")))

    def test_retains_inventory_on_failure(self) -> None:
        """Keep the inventory entry if the removal playbook fails."""
        with TemporaryDirectory() as directory:
            root = project(Path(directory))
            with patch.object(remove, "kubectl", return_value=SimpleNamespace(returncode=1)), \
                    patch.object(remove, "run_ansible_playbook",
                                 side_effect=CalledProcessError(2, "ansible-playbook")):
                result = self.invoke(root, "worker-1", "--yes")

            self.assertEqual(result.exit_code, 1)
            self.assertIn("inventory entry was retained", result.output)
            self.assertIn("worker-1", inventory_hosts(load_yaml(root / "ansible" / "inventory.yml")))
