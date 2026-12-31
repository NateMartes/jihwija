#!/usr/bin/env python3
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from jihwija.lib.io.stdin import secure_value
from jihwija.lib.io.env import parse_env, write_env
from jihwija.lib.common import require_root
from jihwija.lib.errors import JihwijaError


KEYS = (
    "RANCHER_BOOTSTRAP_PASSWORD",
    "HARBOR_ADMIN_PASSWORD",
    "GRAFANA_ADMIN_PASSWORD",
    "PORTAINER_ADMIN_PASSWORD",
    "RANCHER_TOKEN",
    "PORTAINER_API_KEY",
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Store one or all protected Jihwija service secrets.")
    parser.add_argument("key", choices=(*KEYS, "all"))
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--value-file", type=Path)
    source.add_argument("--stdin", action="store_true")
    args = parser.parse_args()
    require_root()
    if args.key == "all" and (args.value_file or args.stdin):
        parser.error("--value-file and --stdin require a single secret name.")
    if not (args.value_file or args.stdin or sys.stdin.isatty()):
        parser.error("Use a terminal for secret prompts or supply one secret with --stdin or --value-file.")
    try:
        values = parse_env()
        updates = {}
        for key in KEYS if args.key == "all" else (args.key,):
            if args.key == "all":
                action = "keep existing" if values.get(key) else "skip"
                value = getpass.getpass(f"{key} [Enter to {action}]: ")
                if not value:
                    continue
            elif args.value_file:
                value = args.value_file.read_text().rstrip("\r\n")
            elif args.stdin:
                value = sys.stdin.read().rstrip("\r\n")
            else:
                value = secure_value(key)
            if not value or any(c in value for c in "\n\r\0"):
                raise JihwijaError(f"{key} must be non-empty and contain no newlines or NULs.")
            updates[key] = value
        if updates:
            write_env({**values, **updates})
            print(f"Stored {', '.join(updates)}.")
    except (JihwijaError, OSError) as exc:
        raise SystemExit(f"ERROR: {exc}") from exc


if __name__ == "__main__":
    main()
