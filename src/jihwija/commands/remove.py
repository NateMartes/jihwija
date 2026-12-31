from __future__ import annotations

import subprocess

import click

from jihwija.lib import paths
from jihwija.lib.ansible.common import run_ansible_playbook
from jihwija.lib.ansible.inventory import inventory_hosts, remove_host
from jihwija.lib.common import require_root
from jihwija.lib.errors import ConfigurationError, InventoryError, JihwijaError
from jihwija.lib.io.file import load_yaml, write_yaml
from jihwija.lib.io.logging import logger
from jihwija.lib.io.stdin import prompt_bool
from jihwija.lib.kubernetes.common import kubectl


def remove_node(
    hostname: str,
    *,
    yes: bool = False,
    delete_emptydir_data: bool = False,
    drain_timeout: str = "10m",
) -> None:
    """Drain, uninstall, delete and uninventory a K3s worker node."""
    if not paths.inventory_path().exists():
        raise ConfigurationError("Run `jihwija init INVENTORY` first.")
    inventory = load_yaml(paths.inventory_path())
    hosts = inventory_hosts(inventory)
    variables = hosts.get(hostname)
    if variables is None:
        # A prior run may already have completed the inventory step.
        result = kubectl("get", "node", hostname, capture=True, check=False)
        if result.returncode != 0:
            logger.info("Node %s is already absent from the cluster and inventory.", hostname)
            return
        raise InventoryError(f"Node {hostname!r} is not in the inventory.")

    protected = []
    if variables.get("k3s_host"):
        protected.append("K3s server")
    if variables.get("is_default_gateway"):
        protected.append("default gateway")
    if variables.get("is_jihwija_service_node"):
        protected.append("Jihwija service node")
    if protected:
        raise InventoryError(
            f"Refusing to remove protected node {hostname}: {', '.join(protected)}."
        )

    logger.info("Node:       %s", hostname)
    logger.info("Address:    %s", variables.get("ansible_host"))
    logger.info("Action:     cordon, drain, uninstall K3s agent, delete node, remove inventory entry")
    if not yes and not prompt_bool("Continue?", False):
        logger.info("Cancelled.")
        return

    try:
        exists = kubectl("get", "node", hostname, capture=True, check=False).returncode == 0
        if exists:
            kubectl("cordon", hostname)
            drain = [
                "drain", hostname, "--ignore-daemonsets", f"--timeout={drain_timeout}",
            ]
            if delete_emptydir_data:
                drain.append("--delete-emptydir-data")
            kubectl(*drain)

        # The playbook is idempotent and tolerates an agent that was already uninstalled.
        run_ansible_playbook("remove-k3s-node.yml", ["--limit", hostname])
        kubectl("delete", "node", hostname, "--ignore-not-found")
    except subprocess.CalledProcessError as exc:
        raise JihwijaError(
            f"{exc}\nThe inventory entry was retained unless all removal stages completed. "
            "Rerun the command to resume safely."
        ) from exc

    remove_host(inventory, hostname)
    backup = write_yaml(paths.inventory_path(), inventory)
    logger.info("Removed worker node %s.", hostname)
    if backup:
        logger.info("Previous inventory: %s", backup)
    kubectl("get", "nodes", "-o", "wide")


@click.group()
def remove() -> None:
    """Remove cluster resources."""


@remove.command()
@click.argument("hostname")
@click.option("--yes", is_flag=True, help="Skip destructive confirmation.")
@click.option("--delete-emptydir-data", is_flag=True,
              help="Permit deletion of temporary emptyDir Pod data while draining.")
@click.option("--drain-timeout", default="10m", show_default=True,
              help="Maximum time to wait for node drain.")
def node(
    hostname: str,
    yes: bool,
    delete_emptydir_data: bool,
    drain_timeout: str,
) -> None:
    """Drain and remove a K3s worker node."""
    require_root()
    try:
        remove_node(
            hostname,
            yes=yes,
            delete_emptydir_data=delete_emptydir_data,
            drain_timeout=drain_timeout,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise JihwijaError(str(exc)) from exc
