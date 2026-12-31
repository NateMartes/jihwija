from pathlib import Path

import yaml

from jihwija.lib import paths
from jihwija.lib.config import SERVICE_MANIFESTS
from jihwija.lib.errors import ConfigurationError
from jihwija.lib.io.file import atomic_write
from jihwija.lib.kubernetes.common import load_kustomization


def enabled_services(path: Path | None = None) -> list[str]:
    """List services whose manifests appear in the Kustomization."""
    resources = set(load_kustomization(path)["resources"])
    return [
        service
        for service, manifest in SERVICE_MANIFESTS.items()
        if manifest in resources
    ]


def set_service_enabled(
    service: str,
    enabled: bool,
    path: Path | None = None,
) -> bool:
    """Update the service manifest list and report whether it changed."""
    if service not in SERVICE_MANIFESTS:
        raise ConfigurationError(f"Unknown Jihwija service: {service}")

    if path is None:
        path = paths.kustomization_path()
    document = load_kustomization(path)
    resources = document["resources"]
    manifest = SERVICE_MANIFESTS[service]
    currently_enabled = manifest in resources
    if currently_enabled == enabled:
        return False

    known_manifests = set(SERVICE_MANIFESTS.values())
    selected = {
        resource
        for resource in resources
        if resource in known_manifests
    }
    if enabled:
        selected.add(manifest)
    else:
        selected.discard(manifest)

    # Keep non-service resources and extensions in their existing order, then
    # restore service manifests in their canonical dependency-friendly order.
    remaining = [resource for resource in resources if resource not in known_manifests]
    document["resources"] = [
        *remaining,
        *(
            candidate
            for candidate in SERVICE_MANIFESTS.values()
            if candidate in selected
        ),
    ]
    atomic_write(path, yaml.safe_dump(document, sort_keys=False), 0o644)
    return True
