#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

from jihwija.lib.errors import JihwijaError
from jihwija.lib.ldap.common import ldap_state_lock, ldap_state_read
from lib import ldap_access, ldap_charts
from lib.config_env import JIHWIJA_ENV, load_jihwija_env_or_exit
from jihwija.lib.kubernetes.services import enabled_services
from jihwija.lib.config import CHART_NAMES, HOSTNAMES, LDAP_SERVICES

HOSTNAME_VARIABLES = tuple(HOSTNAMES.values())
SERVICE_LABEL = "jihwija.io/service"
WORKLOAD_SELECTORS = {
    "cert-manager": ("cert-manager", "app.kubernetes.io/instance=cert-manager"),
    "nvidia": ("nvidia-device-plugin", "app.kubernetes.io/instance=nvidia-device-plugin"),
    "rancher": ("cattle-system", "app=rancher"),
    "harbor": ("jihwija-system", "app.kubernetes.io/instance=harbor"),
    "portainer": ("jihwija-system", "app.kubernetes.io/instance=portainer"),
    "argo": ("jihwija-system", "app.kubernetes.io/instance=argo-workflows"),
    "loki": ("jihwija-system", "app.kubernetes.io/instance=loki"),
    "mimir": ("jihwija-system", "app.kubernetes.io/instance=mimir"),
    "grafana": ("jihwija-system", "app.kubernetes.io/instance=grafana"),
    "alloy": ("jihwija-system", "jihwija.io/service=alloy"),
}
WORKLOAD_MIN_COUNTS = {"alloy": 7, "mimir": 9}
load_jihwija_env_or_exit()


def die(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def kubectl_base() -> list[str]:
    if shutil.which("k3s"):
        return ["k3s", "kubectl"]
    if shutil.which("kubectl"):
        return ["kubectl"]
    die("Neither k3s nor kubectl was found in PATH.")


def command(args: list[str], **kwargs):
    return subprocess.run([*kubectl_base(), *args], **kwargs)


def validate_hostname(variable: str, value: str) -> None:
    label = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
    if len(value) > 253 or not value or any(not label.fullmatch(part) for part in value.split(".")):
        die(f"{variable} must be a valid DNS hostname without a scheme or path.")


def configured_values(required: set[str] | None = None) -> dict[str, str]:
    values: dict[str, str] = {}
    for variable in HOSTNAME_VARIABLES:
        if required is not None and variable not in required:
            continue
        value = os.environ.get(variable, "").strip()
        if not value:
            die(f"{variable} is not set in {JIHWIJA_ENV}.")
        validate_hostname(variable, value)
        values[variable] = value
    if required is None or "RANCHER_BOOTSTRAP_PASSWORD_JSON" in required:
        rancher = os.environ.get("RANCHER_BOOTSTRAP_PASSWORD", "")
        if not rancher or "\n" in rancher or "\r" in rancher:
            die("RANCHER_BOOTSTRAP_PASSWORD must be set and contain no newline.")
        values["RANCHER_BOOTSTRAP_PASSWORD_JSON"] = json.dumps(rancher)
    if required is None or "HARBOR_ADMIN_PASSWORD_B64" in required:
        harbor = os.environ.get("HARBOR_ADMIN_PASSWORD", "")
        if not harbor or "\n" in harbor or "\r" in harbor:
            die("HARBOR_ADMIN_PASSWORD must be set and contain no newline.")
        values["HARBOR_ADMIN_PASSWORD_B64"] = base64.b64encode(harbor.encode()).decode()
    if required is None or "GRAFANA_ADMIN_PASSWORD_B64" in required:
        grafana = os.environ.get("GRAFANA_ADMIN_PASSWORD", "")
        if not grafana or "\n" in grafana or "\r" in grafana:
            die("GRAFANA_ADMIN_PASSWORD must be set and contain no newline.")
        values["GRAFANA_ADMIN_PASSWORD_B64"] = base64.b64encode(grafana.encode()).decode()
    return values


def grafana_dashboard_configmaps(directory: Path) -> list[dict]:
    """Load repository dashboards and expose each one through a ConfigMap."""
    try:
        paths = sorted(directory.glob("*.json"))
    except OSError as exc:
        die(f"Could not list Grafana dashboards in {directory}: {exc}")
    if not paths:
        die(f"No Grafana dashboard JSON files were found in {directory}.")

    configmaps = []
    dashboard_uids: set[str] = set()
    for path in paths:
        if not path.is_file() or path.is_symlink():
            die(f"Grafana dashboard is not a regular file: {path}")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", path.stem):
            die(f"Grafana dashboard filename must use lowercase kebab-case: {path.name}")
        try:
            source = path.read_text()
            dashboard = json.loads(source)
        except (OSError, json.JSONDecodeError) as exc:
            die(f"Could not load Grafana dashboard {path}: {exc}")
        uid = dashboard.get("uid") if isinstance(dashboard, dict) else None
        if not isinstance(uid, str) or not uid:
            die(f"Grafana dashboard {path} must contain a non-empty string uid.")
        if uid in dashboard_uids:
            die(f"Grafana dashboard uid is duplicated: {uid}")
        dashboard_uids.add(uid)
        configmaps.append(
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {
                    "name": f"grafana-dashboard-{path.stem}",
                    "namespace": "jihwija-system",
                    "labels": {
                        "app.kubernetes.io/part-of": "jihwija",
                        SERVICE_LABEL: "grafana",
                        "grafana_dashboard": "1",
                    },
                },
                "data": {path.name: source},
            }
        )
    return configmaps


