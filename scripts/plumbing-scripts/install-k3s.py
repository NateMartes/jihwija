#!/usr/bin/env python3
from __future__ import annotations

import argparse
import subprocess

from lib.jihwija_common import run_plumbing
from jihwija.lib import paths
from jihwija.lib.ansible.common import run_ansible_playbook
from jihwija.lib.common import require_root
from jihwija.lib.errors import JihwijaError
from jihwija.lib.kubernetes.common import kubectl


def main() -> None:
    argparse.ArgumentParser(description="Install or reconcile K3s with Ansible.").parse_args()
    require_root()
    if not paths.inventory_path().exists():
        raise SystemExit("ERROR: run `jihwija init INVENTORY` first.")
    try:
        run_ansible_playbook("setup-k3s.yml")
        # Bootstrap GPU discovery before deploying the other services.
        run_plumbing("deploy-services.py", "--service", "nvidia", "--timeout", "10m")
        print("\nK3s nodes")
        kubectl("get", "nodes", "-o", "wide")
    except (JihwijaError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"ERROR: K3s installation failed: {exc}") from exc


if __name__ == "__main__":
    main()
