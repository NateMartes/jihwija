import os
from pathlib import Path

from jihwija.lib.config import DEFAULT_JIHWIJA_ROOT


def project_root() -> Path:
    """Resolve the root from JIHWIJA_ROOT, the source checkout or the installation default."""
    if root := os.environ.get("JIHWIJA_ROOT"):
        return Path(root)
    checkout = Path(__file__).resolve().parents[3]
    if (checkout / "ansible").is_dir():
        return checkout
    return DEFAULT_JIHWIJA_ROOT


def ansible_dir() -> Path:
    """Return the directory containing Ansible playbooks and inventory."""
    return project_root() / "ansible"


def inventory_path() -> Path:
    """Return the path to the active cluster inventory."""
    return ansible_dir() / "inventory.yml"


def group_vars_path() -> Path:
    """Return the group variables file shared by all nodes."""
    return ansible_dir() / "group_vars" / "all.yml"


def env_path() -> Path:
    """Return the environment file selected by JIHWIJA_ENV_FILE or the default."""
    if override := os.environ.get("JIHWIJA_ENV_FILE"):
        return Path(override)
    return project_root() / "etc" / "jihwija.env"


def services_dir() -> Path:
    """Return the directory containing service manifests."""
    return project_root() / "jihwija-services"


def kustomization_path() -> Path:
    """Return the Kustomization that selects enabled services."""
    return services_dir() / "kustomization.yaml"


def ldap_state_root() -> Path:
    """Return the directory for protected LDAP state."""
    return project_root() / "state"


def ldap_state_path(name: str) -> Path:
    """Return the protected JSON path for a named LDAP state file."""
    return ldap_state_root() / f".ldap-{name}.json"
