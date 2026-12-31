"""Keep LDAP credentials in Secrets and chart overrides in the managed deployment."""
from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import time

import yaml

from jihwija.lib.ldap.common import ldap_required_config, ldap_restricted_filter, ldap_state_read
from jihwija.lib.kubernetes.common import kubectl_command
from jihwija.lib.errors import JihwijaError

NAMESPACE = "jihwija-system"
SECRET = "jihwija-grafana-ldap"
CA_SECRET = "jihwija-harbor-ldap-ca"
REVISION = "jihwija.io/ldap-revision"


def kubectl(*args, body=None):
    result = subprocess.run(
        [*kubectl_command(), *args], input=json.dumps(body) if body is not None else None,
        text=True, capture_output=True,
    )
    if result.returncode:
        raise JihwijaError(f"Kubernetes LDAP operation failed ({args[0]} {args[1]}).")
    return result.stdout


def get(kind, name, namespace=NAMESPACE):
    return json.loads(kubectl("get", kind, name, "-n", namespace, "-o", "json"))


def chart_values(service):
    chart = get("helmchart", service, "kube-system")
    return yaml.safe_load(chart["spec"]["valuesContent"])


def configure_values(service, values, config, users):
    if service == "harbor" and config["ca"]:
        values["caBundleSecretName"] = CA_SECRET
    elif service == "grafana":
        values["grafana.ini"] = {
            "auth.ldap": {"enabled": True, "allow_sign_up": True, "config_file": "/etc/grafana/ldap.toml"},
            "auth.basic": {"enabled": True},
        }
        values["ldap"] = {"enabled": True, "existingSecret": SECRET}
        if config["ca"]:
            values["extraSecretMounts"] = [{
                "name": "ldap-ca", "secretName": SECRET, "mountPath": "/etc/grafana/ldap-ca",
                "readOnly": True,
            }]
        revision = hashlib.sha256(grafana_toml(config, users).encode()).hexdigest()
        values.setdefault("podAnnotations", {})[REVISION] = revision


def overlay(documents):
    access = ldap_state_read("access")
    if not access:
        return
    config = ldap_required_config()
    for document in documents:
        if document.get("kind") != "HelmChart":
            continue
        service = document["metadata"]["name"]
        entry = access.get(service)
        if not entry or service not in {"grafana", "harbor"}:
            continue
        spec = document["spec"]
        values = yaml.safe_load(spec["valuesContent"])
        configure_values(service, values, config, entry["users"])
        spec["valuesContent"] = yaml.safe_dump(values, sort_keys=False)


def grafana_toml(config, users):
    # TOML basic strings share JSON's escaping rules for these single-line values.
    quote = json.dumps
    search = f"(&{ldap_restricted_filter(config, users)}({config['attribute']}=%s))"
    tls = str(config["tls"]).lower()
    ca = "/etc/grafana/ldap-ca/ca.crt" if config["ca"] else ""
    return f"""[[servers]]
host = {quote(config["host"])}
port = {config["port"]}
use_ssl = {tls}
start_tls = false
ssl_skip_verify = false
root_ca_cert = {quote(ca)}
bind_dn = {quote(config["bind"])}
bind_password = {quote(config["password"])}
search_filter = {quote(search)}
search_base_dns = [{quote(config["base"])}]

[servers.attributes]
username = {quote(config["attribute"])}
name = "givenName"
surname = "sn"
email = "mail"

[[servers.group_mappings]]
group_dn = "*"
org_role = "Viewer"
"""


def secret_data(service, config, users):
    data = {}
    if service == "grafana":
        data["ldap-toml"] = grafana_toml(config, users)
    if config["ca"]:
        data["ca.crt"] = config["ca"]
    return {key: base64.b64encode(value.encode()).decode() for key, value in data.items()}


def ready(service, values):
    name = "grafana" if service == "grafana" else "harbor-core"
    deployment = get("deployment", name)
    template = deployment["spec"]["template"]
    volumes = template["spec"].get("volumes", [])
    mounted = {v.get("secret", {}).get("secretName") for v in volumes}
    if service == "harbor":
        return CA_SECRET in mounted
    revision = values["podAnnotations"][REVISION]
    return SECRET in mounted and template["metadata"].get("annotations", {}).get(REVISION) == revision


def matches(service, config, users):
    values = chart_values(service)
    expected = dict(values)
    if "podAnnotations" in expected:
        expected["podAnnotations"] = dict(expected["podAnnotations"])
    configure_values(service, expected, config, users)
    secret = SECRET if service == "grafana" else CA_SECRET
    return (values == expected and ready(service, expected)
            and get("secret", secret)["data"] == secret_data(service, config, users))


def apply_secret(service, config, users):
    name = SECRET if service == "grafana" else CA_SECRET
    secret = {
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"jihwija.io/service": service}},
        "data": secret_data(service, config, users),
    }
    # Avoid a client-side last-applied annotation containing the bind password.
    kubectl("apply", "--server-side", "-f", "-", body=secret)


def restore_secrets(services):
    """Service reinstallation can recreate the entire target namespace."""
    access = ldap_state_read("access")
    if not access:
        return
    config = ldap_required_config()
    for service in ("grafana", "harbor"):
        if service in services and service in access and (service == "grafana" or config["ca"]):
            apply_secret(service, config, access[service]["users"])


def apply(service, config, users):
    values = chart_values(service)
    configure_values(service, values, config, users)
    apply_secret(service, config, users)
    patch = {"spec": {"valuesContent": yaml.safe_dump(values, sort_keys=False)}}
    kubectl("patch", "helmchart", service, "-n", "kube-system", "--type=merge", "--patch", json.dumps(patch))
    deadline = time.monotonic() + 900
    while not ready(service, values):
        if time.monotonic() >= deadline:
            raise JihwijaError(f"Timed out waiting for the {service} LDAP chart update.")
        time.sleep(3)
    workload = "grafana" if service == "grafana" else "harbor-core"
    kubectl("rollout", "status", "deployment/" + workload, "-n", NAMESPACE, "--timeout=15m")
    if not matches(service, config, users):
        raise JihwijaError(f"Could not verify the {service} LDAP configuration.")
