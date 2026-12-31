from jihwija.lib import paths
from jihwija.lib.config import (
    GPU_DISCOVERY_NAMESPACE,
    GPU_DISCOVERY_SELECTOR,
    GPU_DISCOVERY_TIMEOUT,
    SERVICE_MANIFESTS,
)
from jihwija.lib.io.logging import logger
from jihwija.lib.kubernetes.common import kubectl
from jihwija.lib.kubernetes.services import enabled_services, wait_for_workloads


def deploy_gpu_discovery(timeout: str = GPU_DISCOVERY_TIMEOUT) -> None:
    """Apply the NVIDIA device plugin chart and wait for its rollout.

    GPU discovery is cluster infrastructure with no dependency on service
    hostnames or credentials, so its manifest is applied as-is rather than
    rendered with the rest of the service bundle.
    """
    if "nvidia" not in enabled_services():
        logger.info("Skipping disabled service: nvidia")
        return
    manifest = paths.services_dir() / SERVICE_MANIFESTS["nvidia"]
    kubectl("apply", "-f", str(manifest))
    logger.info("Setting up the NVIDIA device plugin. This may take a few minutes.")
    wait_for_workloads("nvidia", GPU_DISCOVERY_NAMESPACE, GPU_DISCOVERY_SELECTOR, timeout)
