from __future__ import annotations

import subprocess

import click

from jihwija.lib import paths
from jihwija.lib.ansible.common import run_ansible_playbook
from jihwija.lib.common import require_root
from jihwija.lib.errors import ConfigurationError, JihwijaError
from jihwija.lib.io.logging import logger
from jihwija.lib.kubernetes.common import kubectl
from jihwija.lib.nvidia.common import deploy_gpu_discovery


def install_k3s() -> None:
    """Provision K3s, deploy GPU discovery and show the cluster nodes."""
    if not paths.inventory_path().exists():
        raise ConfigurationError("Run `jihwija init INVENTORY` first.")
    logger.info("Running the K3s setup playbook...")
    run_ansible_playbook("setup-k3s.yml")
    # Bootstrap GPU discovery before deploying the other services.
    deploy_gpu_discovery()
    logger.info("\nK3s nodes")
    kubectl("get", "nodes", "-o", "wide")


@click.group()
def install() -> None:
    """Install cluster components."""


@install.command()
def k3s() -> None:
    """Install or reconcile K3s on every inventory node.

    Runs the K3s setup playbook, bootstraps NVIDIA GPU discovery and lists
    the resulting nodes. Run `jihwija init INVENTORY` first.
    """
    require_root()
    try:
        install_k3s()
    except subprocess.CalledProcessError as exc:
        raise JihwijaError(str(exc)) from exc
