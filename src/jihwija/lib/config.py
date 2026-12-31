import re
from pathlib import Path

from jihwija.lib.errors import ConfigurationError


DEFAULT_JIHWIJA_ROOT = Path("/opt/jihiwja")

INIT_DEFAULTS = {
    "k3s_version": "v1.36.1+k3s1",
    "k3s_lan_cidr": "10.42.0.0/24",
    "k3s_cluster_cidr": "10.244.0.0/16",
    "k3s_service_cidr": "10.43.0.0/16",
    "k3s_resolv_conf": "/etc/rancher/k3s/resolv.conf",
    "k3s_dns_servers": ["1.1.1.1", "8.8.8.8"],
    "k3s_flannel_iface": "",
    "k3s_snapshotter": "",
    "netplan_dhcp_apply": False,
    "netplan_dhcp_interface": "",
    "netplan_dhcp_definition": "",
    "default_gateway_lan_interface": "",
    "default_gateway_wan_interface": "",
}


LDAP_SERVICES = ("harbor", "rancher", "portainer", "grafana")
LDAP_SERVICES_READ_ACCOUNT_REQUIRED = ("harbor", "rancher")

HOSTNAMES = {
    "rancher": "RANCHER_HOSTNAME",
    "harbor": "HARBOR_HOSTNAME",
    "portainer": "PORTAINER_HOSTNAME",
    "argo": "ARGO_HOSTNAME",
    "grafana": "GRAFANA_HOSTNAME",
}

SERVICE_MANIFESTS = {
    "cert-manager": "cert-manager.yaml",
    "argo": "argo-workflows.yaml",
    "nvidia": "nvidia-device-plugin.yaml",
    "rancher": "rancher.yaml",
    "harbor": "harbor.yaml",
    "portainer": "portainer.yaml",
    "loki": "loki.yaml",
    "mimir": "mimir.yaml",
    "grafana": "grafana.yaml",
    "alloy": "alloy.yaml",
}

CHART_NAMES = {
    "cert-manager": "cert-manager",
    "argo": "argo-workflows",
    "nvidia": "nvidia-device-plugin",
    "rancher": "rancher",
    "harbor": "harbor",
    "portainer": "portainer",
    "loki": "loki",
    "mimir": "mimir",
    "grafana": "grafana",
    "alloy": "alloy",
}

GPU_DISCOVERY_NAMESPACE = "nvidia-device-plugin"
GPU_DISCOVERY_SELECTOR = "app.kubernetes.io/instance=nvidia-device-plugin"
GPU_DISCOVERY_TIMEOUT = "10m"


def validate_hostname(value: str) -> str:
    """Return a valid DNS hostname or raise a configuration error."""
    label = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
    if (
        len(value) > 253
        or "://" in value
        or "/" in value
        or not value
        or any(not label.fullmatch(part) for part in value.split("."))
    ):
        raise ConfigurationError("Expected a DNS hostname without a scheme, port, or path.")
    return value


def default_hostnames(controller_ip: str) -> dict[str, str]:
    """Derive service hostnames from the controller IP using sslip.io."""
    return {key: f"{service}.{controller_ip}.sslip.io" for service, key in HOSTNAMES.items()}
