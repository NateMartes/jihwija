import re
import time
from pathlib import Path

import yaml

from jihwija.lib import paths
from jihwija.lib.config import SERVICE_MANIFESTS
from jihwija.lib.errors import ConfigurationError, JihwijaError
from jihwija.lib.io.file import atomic_write
from jihwija.lib.io.logging import logger
from jihwija.lib.kubernetes.common import kubectl, load_kustomization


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


def parse_duration(value: str) -> int:
    """Convert a kubectl-style duration such as 90s, 30m or 1h to seconds."""
    match = re.fullmatch(r"([1-9][0-9]*)([smh]?)", value)
    if not match:
        raise ConfigurationError(f"Timeout must look like 90s, 30m or 1h, got {value!r}.")
    return int(match.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[match.group(2)]


def find_workloads(namespace: str, selector: str) -> list[str]:
    """List the controllers in a namespace that match a label selector."""
    result = kubectl(
        "get", "deployments,statefulsets,daemonsets", "-n", namespace,
        "-l", selector, "-o", "name",
        capture=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def wait_for_workloads(
    name: str,
    namespace: str,
    selector: str,
    timeout: str,
    minimum: int = 1,
) -> None:
    """Wait for a service's controllers to appear, then for their rollouts to finish.

    K3s reconciles HelmCharts asynchronously, so the controllers may not
    exist immediately after the chart is applied.
    """
    deadline = time.monotonic() + parse_duration(timeout)
    next_update = 0.0
    resources = find_workloads(namespace, selector)
    while len(resources) < minimum:
        if time.monotonic() >= deadline:
            raise JihwijaError(
                f"Only {len(resources)} of {minimum} expected {name} workloads "
                "appeared before timeout."
            )
        if time.monotonic() >= next_update:
            logger.info(
                "Waiting for %s workloads in %s (%d of at least %d found, selector %s)...",
                name, namespace, len(resources), minimum, selector,
            )
            next_update = time.monotonic() + 30
        time.sleep(5)
        resources = find_workloads(namespace, selector)
    logger.info("Checking %s rollouts in %s...", name, namespace)
    for resource in resources:
        kubectl("rollout", "status", resource, "-n", namespace, f"--timeout={timeout}")