def render(service: str | None) -> str:
    project = Path(__file__).resolve().parents[2]
    services = project / "jihwija-services"
    if service == "nvidia":
        # GPU discovery is cluster infrastructure and has no dependency on
        # service hostnames or credentials, so K3s installation can bootstrap
        # it independently of the rest of the bundle.
        return (services / "nvidia-device-plugin.yaml").read_text()
    result = command(["kustomize", str(services)], check=True, capture_output=True, text=True)
    rendered = result.stdout
    configurable = {
        *HOSTNAME_VARIABLES,
        "RANCHER_BOOTSTRAP_PASSWORD_JSON",
        "HARBOR_ADMIN_PASSWORD_B64",
        "GRAFANA_ADMIN_PASSWORD_B64",
    }
    required = {
        variable
        for variable in configurable
        if "${" + variable + "}" in rendered
    }
    for variable, value in configured_values(required).items():
        placeholder = "${" + variable + "}"
        rendered = rendered.replace(placeholder, value)
    if "${" in rendered:
        die("The rendered manifests contain an unresolved environment placeholder.")
    documents = [document for document in yaml.safe_load_all(rendered) if document]
    if ldap_state_read("access"):
        ldap_charts.overlay(documents)
        rendered = yaml.safe_dump_all(documents, sort_keys=False)
    if any(
        document.get("kind") == "HelmChart"
        and document.get("metadata", {}).get("name") == "grafana"
        for document in documents
    ):
        dashboards = grafana_dashboard_configmaps(project / "grafana")
        rendered = rendered.rstrip() + "\n---\n" + "---\n".join(
            yaml.safe_dump(dashboard, sort_keys=False).rstrip() + "\n"
            for dashboard in dashboards
        )
    if not service:
        return rendered
    chart = CHART_NAMES[service]
    selected = []
    for document in yaml.safe_load_all(rendered):
        if not document:
            continue
        kind = document.get("kind")
        metadata = document.get("metadata", {})
        name = metadata.get("name")
        labels = metadata.get("labels", {})
        if (kind == "Namespace" and name == "jihwija-system") or (
            kind == "HelmChart" and name == chart
        ) or (
            labels.get(SERVICE_LABEL) == service
        ):
            selected.append(document)
    if not selected:
        die(f"No rendered resources were found for {service}.")
    return "---\n".join(yaml.safe_dump(item, sort_keys=False) for item in selected)


