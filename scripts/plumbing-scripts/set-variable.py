#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import subprocess

from lib.jihwija_common import run_plumbing
from jihwija.lib.errors import JihwijaError
from jihwija.lib.common import require_root
from jihwija.lib.user.common import update_argo_profile
from jihwija.lib.config import CHART_NAMES, HOSTNAMES, validate_hostname
from jihwija.lib.io.env import parse_env, write_env
from jihwija.lib.io.stdin import prompt, prompt_bool
from jihwija.lib.kubernetes.common import kubectl

VARIABLES = (*HOSTNAMES.values(), "RANCHER_CLUSTER_ID")


def main() -> None:
    parser = argparse.ArgumentParser(description="Set Jihwija service variables.")
    parser.add_argument("name", metavar="NAME|all", help="all or " + ", ".join(VARIABLES))
    parser.add_argument("value", nargs="?")
    parser.add_argument("--redeploy", action=argparse.BooleanOptionalAction, default=None)
    args = parser.parse_args()
    require_root()

    # Accept the original service names for existing set hostname callers.
    name = HOSTNAMES.get(args.name.lower(), args.name.upper())
    if name == "ALL" and args.value is not None:
        parser.error("Set one variable at a time when supplying a value.")
    if name != "ALL" and name not in VARIABLES:
        parser.error("Unknown variable. Choose all or " + ", ".join(VARIABLES))

    try:
        values = parse_env()
        names = VARIABLES if name == "ALL" else (name,)
        updates = {}
        for key in names:
            default = values.get(key, "local" if key == "RANCHER_CLUSTER_ID" else "")
            value = args.value if args.value is not None else prompt(key, default)
            if key == "RANCHER_CLUSTER_ID":
                if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", value):
                    raise JihwijaError("Expected a Rancher cluster ID such as local or c-m-abcde.")
            else:
                validate_hostname(value)
            updates[key] = value

        if any(values.get(key) != value for key, value in updates.items()):
            write_env({**values, **updates})
        if "ARGO_HOSTNAME" in updates:
            update_argo_profile(updates["ARGO_HOSTNAME"])

        deployed = []
        for service, key in HOSTNAMES.items():
            if key not in updates or (name == "ALL" and values.get(key) == updates[key]):
                continue
            try:
                result = kubectl(
                    "get", "helmchart", CHART_NAMES[service], "-n", "kube-system",
                    "--ignore-not-found", "-o", "name", capture=True, check=False,
                )
            except JihwijaError:
                continue
            if result.stdout.strip():
                deployed.append(service)
        if deployed:
            redeploy = args.redeploy
            if redeploy is None:
                redeploy = prompt_bool(f"Redeploy {', '.join(deployed)} now?", False)
            if redeploy:
                for service in deployed:
                    run_plumbing("deploy-services.py", "--service", service)
        for key, value in updates.items():
            print(f"{key}={value}")
    except (JihwijaError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"ERROR: {exc}") from exc


if __name__ == "__main__":
    main()
