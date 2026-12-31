from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from click.testing import CliRunner

from jihwija.cli import main
from jihwija.commands import uninstall
from jihwija.lib.io.file import write_yaml

INVENTORY = {
    "all": {
        "children": {
            "controller": {"hosts": {"server": {"ansible_host": "192.168.10.10", "k3s_host": True}}},
            "workers": {"hosts": {"worker": {"ansible_host": "192.168.10.11"}}},
        },
    },
}


def project(root: Path, inventory: dict | None = INVENTORY) -> Path:
    """Create a project root, optionally containing an initialized inventory."""
    if inventory is not None:
        write_yaml(root / "ansible" / "inventory.yml", inventory)
    return root


class UninstallK3sTests(TestCase):
    def invoke(self, root: Path, *args: str, input: str | None = None):
        """Run `jihwija uninstall k3s` against a temporary project root."""
        with patch.object(uninstall, "require_root"):
            return CliRunner().invoke(
                main, ["uninstall", "k3s", *args], input=input, env={"JIHWIJA_ROOT": str(root)},
            )

    def test_requires_inventory(self) -> None:
        """Refuse to uninstall before `jihwija init` has written an inventory."""
        with TemporaryDirectory() as directory, \
                patch.object(uninstall, "run_ansible_playbook") as playbook:
            result = self.invoke(project(Path(directory), None), "--yes")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("ConfigurationError: Run `jihwija init INVENTORY` first.", result.output)
        playbook.assert_not_called()

    def test_rejects_empty_inventory(self) -> None:
        """Refuse to run the playbook against an inventory without hosts."""
        with TemporaryDirectory() as directory, \
                patch.object(uninstall, "run_ansible_playbook") as playbook:
            result = self.invoke(project(Path(directory), {"all": {}}), "--yes")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("InventoryError: The inventory contains no hosts.", result.output)
        playbook.assert_not_called()

    def test_cancels_without_confirmation(self) -> None:
        """Leave the cluster alone when the operator declines or accepts the default."""
        for answer in ("\n", "n\n"):
            with self.subTest(answer=answer), TemporaryDirectory() as directory, \
                    patch.object(uninstall, "run_ansible_playbook") as playbook:
                result = self.invoke(project(Path(directory)), input=answer)

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Nodes: server, worker", result.output)
            self.assertIn("Cancelled.", result.output)
            playbook.assert_not_called()

    def test_uninstalls_after_confirmation(self) -> None:
        """Run the removal playbook once the operator confirms."""
        with TemporaryDirectory() as directory, \
                patch.object(uninstall, "run_ansible_playbook") as playbook:
            result = self.invoke(project(Path(directory)), input="y\n")

        self.assertEqual(result.exit_code, 0, result.output)
        playbook.assert_called_once_with("remove-k3s.yml")
        self.assertIn("K3s was removed from every inventory node.", result.output)

    def test_yes_skips_confirmation(self) -> None:
        """Run the removal playbook without prompting when --yes is supplied."""
        with TemporaryDirectory() as directory, \
                patch.object(uninstall, "run_ansible_playbook") as playbook:
            result = self.invoke(project(Path(directory)), "--yes")

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("[y/N]", result.output)
        playbook.assert_called_once_with("remove-k3s.yml")

    def test_reports_failures(self) -> None:
        """Turn a failed playbook into a CLI error."""
        with TemporaryDirectory() as directory, \
                patch.object(uninstall, "run_ansible_playbook",
                             side_effect=CalledProcessError(2, "ansible-playbook")):
            result = self.invoke(project(Path(directory)), "--yes")

        self.assertEqual(result.exit_code, 1)
        self.assertIn("returned non-zero exit status 2", result.output)
