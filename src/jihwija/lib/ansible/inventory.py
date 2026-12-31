import ipaddress
import re
import subprocess
from typing import Iterator

from jihwija.lib.common import operator_command
from jihwija.lib.errors import InventoryError, NetworkError, PreflightError


def inventory_all(inventory: dict) -> dict:
    """Return the inventory's all group, creating it when absent."""
    all_group = inventory.setdefault("all", {})
    if not isinstance(all_group, dict):
        raise InventoryError("Inventory 'all' group must be a mapping.")
    return all_group


def iter_groups(group: dict, name: str = "all") -> Iterator[tuple[str, dict]]:
    """Yield each group and its descendants in inventory order."""
    yield name, group
    children = group.get("children", {}) or {}
    if not isinstance(children, dict):
        raise InventoryError(f"Group {name!r} children must be a mapping.")
    for child_name, child in children.items():
        if not isinstance(child, dict):
            raise InventoryError(f"Group {child_name!r} must be a mapping.")
        yield from iter_groups(child, child_name)


def inventory_groups(inventory: dict) -> dict[str, dict]:
    """Index the inventory groups by name."""
    return dict(iter_groups(inventory_all(inventory)))


def inventory_hosts(inventory: dict) -> dict[str, dict]:
    """Collect host variables across groups and reject conflicting definitions."""
    result: dict[str, dict] = {}
    for _, group in iter_groups(inventory_all(inventory)):
        hosts = group.get("hosts", {}) or {}
        if not isinstance(hosts, dict):
            raise InventoryError("Inventory hosts entries must be mappings.")
        for hostname, variables in hosts.items():
            variables = variables or {}
            if not isinstance(variables, dict):
                raise InventoryError(f"Variables for {hostname!r} must be a mapping.")
            if hostname in result and result[hostname] != variables:
                raise InventoryError(f"Host {hostname!r} has conflicting definitions.")
            result[hostname] = variables
    return result


def group_for_host(inventory: dict, hostname: str) -> str | None:
    """Return the first group containing the host, or None if absent."""
    for name, group in iter_groups(inventory_all(inventory)):
        if hostname in (group.get("hosts", {}) or {}):
            return name
    return None


def add_host(inventory: dict, group_name: str, hostname: str, variables: dict) -> None:
    """Add a host and its variables to the named inventory group."""
    groups = inventory_groups(inventory)
    if group_name == "all":
        group = inventory_all(inventory)
    elif group_name in groups:
        group = groups[group_name]
    else:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", group_name):
            raise InventoryError(f"Invalid inventory group name: {group_name!r}")
        group = inventory_all(inventory).setdefault("children", {}).setdefault(
            group_name, {}
        )
    group.setdefault("hosts", {})[hostname] = variables


def remove_host(inventory: dict, hostname: str) -> bool:
    """Remove the host from all inventory groups and report whether it was present."""
    removed = False
    for _, group in iter_groups(inventory_all(inventory)):
        hosts = group.get("hosts", {}) or {}
        if hostname in hosts:
            del hosts[hostname]
            removed = True
    return removed


def validate_networks(settings: dict, hosts: dict[str, dict]) -> None:
    """Check that the IPv4 networks are disjoint and every host has a unique LAN address."""
    try:
        lan = ipaddress.ip_network(settings["k3s_lan_cidr"], strict=False)
        pods = ipaddress.ip_network(settings["k3s_cluster_cidr"], strict=False)
        services = ipaddress.ip_network(settings["k3s_service_cidr"], strict=False)
    except (KeyError, ValueError) as exc:
        raise NetworkError(f"Invalid cluster network: {exc}") from exc
    if lan.version != 4 or pods.version != 4 or services.version != 4:
        raise NetworkError("Jihwija currently requires IPv4 cluster networks.")
    if lan.overlaps(pods) or lan.overlaps(services) or pods.overlaps(services):
        raise NetworkError("LAN, Pod, and Service networks must not overlap.")
    seen: dict[str, str] = {}
    for hostname, variables in hosts.items():
        address = variables.get("ansible_host")
        if not address:
            raise NetworkError(f"Host {hostname!r} has no ansible_host.")
        try:
            ip = ipaddress.ip_address(str(address))
        except ValueError as exc:
            raise NetworkError(
                f"Host {hostname!r} ansible_host must be an IP address: {address!r}"
            ) from exc
        if ip not in lan:
            raise NetworkError(f"Host {hostname!r} address {ip} is outside {lan}.")
        if str(ip) in seen:
            raise NetworkError(
                f"Hosts {seen[str(ip)]!r} and {hostname!r} share address {ip}."
            )
        seen[str(ip)] = hostname


def preflight_host(address: str, user: str, *, require_amd64: bool = False) -> str:
    """Check SSH, architecture and sudo access, then return the node architecture."""
    setup = [
        "ansible", "all", "-i", f"{address},", "-u", user,
        "-m", "setup", "-a", "filter=ansible_architecture",
    ]
    setup, env = operator_command(setup)
    result = subprocess.run(setup, text=True, capture_output=True, env=env)
    if result.returncode != 0:
        raise PreflightError(f"SSH/fact preflight failed for {address}:\n{result.stderr or result.stdout}")
    architecture = "amd64" if any(value in result.stdout for value in ('"x86_64"', '"amd64"')) else "other"
    if require_amd64 and architecture != "amd64":
        raise PreflightError(f"Jihwija service node {address} must use AMD64 for Harbor.")

    become = [
        "ansible", "all", "-i", f"{address},", "-u", user,
        "-b", "-m", "command", "-a", "true",
    ]
    become, env = operator_command(become)
    result = subprocess.run(become, text=True, capture_output=True, env=env)
    if result.returncode != 0:
        raise PreflightError(f"Remote sudo preflight failed for {address}:\n{result.stderr or result.stdout}")
    return architecture