def parse_duration(value: str) -> int:
    match = re.fullmatch(r"([1-9][0-9]*)([smh]?)", value)
    if not match:
        raise argparse.ArgumentTypeError("timeout must look like 90s, 30m, or 1h")
    return int(match.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[match.group(2)]


def wait_for_harbor_database_before_upgrade() -> None:
    database = "statefulset/harbor-database"
    existing = command(
        ["get", database, "-n", "jihwija-system", "--ignore-not-found", "-o", "name"],
        check=True, capture_output=True, text=True,
    )
    if existing.stdout.strip():
        print("Waiting for the Harbor database before applying its Helm upgrade...")
        command(["rollout", "status", database, "-n", "jihwija-system", "--timeout=30m"], check=True)


def wait_for_resources(resources: list[str], timeout: str, namespace: str | None = None) -> None:
    # kubectl wait --for=create can exit immediately when several names are
    # missing. Poll for all objects before watching their readiness conditions.
    scope = ["-n", namespace] if namespace else []
    deadline = time.monotonic() + parse_duration(timeout)
    while True:
        result = command(
            ["get", *resources, *scope, "--ignore-not-found", "-o", "name"],
            check=True, capture_output=True, text=True,
        )
        found = {line.partition("/")[2] for line in result.stdout.splitlines()}
        missing = [resource for resource in resources if resource.partition("/")[2] not in found]
        if not missing:
            return
        if time.monotonic() >= deadline:
            die(f"Timed out waiting for cert-manager resources: {', '.join(missing)}")
        time.sleep(2)


def prepare_cert_manager(service: str | None, active_services: list[str], timeout: str) -> None:
    # K3s reconciles HelmCharts asynchronously. kubectl must discover the CRDs
    # and reach the admission webhook before applying the dependent resources.
    dependent_services = {"grafana", "argo", "rancher", "portainer", "harbor"}
    if service is not None and service not in dependent_services:
        return
    if "cert-manager" not in active_services:
        return
    if service is None and not dependent_services.intersection(active_services):
        return
    print("Waiting for cert-manager CRDs and webhook before deploying dependent services...", flush=True)
    chart = Path(__file__).resolve().parents[2] / "jihwija-services" / "cert-manager.yaml"
    command(["apply", "-f", str(chart)], check=True)
    crds = ["crd/issuers.cert-manager.io", "crd/certificates.cert-manager.io"]
    wait_for_resources(crds, timeout)
    command(["wait", "--for=condition=Established", *crds, f"--timeout={timeout}"], check=True)
    deployments = ["deployment/cert-manager", "deployment/cert-manager-cainjector",
                   "deployment/cert-manager-webhook"]
    wait_for_resources(deployments, timeout, namespace="cert-manager")
    command(["wait", "--for=condition=Available", "-n", "cert-manager",
             *deployments, f"--timeout={timeout}"], check=True)
    # Available pods can precede webhook CA injection. Exercise admission
    # without persisting a certificate, including on partially deployed clusters.
    probe = """apiVersion: cert-manager.io/v1
kind: Certificate
metadata:
  generateName: jihwija-readiness-
  namespace: cert-manager
spec:
  secretName: jihwija-readiness
  dnsNames: [readiness.invalid]
  issuerRef:
    name: jihwija-readiness
"""
    deadline = time.monotonic() + parse_duration(timeout)
    while True:
        result = command(["create", "--dry-run=server", "-f", "-"], input=probe,
                         capture_output=True, text=True)
        if result.returncode == 0:
            return
        if time.monotonic() >= deadline:
            die(f"cert-manager API is not ready: {result.stderr.strip()}")
        time.sleep(2)


def wait_for_k3s_api(timeout: str) -> None:
    # Installing the service CAs can restart K3s before LDAP needs pod logs.
    deadline = time.monotonic() + parse_duration(timeout)
    while command(["get", "--raw=/readyz", "--request-timeout=5s"], capture_output=True).returncode:
        if time.monotonic() >= deadline:
            die("K3s API did not become ready after installing service certificates.")
        time.sleep(2)


def selected_workloads(service: str | None) -> dict[str, tuple[str, str]]:
    selected = [service] if service else enabled_services()
    return {name: WORKLOAD_SELECTORS[name] for name in selected}


def find_workloads(namespace: str, selector: str) -> list[str]:
    query = ["get", "deployments,statefulsets,daemonsets", "-n", namespace]
    # Alloy's operator and subcharts can put the service label on the pod
    # template alone. Check both locations so rollout targets are controllers.
    if selector.startswith(f"{SERVICE_LABEL}="):
        result = command([*query, "-o", "json"], check=True, capture_output=True, text=True)
        service = selector.partition("=")[2]
        resources = []
        for item in json.loads(result.stdout)["items"]:
            metadata = item["metadata"]
            template = item["spec"]["template"]["metadata"]
            if any(labels.get(SERVICE_LABEL) == service for labels in (
                metadata.get("labels", {}), template.get("labels", {}),
            )):
                resources.append(f"{item['kind'].lower()}/{metadata['name']}")
        return resources
    result = command(
        [*query, "-l", selector, "-o", "name"],
        check=True, capture_output=True, text=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def restart_workloads(service: str | None) -> None:
    for name, (namespace, selector) in selected_workloads(service).items():
        resources = find_workloads(namespace, selector)
        if not resources:
            die(f"Cannot redeploy {name}: no managed workloads were found.")
        for resource in resources:
            command(["rollout", "restart", resource, "-n", namespace], check=True)


def wait_for_workloads(service: str | None, timeout: str) -> None:
    deadline = time.monotonic() + parse_duration(timeout)
    for name, (namespace, selector) in selected_workloads(service).items():
        resources: list[str] = []
        minimum = WORKLOAD_MIN_COUNTS.get(name, 1)
        next_update = 0.0
        while time.monotonic() < deadline:
            resources = find_workloads(namespace, selector)
            if len(resources) >= minimum:
                break
            if time.monotonic() >= next_update:
                print(
                    f"Waiting for {name} workloads in {namespace} "
                    f"({len(resources)} of at least {minimum} found, selector {selector})...",
                    flush=True,
                )
                next_update = time.monotonic() + 30
            time.sleep(5)
        if len(resources) < minimum:
            die(
                f"Only {len(resources)} of {minimum} expected {name} workloads "
                "appeared before timeout."
            )
        print(f"Checking {name} rollouts in {namespace}...", flush=True)
        for resource in resources:
            command(["rollout", "status", resource, "-n", namespace, f"--timeout={timeout}"], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Deploy Jihwija-managed cluster services.")
    parser.add_argument("--redeploy", action="store_true")
    parser.add_argument("--timeout", default="30m")
    parser.add_argument("--ldap-bind-dn", help="Read-only account for Harbor and Rancher if init used anonymous search")
    parser.add_argument("--ldap-bind-password-file", type=Path, help="Password file for the read-only bind account")
    parser.add_argument("--rancher-admin", help="Directory user to receive Rancher administrator rights on first activation")
    parser.add_argument("--rancher-admin-password-file", type=Path, help="Transient Rancher directory administrator password")
    parser.add_argument("--service", choices=sorted(CHART_NAMES), help=argparse.SUPPRESS)
    args = parser.parse_args()
    parse_duration(args.timeout)
    deploy(args)


@ldap_state_lock()
def deploy(args):
    active_services = enabled_services()
    if args.service and args.service not in active_services:
        print(f"Skipping disabled service: {args.service}")
        return
    selected = {args.service} if args.service else set(active_services)
    ldap_services = [name for name in LDAP_SERVICES if name in selected]
    auto_ldap = ldap_services and ldap_state_read("config").get("auto_apply")
    if args.service == "harbor" or (args.service is None and "harbor" in active_services):
        wait_for_harbor_database_before_upgrade()
    manifests = render(args.service)
    prepare_cert_manager(args.service, active_services, args.timeout)
    command(["apply", "-f", "-"], check=True, input=manifests, text=True)
    ldap_charts.restore_secrets([args.service] if args.service else active_services)
    if args.redeploy:
        restart_workloads(args.service)
    if args.service == "nvidia":
        print("Setting up the NVIDIA device plugin. This may take a few minutes.", flush=True)
    wait_for_workloads(args.service, args.timeout)
    for name in ("harbor", "portainer", "grafana"):
        if name not in selected:
            continue
        print(f"Waiting for the {name.title()} ingress certificate...", flush=True)
        command(["wait", "--for=condition=Ready", "-n", "jihwija-system",
                 f"certificate/{name}-tls", f"--timeout={args.timeout}"], check=True)
        ingress = "harbor-ingress" if name == "harbor" else name
        command(["wait", f"--for=jsonpath={{.spec.tls[0].secretName}}={name}-tls",
                 "-n", "jihwija-system", f"ingress/{ingress}", f"--timeout={args.timeout}"], check=True)
    # LDAP activation checks each service over HTTPS, including Grafana's health endpoint.
    if args.service is None or auto_ldap:
        trust = [str(Path(__file__).resolve().parent / "trust-k3s-certs.py")]
        if args.service:
            trust.append("--skip-node-distribution")
            if args.service == "rancher":
                trust.extend(["--registry-host", os.environ["RANCHER_HOSTNAME"]])
        subprocess.run(trust, check=True)
        if auto_ldap:
            print("Waiting for the K3s API after installing service certificates...", flush=True)
            wait_for_k3s_api(args.timeout)
    if auto_ldap:
        ldap_access.activate_on_deploy(
            ldap_services, args.rancher_admin, args.rancher_admin_password_file,
            getattr(args, "ldap_bind_dn", None), getattr(args, "ldap_bind_password_file", None),
        )
    if args.service == "nvidia":
        return
    required = {variable for service, variable in HOSTNAMES.items() if service in selected}
    values = configured_values(required)
    for service, variable in HOSTNAMES.items():
        if service in selected:
            print(f"{service.title()}: https://{values[variable]}")


if __name__ == "__main__":
    try:
        main()
    except JihwijaError as exc:
        raise SystemExit(f"ERROR: {exc}") from exc
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from exc
