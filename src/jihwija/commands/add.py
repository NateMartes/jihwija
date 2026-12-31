from __future__ import annotations

import ipaddress
import subprocess

import click

from jihwija.lib import paths
from jihwija.lib.ansible.common import run_ansible_playbook
from jihwija.lib.ansible.inventory import (
    add_host,
    group_for_host,
    inventory_groups,
    inventory_hosts,
    preflight_host,
    remove_host,
    validate_networks,
)
from jihwija.lib.common import require_root
from jihwija.lib.errors import ConfigurationError, InventoryError, JihwijaError, NetworkError
from jihwija.lib.io.file import load_yaml, write_yaml
from jihwija.lib.io.logging import logger
from jihwija.lib.io.stdin import prompt
from jihwija.lib.kubernetes.common import kubectl
from jihwija.lib.nvidia.common import deploy_gpu_discovery


def add_node(
    hostname: str,
    ip_address: str,
    *,
    group: str | None = None,
    ansible_user: str | None = None,
    service_node: bool = False,
    desktop_node: bool = False,
    flannel_interface: str | None = None,
    dhcp_interface: str | None = None,
    dhcp_definition: str | None = None,
) -> None:
    """Validate, inventory and provision a K3s worker node."""
    if not paths.inventory_path().exists():
        raise ConfigurationError("Run `jihwija init INVENTORY` first.")
    inventory = load_yaml(paths.inventory_path())
    settings = load_yaml(paths.group_vars_path())
    hosts = inventory_hosts(inventory)

    try:
        address = str(ipaddress.ip_address(ip_address))
    except ValueError as exc:
        raise NetworkError(f"Invalid IP address: {ip_address!r}") from exc
    lan = ipaddress.ip_network(settings["k3s_lan_cidr"], strict=False)
    if ipaddress.ip_address(address) not in lan:
        raise NetworkError(f"Address {address} is outside the configured LAN {lan}.")

    existing = hosts.get(hostname)
    if existing and str(existing.get("ansible_host")) != address:
        raise InventoryError(f"Host {hostname!r} already uses {existing.get('ansible_host')}.")
    for name, variables in hosts.items():
        if name != hostname and str(variables.get("ansible_host")) == address:
            raise NetworkError(f"Address {address} is already used by {name!r}.")

    default_group = group_for_host(inventory, hostname)
    choices = ", ".join(sorted(name for name in inventory_groups(inventory) if name != "all"))
    resolved_group = group or prompt(
        f"Inventory group ({choices}; new names allowed)",
        default_group or "nodes",
    )
    global_user = inventory.get("all", {}).get("vars", {}).get("ansible_user", "")
    user = ansible_user or prompt("SSH user", str((existing or {}).get("ansible_user", global_user)))
    flannel = (
        flannel_interface
        if flannel_interface is not None
        else prompt(
            "Flannel interface (blank for automatic)",
            str((existing or {}).get("k3s_flannel_iface", "")),
        )
    )
    resolved_dhcp_interface = (
        dhcp_interface
        if dhcp_interface is not None
        else prompt(
            "DHCP interface (blank for automatic)",
            str((existing or {}).get("netplan_dhcp_interface", "")),
        )
    )
    resolved_dhcp_definition = (
        dhcp_definition
        if dhcp_definition is not None
        else prompt(
            "Netplan definition (blank for automatic)",
            str((existing or {}).get("netplan_dhcp_definition", "")),
        )
    )

    preflight_host(address, user, require_amd64=bool(service_node))
    variables = dict(existing or {})
    variables.update(ansible_host=address, ansible_user=user)
    for key, value in {
        "is_jihwija_service_node": service_node,
        "is_desktop_node": desktop_node,
        "k3s_flannel_iface": flannel,
        "netplan_dhcp_interface": resolved_dhcp_interface,
        "netplan_dhcp_definition": resolved_dhcp_definition,
    }.items():
        if value not in (False, "", None):
            variables[key] = value
        else:
            variables.pop(key, None)

    if existing:
        remove_host(inventory, hostname)
    add_host(inventory, resolved_group, hostname, variables)
    validate_networks(settings, inventory_hosts(inventory))
    backup = write_yaml(paths.inventory_path(), inventory)
    logger.info("Saved worker %s (%s) in group %s.", hostname, address, resolved_group)
    if backup:
        logger.info("Previous inventory: %s", backup)

    try:
        run_ansible_playbook("setup-k3s.yml")
        # Reconcile GPU discovery as part of every worker join.
        deploy_gpu_discovery()
    except (JihwijaError, subprocess.CalledProcessError) as exc:
        raise JihwijaError(
            "K3s provisioning failed; the inventory entry was retained as desired state. "
            "Rerun this command or `jihwija install k3s`."
        ) from exc
    kubectl("get", "nodes", "-o", "wide")


@click.group()
def add() -> None:
    """Add cluster resources."""


@add.command()
@click.argument("hostname")
@click.argument("ip_address", metavar="IP")
@click.option("--group", help="Inventory group for the worker.")
@click.option("--ansible-user", help="SSH user for Ansible.")
@click.option("--service-node", is_flag=True,
              help="Run Jihwija services on this worker.")
@click.option("--desktop-node", is_flag=True,
              help="Mark this worker as a desktop node.")
@click.option("--flannel-interface", help="Override the Flannel interface for this worker.")
@click.option("--dhcp-interface", help="Override the DHCP interface for this worker.")
@click.option("--dhcp-definition", help="Override the Netplan DHCP definition for this worker.")
def node(
    hostname: str,
    ip_address: str,
    group: str | None,
    ansible_user: str | None,
    service_node: bool,
    desktop_node: bool,
    flannel_interface: str | None,
    dhcp_interface: str | None,
    dhcp_definition: str | None,
) -> None:
    """Add and provision a K3s worker node."""
    require_root()
    try:
        add_node(
            hostname,
            ip_address,
            group=group,
            ansible_user=ansible_user,
            service_node=service_node,
            desktop_node=desktop_node,
            flannel_interface=flannel_interface,
            dhcp_interface=dhcp_interface,
            dhcp_definition=dhcp_definition,
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise JihwijaError(str(exc)) from exc
