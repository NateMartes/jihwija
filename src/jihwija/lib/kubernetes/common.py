import shutil
import subprocess
from pathlib import Path

import yaml

from jihwija.lib import paths
from jihwija.lib.errors import ConfigurationError, JihwijaError


def kubectl_command() -> list[str]:
    """Select the K3s kubectl command or the standalone kubectl executable."""
    if shutil.which("k3s"):
        return ["k3s", "kubectl"]
    if shutil.which("kubectl"):
        return ["kubectl"]
    raise JihwijaError("Neither k3s nor kubectl was found in PATH.")


def kubectl(*args: str, capture: bool = False, check: bool = True):
    """Run kubectl with optional output capture and exit status checking."""
    return subprocess.run(
        [*kubectl_command(), *args],
        check=check,
        text=True,
        capture_output=capture,
    )


def load_kustomization(path: Path | None = None) -> dict:
    """Read the service Kustomization and validate its resource list."""
    if path is None:
        path = paths.kustomization_path()
    try:
        document = yaml.safe_load(path.read_text())
    except FileNotFoundError as exc:
        raise ConfigurationError(f"Service Kustomization was not found: {path}") from exc
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigurationError(f"Could not read service Kustomization {path}: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("resources"), list):
        raise ConfigurationError(f"Expected {path} to contain a resources list.")
    if not all(isinstance(resource, str) for resource in document["resources"]):
        raise ConfigurationError(f"Expected every resource in {path} to be a string.")
    return document
