#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from jihwija.commands import init as directory
from jihwija.lib.ldap.common import (
    ldap_password_file,
    ldap_ping,
    ldap_required_config,
    ldap_state_lock,
    ldap_state_read,
)
from lib import ldap_access, user_common
from jihwija.lib.io.stdin import prompt, prompt_bool, secure_value
from jihwija.lib.common import require_root
from jihwija.lib.config import LDAP_SERVICES
from jihwija.lib.errors import JihwijaError
from jihwija.lib.kubernetes.services import enabled_services


def main():
    parser = argparse.ArgumentParser(description="Manage read-only LDAP service access.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="Test the directory bind and search")
    commands.add_parser("status", help="Show live modes and confirmed allowlists")
    rotate = commands.add_parser("rotate", help="Replace the read-only bind password across active services")
    rotate.add_argument("--ldap-bind-password-file", type=Path)
    rotate.add_argument("--rancher-admin-password-file", type=Path)
    rotate.add_argument("--yes", action="store_true", help="Confirm credential rotation")
    apply = commands.add_parser("apply", help="Activate or reconcile one service")
    apply.add_argument("service", choices=LDAP_SERVICES)
    apply.add_argument("--yes", action="store_true", help="Confirm switching authentication mode")
    apply.add_argument("--rancher-admin", help="Directory user to receive Rancher administrator rights")
    apply.add_argument("--rancher-admin-password-file", type=Path)
    args = parser.parse_args()
    require_root()
    manage(args, parser)


@ldap_state_lock()
def manage(args, parser):
    if args.command == "status":
        if ldap_state_read("config"):
            ldap_access.status()
        else:
            print("LDAP is disabled.")
        return
    config = ldap_required_config()
    if args.command == "check":
        ldap_ping(config)
        print("LDAP bind and search succeeded.")
        return

    interactive = sys.stdin.isatty()
    if args.command == "rotate":
        if not config["bind"] and not config.get("service_bind"):
            raise JihwijaError("Anonymous directory searches have no bind password to rotate.")
        if not args.yes and not (interactive and prompt_bool("Rotate the LDAP bind password?")):
            raise JihwijaError("Rotation requires confirmation or --yes.")
        if not args.ldap_bind_password_file and not interactive:
            parser.error("Provide --ldap-bind-password-file.")
        password = (ldap_password_file(args.ldap_bind_password_file)
                    if args.ldap_bind_password_file else secure_value("New LDAP bind password"))
        admin_password = None
        rancher = ldap_state_read("access").get("rancher")
        if rancher:
            if not args.rancher_admin_password_file and not interactive:
                parser.error("Provide --rancher-admin-password-file.")
            admin_password = (ldap_password_file(args.rancher_admin_password_file)
                              if args.rancher_admin_password_file else
                              secure_value(f"Rancher administrator password for {rancher['administrator']}"))
        ldap_access.rotate(config, password, admin_password)
        return
    if args.service not in enabled_services():
        raise JihwijaError(f"Enable and deploy {args.service} first.")
    if args.service != "rancher" and (args.rancher_admin or args.rancher_admin_password_file):
        parser.error("Rancher administrator options require the rancher service.")
    admin = args.rancher_admin
    password = None
    if args.service == "rancher":
        entry = ldap_state_read("access").get("rancher", {})
        if not entry.get("users"):
            if not admin and interactive:
                admin = prompt("Rancher directory administrator username")
            if not admin:
                parser.error("Provide --rancher-admin.")
            user_common.validate_username(admin)
            print(f"Rancher will grant administrator rights to {admin}.")
        elif admin:
            parser.error("Rancher has an approved administrator. Omit --rancher-admin.")
    print(
        "Harbor can lock its authentication mode after users are added. "
        "Disabling Rancher LDAP can remove users, bindings and tokens. "
        "Portainer retains its initial emergency administrator."
    )
    if not args.yes and not (interactive and prompt_bool(f"Apply restricted LDAP to {args.service}?")):
        raise JihwijaError("Activation requires confirmation or --yes.")
    ldap_access.ensure_service_account(config, [args.service])
    if admin or args.rancher_admin_password_file:
        if args.rancher_admin_password_file:
            password = ldap_password_file(args.rancher_admin_password_file)
        elif interactive:
            password = secure_value("Rancher directory administrator password")
        else:
            parser.error("Provide --rancher-admin-password-file.")
    ldap_access.activate(args.service, admin, password)


if __name__ == "__main__":
    try:
        main()
    except JihwijaError as exc:
        raise SystemExit(f"ERROR: {exc}") from exc
