from __future__ import annotations

import getpass
import ipaddress
import os
from pathlib import Path
from types import SimpleNamespace

import click

from jihwija.lib import paths
from jihwija.lib.ansible.inventory import (
    inventory_all,
    inventory_hosts,
    preflight_host,
    validate_networks,
)
from jihwija.lib.common import require_root
from jihwija.lib.config import INIT_DEFAULTS, default_hostnames, validate_hostname
from jihwija.lib.errors import (
    InventoryError,
    JihwijaError,
    NetworkError,
)
from jihwija.lib.io.env import parse_env, write_env
from jihwija.lib.io.file import load_yaml, write_yaml
from jihwija.lib.io.logging import VERBOSE, logger
from jihwija.lib.io.stdin import prompt
from jihwija.lib.ldap.common import (
    ldap_configure,
    ldap_save_config,
    ldap_state_lock,
)


@click.command()
@click.argument("inventory", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--ansible-user", help="Default SSH user for Ansible.")
@click.option("--k3s-version", help="K3s release to install.")
@click.option("--lan-cidr", help="Network containing the cluster nodes.")
@click.option("--pod-cidr", help="Network for Kubernetes pods.")
@click.option("--service-cidr", help="Network for Kubernetes services.")
@click.option("--dns-server", "dns_servers", multiple=True, metavar="IP",
              help="Upstream DNS server. Repeat for multiple servers.")
@click.option("--resolv-conf", help="Path to the K3s resolver configuration on each node.")
@click.option("--flannel-interface", help="Default network interface for Flannel.")
@click.option("--snapshotter", help="Containerd snapshotter for K3s.")
@click.option("--dhcp-apply", is_flag=True,
              help="Apply DHCP changes during network setup. By default, changes are staged.")
@click.option("--dhcp-interface", help="Default network interface for DHCP.")
@click.option("--dhcp-definition", help="Default Netplan definition for DHCP.")
@click.option("--k3s-server", metavar="HOST", help="Inventory host that runs the K3s server.")
@click.option("--service-node", "service_nodes", multiple=True, metavar="HOST",
              help="Host for Jihwija services. Repeat for multiple hosts.")
@click.option("--desktop-node", "desktop_nodes", multiple=True, metavar="HOST",
              help="Add a desktop host to those marked in the inventory. Repeat for multiple hosts.")
@click.option("--gateway-node", metavar="HOST", help="Override the inventory's default gateway host.")
@click.option("--gateway-lan-interface", help="Gateway interface facing the cluster LAN.")
@click.option("--gateway-wan-interface", help="Gateway interface facing the upstream network.")
@click.option("--node-flannel", multiple=True, metavar="HOST=INTERFACE",
              help="Override the Flannel interface for one host.")
@click.option("--node-dhcp-interface", multiple=True, metavar="HOST=INTERFACE",
              help="Override the DHCP interface for one host.")
@click.option("--node-dhcp-definition", multiple=True, metavar="HOST=DEFINITION",
              help="Override the Netplan DHCP definition for one host.")
@click.option("--ldap", is_flag=True, help="Enable LDAP for supported services. Defaults to plaintext on port 389.")
@click.option("--ldaps", is_flag=True, help="Use verified TLS with --ldap. Defaults to port 636.")
@click.option("--ldap-type", type=click.Choice(["openldap", "active-directory"]))
@click.option("--ldap-host", help="Directory hostname.")
@click.option("--ldap-port", type=click.IntRange(1, 65535), help="Directory port.")
@click.option("--ldap-base-dn", help="User search base DN.")
@click.option("--ldap-group-base-dn", help="Group search base DN.")
@click.option("--ldap-bind-dn", help="Read-only bind DN for directory searches.")
@click.option("--ldap-username-attribute", help="Directory attribute used for usernames.")
@click.option("--ldap-filter", help="LDAP user search filter.")
@click.option("--ldap-ca-file", type=click.Path(dir_okay=False, path_type=Path),
              help="PEM CA bundle for LDAPS.")
@click.option("--ldap-bind-password-file", type=click.Path(dir_okay=False, path_type=Path),
              help="File containing the read-only bind password.")
def init(inventory: Path, **options: object) -> None:
    """Initialize cluster inventory, settings and optional LDAP access.

    INVENTORY is an Ansible YAML file. Command-line options override inventory
    values, saved settings and built-in defaults. Repeat per-host overrides
    for multiple hosts and use HOST= to clear a value.
    """
    require_root()
    try:
        initialize(SimpleNamespace(inventory=inventory, **options))
    except JihwijaError as exc:
        raise click.ClickException(f"{type(exc).__name__}: {exc}") from exc
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


def configuration_defaults(
    existing_settings: dict,
    inventory_variables: dict,
) -> dict:
    """Merge defaults in increasing order of relevance."""
    return {**INIT_DEFAULTS, **existing_settings, **inventory_variables}


def assignments(values: tuple[str, ...], option: str) -> dict[str, str]:
    """Parse per-host overrides, keeping the last value supplied for each host."""
    result = {}
    for value in values:
        hostname, separator, setting = value.partition("=")
        if not separator or not hostname:
            raise InventoryError(f"{option} expects HOST=VALUE, got {value!r}.")
        result[hostname] = setting
    return result


def log_configuration(path, all_vars, settings, hosts, ldap, hostnames):
    """Display resolved cluster settings without passwords or certificate contents."""
    logger.info("Resolved cluster configuration")
    logger.info("  Inventory: %s", path)
    logger.info(f"  Default SSH user: {all_vars['ansible_user']}")
    logger.info(f"  K3s version: {all_vars['k3s_version']}")
    for key, value in hostnames.items():
        logger.info("  %s: %s", key, value)
    for label, role in (
        ("K3s server", "k3s_host"),
        ("Service nodes", "is_jihwija_service_node"),
        ("Desktop nodes", "is_desktop_node"),
        ("Default gateway", "is_default_gateway"),
    ):
        names = [name for name, values in hosts.items() if values.get(role)]
        logger.info(f"  {label}: {', '.join(names) or 'none'}")

    for label, key in (
        ("LAN CIDR", "k3s_lan_cidr"),
        ("Pod CIDR", "k3s_cluster_cidr"),
        ("Service CIDR", "k3s_service_cidr"),
        ("Upstream DNS servers", "k3s_dns_servers"),
        ("K3s resolver path", "k3s_resolv_conf"),
        ("Snapshotter", "k3s_snapshotter"),
        ("Default Flannel interface", "k3s_flannel_iface"),
        ("Apply DHCP changes immediately", "netplan_dhcp_apply"),
        ("Default DHCP interface", "netplan_dhcp_interface"),
        ("Default Netplan definition", "netplan_dhcp_definition"),
        ("Gateway LAN interface", "default_gateway_lan_interface"),
        ("Gateway WAN interface", "default_gateway_wan_interface"),
    ):
        value = settings[key]
        if isinstance(value, list):
            value = ", ".join(value)
        logger.info(f"  {label}: {value if value != '' else 'automatic'}")

    if ldap:
        protocol = "LDAPS" if ldap["tls"] else "LDAP"
        logger.info(f"  Directory: {protocol} {ldap['host']}:{ldap['port']} ({ldap['kind']})")
        logger.info(f"  LDAP activation: {'automatic on deploy' if ldap.get('auto_apply') else 'existing settings'}")
        logger.info(f"  User base: {ldap['base']}")
        logger.info(f"  Group base: {ldap['group']}")
        logger.info(f"  Bind DN: {ldap['bind'] or 'anonymous'}")
        logger.info(f"  Username attribute: {ldap['attribute']}")
        logger.info(f"  User filter: {ldap['filter']}")
        if ldap["tls"]:
            logger.info(f"  CA trust: {'custom bundle' if ldap['ca'] else 'system'}")
    else:
        logger.info("  LDAP: disabled")

    logger.info("  Nodes")
    for name, variables in hosts.items():
        user = variables.get("ansible_user", all_vars["ansible_user"])
        logger.info(f"    {name} ({user}@{variables['ansible_host']})")
        for key in ("k3s_flannel_iface", "netplan_dhcp_interface", "netplan_dhcp_definition"):
            if variables.get(key):
                logger.info("      %s: %s", key, variables[key])


@ldap_state_lock()
def initialize(args: SimpleNamespace) -> None:
    """Resolve and validate cluster settings, check every node and persist the configuration."""
    logger.debug("Project root is %s", paths.project_root())
    logger.debug("Reading inventory from %s", args.inventory)
    inventory = load_yaml(args.inventory)
    hosts = inventory_hosts(inventory)
    if not hosts:
        raise InventoryError("The inventory contains no hosts.")
    ldap = ldap_configure(args)

    all_vars = inventory_all(inventory).setdefault("vars", {})
    inventory_path = paths.inventory_path()
    group_vars_path = paths.group_vars_path()
    existing_settings = load_yaml(group_vars_path) if group_vars_path.exists() else {}
    # An explicitly supplied inventory is the most relevant source of
    # defaults.  The normalized values are moved to group_vars below so
    # Ansible does not retain a stale, higher-precedence duplicate.
    defaults = configuration_defaults(existing_settings, all_vars)
    current_user = all_vars.get("ansible_user") or os.environ.get("SUDO_USER") or getpass.getuser()

    ansible_user = args.ansible_user or prompt("Default SSH user", str(current_user))
    k3s_version = args.k3s_version or str(defaults["k3s_version"])
    lan = args.lan_cidr or defaults["k3s_lan_cidr"]
    pods = args.pod_cidr or defaults["k3s_cluster_cidr"]
    services = args.service_cidr or defaults["k3s_service_cidr"]
    dns = args.dns_servers or defaults["k3s_dns_servers"]
    if isinstance(dns, str):
        dns = [value.strip() for value in dns.split(",") if value.strip()]

    server = args.k3s_server or next(
        (name for name, values in hosts.items() if values.get("k3s_host")), min(hosts)
    )
    service_nodes = args.service_nodes or [
        name for name, values in hosts.items() if values.get("is_jihwija_service_node")
    ] or [server]
    desktop_nodes = {name for name, values in hosts.items() if values.get("is_desktop_node")}
    desktop_nodes.update(args.desktop_nodes)
    selected = [server, *service_nodes, *desktop_nodes]
    if args.gateway_node is not None:
        selected.append(args.gateway_node)
    unknown = sorted(set(selected) - set(hosts))
    if unknown:
        raise InventoryError(f"Unknown selected host(s): {', '.join(unknown)}")
    if not service_nodes:
        raise InventoryError("At least one Jihwija service node is required.")

    for name, variables in hosts.items():
        for key in ("k3s_host", "is_jihwija_service_node", "is_desktop_node"):
            variables.pop(key, None)
        if name == server:
            variables["k3s_host"] = True
        if args.gateway_node is not None:
            variables.pop("is_default_gateway", None)
            if name == args.gateway_node:
                variables["is_default_gateway"] = True
        if name in service_nodes:
            variables["is_jihwija_service_node"] = True
        if name in desktop_nodes:
            variables["is_desktop_node"] = True

    overrides = {
        "k3s_flannel_iface": assignments(args.node_flannel, "--node-flannel"),
        "netplan_dhcp_interface": assignments(args.node_dhcp_interface, "--node-dhcp-interface"),
        "netplan_dhcp_definition": assignments(args.node_dhcp_definition, "--node-dhcp-definition"),
    }
    for key, assignments_by_host in overrides.items():
        for name, value in assignments_by_host.items():
            if name not in hosts:
                raise InventoryError(f"Node override refers to unknown host(s): {name}")
            if value:
                hosts[name][key] = value
            else:
                hosts[name].pop(key, None)

    all_vars["ansible_user"] = ansible_user
    all_vars["k3s_version"] = k3s_version
    try:
        settings = {
            "k3s_lan_cidr": str(ipaddress.ip_network(lan, strict=False)),
            "k3s_cluster_cidr": str(ipaddress.ip_network(pods, strict=False)),
            "k3s_service_cidr": str(ipaddress.ip_network(services, strict=False)),
            "k3s_dns_servers": [str(ipaddress.ip_address(value)) for value in dns],
        }
    except ValueError as exc:
        raise NetworkError(f"Invalid network or DNS address: {exc}") from exc
    settings.update({
        "k3s_resolv_conf": args.resolv_conf or str(defaults["k3s_resolv_conf"]),
        "default_gateway_lan_cidr": "{{ k3s_lan_cidr }}",
    })
    for key, value in {
        "k3s_flannel_iface": args.flannel_interface,
        "k3s_snapshotter": args.snapshotter,
        "netplan_dhcp_interface": args.dhcp_interface,
        "netplan_dhcp_definition": args.dhcp_definition,
        "default_gateway_lan_interface": args.gateway_lan_interface,
        "default_gateway_wan_interface": args.gateway_wan_interface,
    }.items():
        settings[key] = value if value is not None else str(defaults[key])
    settings["netplan_dhcp_apply"] = args.dhcp_apply or str(
        defaults["netplan_dhcp_apply"]
    ).lower() in {"true", "yes", "y", "1"}
    for key in settings:
        all_vars.pop(key, None)
    validate_networks(settings, hosts)
    values = parse_env()
    defaults_by_name = default_hostnames(str(hosts[server]["ansible_host"]))
    previous_defaults = {}
    if inventory_path.exists():
        previous_hosts = inventory_hosts(load_yaml(inventory_path))
        for previous in previous_hosts.values():
            if previous.get("k3s_host") and previous.get("ansible_host"):
                previous_defaults = default_hostnames(str(previous["ansible_host"]))
                break
    hostnames = {}
    for key, default in defaults_by_name.items():
        value = values.get(key)
        if not value or value == previous_defaults.get(key):
            value = default
        hostnames[key] = validate_hostname(value)
    log_configuration(args.inventory, all_vars, settings, hosts, ldap, hostnames)
    logger.info("Validating SSH, sudo, and service-node architecture...")
    for name, variables in hosts.items():
        logger.log(VERBOSE, "Checking %s (%s)", name, variables["ansible_host"])
        preflight_host(
            str(variables["ansible_host"]),
            str(variables.get("ansible_user", ansible_user)),
            require_amd64=name in service_nodes,
        )
    logger.debug("Writing inventory to %s", inventory_path)
    inventory_backup = write_yaml(inventory_path, inventory)
    logger.debug("Writing group variables to %s", group_vars_path)
    settings_backup = write_yaml(group_vars_path, settings)
    if any(values.get(key) != value for key, value in hostnames.items()):
        write_env({**values, **hostnames})
    if args.ldap:
        ldap_save_config(ldap)
    logger.info("Initialized %d node(s) in %s.", len(hosts), inventory_path)
    if inventory_backup:
        logger.info("Previous inventory: %s", inventory_backup)
    if settings_backup:
        logger.info("Previous settings: %s", settings_backup)
