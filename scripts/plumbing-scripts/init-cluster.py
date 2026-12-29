#!/usr/bin/env python3
from __future__ import annotations

import argparse
import getpass
import ipaddress
import os
from pathlib import Path

from lib import directory
from lib.service_management import default_hostnames, update_argo_profile

from lib.jihwija_common import (
    GROUP_VARS_PATH,
    INVENTORY_PATH,
    JihwijaError,
    inventory_all,
    inventory_hosts,
    load_yaml,
    parse_env,
    prompt,
    preflight_host,
    require_root,
    validate_hostname,
    validate_networks,
    write_env,
    write_yaml,
)


DEFAULTS = {
    "k3s_version": "v1.36.1+k3s1",
    "k3s_lan_cidr": "10.42.0.0/24",
    "k3s_cluster_cidr": "10.244.0.0/16",
    "k3s_service_cidr": "10.43.0.0/16",
    "k3s_resolv_conf": "/etc/rancher/k3s/resolv.conf",
    "k3s_dns_servers": ["1.1.1.1", "8.8.8.8"],
    "k3s_flannel_iface": "",
    "k3s_snapshotter": "",
    "netplan_dhcp_apply": False,
    "netplan_dhcp_interface": "",
    "netplan_dhcp_definition": "",
    "default_gateway_lan_interface": "",
    "default_gateway_wan_interface": "",
}


