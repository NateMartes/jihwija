from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from click.testing import CliRunner

from jihwija.cli import main
from jihwija.commands import init
from jihwija.lib.ansible.inventory import inventory_all, inventory_hosts, validate_networks
from jihwija.lib.errors import NetworkError
from jihwija.lib.io.env import parse_env
from jihwija.lib.io.file import load_yaml, write_yaml


class InitInventoryTests(TestCase):
    def setUp(self) -> None:
        """Build a fresh, already parsed Ansible inventory for each test."""
        self.inventory = {
            "all": {
                "vars": {
                    "ansible_user": "operator",
                    "k3s_lan_cidr": "192.168.10.0/24",
                },
                "children": {
                    "controller": {
                        "hosts": {
                            "server": {"ansible_host": "192.168.10.10", "k3s_host": True},
                        },
                    },
                    "workers": {
                        "hosts": {
                            "worker": {"ansible_host": "192.168.10.11", "is_desktop_node": True},
                        },
                    },
                },
            },
        }

    def test_valid_grouped_inventory(self) -> None:
        """Accept hosts in separate groups on the LAN defined by the inventory."""
        hosts = inventory_hosts(self.inventory)
        settings = init.configuration_defaults({}, inventory_all(self.inventory)["vars"])

        self.assertEqual(set(hosts), {"server", "worker"})
        validate_networks(settings, hosts)

    def test_duplicate_host_address(self) -> None:
        """Reject two hosts in different groups that share a LAN address."""
        hosts = inventory_hosts(self.inventory)
        hosts["worker"]["ansible_host"] = hosts["server"]["ansible_host"]
        settings = init.configuration_defaults({}, inventory_all(self.inventory)["vars"])

        with self.assertRaisesRegex(NetworkError, "share address"):
            validate_networks(settings, hosts)

    def test_overlapping_networks(self) -> None:
        """Reject a pod network that overlaps the inventory LAN."""
        variables = inventory_all(self.inventory)["vars"]
        variables["k3s_cluster_cidr"] = "192.168.10.0/25"
        settings = init.configuration_defaults({}, variables)

        with self.assertRaisesRegex(NetworkError, "must not overlap"):
            validate_networks(settings, inventory_hosts(self.inventory))

    def test_init_writes_cluster_files(self) -> None:
        """Run init and inspect the generated files in a temporary root."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.yml"
            env_file = root / "etc" / "jihwija.env"
            write_yaml(source, self.inventory)

            with patch.object(init, "require_root"), patch.object(init, "preflight_host") as preflight:
                result = CliRunner().invoke(
                    main,
                    ["init", str(source)],
                    input="\n",
                    env={"JIHWIJA_ROOT": str(root), "JIHWIJA_ENV_FILE": str(env_file)},
                )

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Default SSH user [operator]", result.output)
            preflight.assert_has_calls([
                call("192.168.10.10", "operator", require_amd64=True),
                call("192.168.10.11", "operator", require_amd64=False),
            ])
            inventory = load_yaml(root / "ansible" / "inventory.yml")
            hosts = inventory_hosts(inventory)
            self.assertTrue(hosts["server"]["is_jihwija_service_node"])
            self.assertTrue(hosts["worker"]["is_desktop_node"])
            self.assertEqual(inventory["all"]["vars"]["ansible_user"], "operator")
            self.assertNotIn("k3s_lan_cidr", inventory["all"]["vars"])
            settings = load_yaml(root / "ansible" / "group_vars" / "all.yml")
            self.assertEqual(settings["k3s_lan_cidr"], "192.168.10.0/24")
            self.assertEqual(parse_env(env_file)["ARGO_HOSTNAME"], "argo.192.168.10.10.sslip.io")
            self.assertEqual(load_yaml(source), self.inventory)
