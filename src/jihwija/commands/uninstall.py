from __future__ import annotations

import subprocess

import click

from jihwija.lib import paths
from jihwija.lib.ansible.common import run_ansible_playbook
from jihwija.lib.ansible.inventory import inventory_hosts
from jihwija.lib.common import require_root
from jihwija.lib.errors import ConfigurationError, InventoryError, JihwijaError
from jihwija.lib.io.file import load_yaml
from jihwija.lib.io.logging import logger
from jihwija.lib.io.stdin import prompt_bool


def uninstall_k3s(yes: bool) -> None:
    """Confirm, then remove K3s and its local state from every inventory node."""
    if not paths.inventory_path().exists():
        raise ConfigurationError("Run `jihwija init INVENTORY` first.")
    hosts = inventory_hosts(load_yaml(paths.inventory_path()))
    if not hosts:
        raise InventoryError("The inventory contains no hosts.")

    logger.info("K3s full-cluster uninstall")
    logger.info("--------------------------")
    logger.info("Nodes: %s", ", ".join(sorted(hosts)))
    logger.info("Removes: K3s server and agents, cluster state, local K3s storage, CNI state, "
                "and residual networking")
    logger.info("Preserves: Jihwija inventory, settings, secrets, and managed-user state")
    if not yes and not prompt_bool("Uninstall K3s from every listed node?", False):
        logger.info("Cancelled.")
        return

    run_ansible_playbook("remove-k3s.yml")
    logger.info("K3s was removed from every inventory node.")
    logger.info("Run `sudo jihwija install k3s` to build the cluster again.")


@click.group()
def uninstall() -> None:
    """Uninstall cluster components."""


@uninstall.command()
@click.option("--yes", is_flag=True, help="Skip destructive confirmation.")
def k3s(yes: bool) -> None:
    """Remove K3s from every inventory node.

    Removes the K3s server and agents, cluster state, local K3s storage, CNI
    state and residual K3s networking. The Jihwija inventory, settings,
    secrets and managed-user state are preserved.
    """
    require_root()
    try:
        uninstall_k3s(yes)
    except subprocess.CalledProcessError as exc:
        raise JihwijaError(str(exc)) from exc