def configuration_defaults(
    existing_settings: dict,
    inventory_variables: dict,
) -> dict:
    """Merge defaults in increasing order of relevance."""
    return {**DEFAULTS, **existing_settings, **inventory_variables}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Initialize Jihwija from an Ansible YAML inventory.")
    parser.add_argument("inventory", type=Path)
    directory.add_options(parser)
    parser.add_argument("--ansible-user")
    parser.add_argument("--k3s-version")
    parser.add_argument("--lan-cidr")
    parser.add_argument("--pod-cidr")
    parser.add_argument("--service-cidr")
    parser.add_argument("--dns-server", action="append", dest="dns_servers")
    parser.add_argument("--resolv-conf")
    parser.add_argument("--flannel-interface")
    parser.add_argument("--snapshotter")
    parser.add_argument("--dhcp-apply", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--dhcp-interface")
    parser.add_argument("--dhcp-definition")
    parser.add_argument("--k3s-server")
    parser.add_argument("--service-node", action="append", dest="service_nodes")
    desktops = parser.add_mutually_exclusive_group()
    desktops.add_argument("--desktop-node", action="append", dest="desktop_nodes")
    desktops.add_argument("--no-desktop-nodes", action="store_true")
    gateway = parser.add_mutually_exclusive_group()
    gateway.add_argument("--gateway-node")
    gateway.add_argument("--no-gateway", action="store_true")
    parser.add_argument("--gateway-lan-interface")
    parser.add_argument("--gateway-wan-interface")
    parser.add_argument("--node-flannel", action="append", default=[], metavar="HOST=INTERFACE")
    parser.add_argument("--node-dhcp-interface", action="append", default=[], metavar="HOST=INTERFACE")
    parser.add_argument("--node-dhcp-definition", action="append", default=[], metavar="HOST=DEFINITION")
    return parser.parse_args()


def assignments(values: list[str], option: str) -> dict[str, str]:
    result = {}
    for value in values:
        hostname, separator, setting = value.partition("=")
        if not separator or not hostname:
            raise JihwijaError(f"{option} expects HOST=VALUE, got {value!r}.")
        result[hostname] = setting
    return result


def print_configuration(path, all_vars, settings, hosts, ldap, hostnames):
    print("Resolved cluster configuration")
    print(f"  Inventory: {path}")
    print(f"  Default SSH user: {all_vars['ansible_user']}")
    print(f"  K3s version: {all_vars['k3s_version']}")
    for key, value in hostnames.items():
        print(f"  {key}: {value}")
    for label, role in (
        ("K3s server", "k3s_host"),
        ("Service nodes", "is_jihwija_service_node"),
        ("Desktop nodes", "is_desktop_node"),
        ("Default gateway", "is_default_gateway"),
    ):
        names = [name for name, values in hosts.items() if values.get(role)]
        print(f"  {label}: {', '.join(names) or 'none'}")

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
        print(f"  {label}: {value if value != '' else 'automatic'}")

    if ldap:
        protocol = "LDAPS" if ldap["tls"] else "LDAP"
        print(f"  Directory: {protocol} {ldap['host']}:{ldap['port']} ({ldap['kind']})")
        print(f"  LDAP activation: {'automatic on deploy' if ldap.get('auto_apply') else 'existing settings'}")
        print(f"  User base: {ldap['base']}")
        print(f"  Group base: {ldap['group']}")
        print(f"  Bind DN: {ldap['bind'] or 'anonymous'}")
        print(f"  Username attribute: {ldap['attribute']}")
        print(f"  User filter: {ldap['filter']}")
        if ldap["tls"]:
            print(f"  CA trust: {'custom bundle' if ldap['ca'] else 'system'}")
    else:
        print("  LDAP: disabled")

    print("  Nodes")
    for name, variables in hosts.items():
        user = variables.get("ansible_user", all_vars["ansible_user"])
        print(f"    {name} ({user}@{variables['ansible_host']})")
        for key in ("k3s_flannel_iface", "netplan_dhcp_interface", "netplan_dhcp_definition"):
            if variables.get(key):
                print(f"      {key}: {variables[key]}")


def main() -> None:
    args = parse_args()
    require_root()
    initialize(args)


@directory.serialized
def initialize(args):
    try:
        inventory = load_yaml(args.inventory)
        hosts = inventory_hosts(inventory)
        if not hosts:
            raise JihwijaError("The inventory contains no hosts.")
        ldap = directory.configure(args)

        all_vars = inventory_all(inventory).setdefault("vars", {})
        existing_settings = load_yaml(GROUP_VARS_PATH) if GROUP_VARS_PATH.exists() else {}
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
        desktop_nodes = [] if args.no_desktop_nodes else args.desktop_nodes
        if desktop_nodes is None:
            desktop_nodes = [name for name, values in hosts.items() if values.get("is_desktop_node")]
        gateway_node = args.gateway_node
        if not args.no_gateway and not gateway_node:
            gateway_node = next(
                (name for name, values in hosts.items() if values.get("is_default_gateway")), None
            )

        selected = [server, *service_nodes, *desktop_nodes]
        if gateway_node:
            selected.append(gateway_node)
        unknown = sorted(set(selected) - set(hosts))
        if unknown:
            raise JihwijaError(f"Unknown selected host(s): {', '.join(unknown)}")
        if not service_nodes:
            raise JihwijaError("At least one Jihwija service node is required.")

        for name, variables in hosts.items():
            for key in ("k3s_host", "is_default_gateway", "is_jihwija_service_node", "is_desktop_node"):
                variables.pop(key, None)
            if name == server:
                variables["k3s_host"] = True
            if name == gateway_node:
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
                    raise JihwijaError(f"Node override refers to unknown host(s): {name}")
                if value:
                    hosts[name][key] = value
                else:
                    hosts[name].pop(key, None)

        all_vars["ansible_user"] = ansible_user
        all_vars["k3s_version"] = k3s_version
        settings = {
            "k3s_lan_cidr": str(ipaddress.ip_network(lan, strict=False)),
            "k3s_cluster_cidr": str(ipaddress.ip_network(pods, strict=False)),
            "k3s_service_cidr": str(ipaddress.ip_network(services, strict=False)),
            "k3s_resolv_conf": args.resolv_conf or str(defaults["k3s_resolv_conf"]),
            "k3s_dns_servers": [str(ipaddress.ip_address(value)) for value in dns],
            "default_gateway_lan_cidr": "{{ k3s_lan_cidr }}",
        }
        for key, value in {
            "k3s_flannel_iface": args.flannel_interface,
            "k3s_snapshotter": args.snapshotter,
            "netplan_dhcp_interface": args.dhcp_interface,
            "netplan_dhcp_definition": args.dhcp_definition,
            "default_gateway_lan_interface": args.gateway_lan_interface,
            "default_gateway_wan_interface": args.gateway_wan_interface,
        }.items():
            settings[key] = value if value is not None else str(defaults[key])
        dhcp_apply = args.dhcp_apply
        if dhcp_apply is None:
            dhcp_apply = str(defaults["netplan_dhcp_apply"]).lower() in {"true", "yes", "y", "1"}
        settings["netplan_dhcp_apply"] = dhcp_apply
        for key in settings:
            all_vars.pop(key, None)
        validate_networks(settings, hosts)
        values = parse_env()
        defaults_by_name = default_hostnames(str(hosts[server]["ansible_host"]))
        previous_defaults = {}
        if INVENTORY_PATH.exists():
            previous_hosts = inventory_hosts(load_yaml(INVENTORY_PATH))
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
        print_configuration(args.inventory, all_vars, settings, hosts, ldap, hostnames)
        print("Validating SSH, sudo, operating system, and service-node architecture...")
        for name, variables in hosts.items():
            preflight_host(
                str(variables["ansible_host"]),
                str(variables.get("ansible_user", ansible_user)),
                require_amd64=name in service_nodes,
            )
        inventory_backup = write_yaml(INVENTORY_PATH, inventory)
        settings_backup = write_yaml(GROUP_VARS_PATH, settings)
        if any(values.get(key) != value for key, value in hostnames.items()):
            write_env({**values, **hostnames})
        update_argo_profile(hostnames["ARGO_HOSTNAME"])
        directory.save_config(ldap)
        print(f"Initialized {len(hosts)} node(s) in {INVENTORY_PATH}.")
        if inventory_backup:
            print(f"Previous inventory: {inventory_backup}")
        if settings_backup:
            print(f"Previous settings: {settings_backup}")
    except (JihwijaError, ValueError) as exc:
        raise SystemExit(f"ERROR: {exc}") from exc


if __name__ == "__main__":
    main()
