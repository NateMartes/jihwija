"""Obtain administrator API credentials for first-time LDAP deployment."""
from __future__ import annotations

import os
import re
import time

import requests

from . import ldap_charts, platform_common
from jihwija.lib.config import validate_hostname
from jihwija.lib.errors import JihwijaError


def request(service, method, path, *, body=None, headers=None, allowed=()):
    hostname = validate_hostname(os.environ[service.upper() + "_HOSTNAME"])
    try:
        result = requests.request(
            method, f"https://{hostname}{path}", headers=headers, json=body,
            timeout=30, allow_redirects=False, verify=platform_common.service_ca_bundle(),
        )
    except requests.RequestException as exc:
        raise JihwijaError(f"Could not reach the {service} administrator API over HTTPS.") from exc
    if result.status_code not in allowed and not 200 <= result.status_code < 300:
        raise JihwijaError(f"{service} administrator setup failed at {path} (HTTP {result.status_code}).")
    return result


def rancher_token(password):
    # Rancher can serve HTTPS while its user controllers recover from a K3s restart.
    # Retry the login only, since repeating token creation could leave duplicate keys.
    transient = (500, 502, 503, 504)
    for delay in (2, 4, 8, 16, 30, 0):
        login = request("rancher", "POST", "/v3-public/localProviders/local?action=login",
                        body={"username": "admin", "password": password, "responseType": "json"},
                        allowed=transient if delay else ())
        if login.status_code not in transient:
            break
        print(f"Rancher bootstrap login returned HTTP {login.status_code}. Retrying in {delay}s.", flush=True)
        time.sleep(delay)
    session = platform_common.rancher_headers(login.json()["token"])
    token = request("rancher", "POST", "/v3/tokens", headers=session,
                    body={"type": "token", "description": "Jihwija LDAP provisioning",
                          "ttl": 30 * 24 * 60 * 60 * 1000})
    return token.json()["token"]


def portainer_setup_header():
    logs = ldap_charts.kubectl("logs", "deployment/portainer", "-n", ldap_charts.NAMESPACE)
    logs = re.sub(r"\x1b\[[0-9;]*m", "", logs)
    tokens = re.findall(r"\bsetup_token=([^\s]+)", logs)
    if not tokens:
        raise JihwijaError("Portainer did not provide a setup token in its current pod logs.")
    return {"X-Setup-Token": tokens[-1]}


def portainer_key(password):
    check = "/api/users/admin/check"
    status = request("portainer", "GET", check, allowed=(303, 404))
    if status.status_code == 303 and "Administrator initialization timeout" in status.text:
        # Portainer closes its initial setup window while other charts start.
        ldap_charts.kubectl("rollout", "restart", "deployment/portainer", "-n", ldap_charts.NAMESPACE)
        ldap_charts.kubectl("rollout", "status", "deployment/portainer", "-n", ldap_charts.NAMESPACE,
                            "--timeout=5m")
        deadline = time.monotonic() + 60
        while status.status_code in (303, 502, 503) and time.monotonic() < deadline:
            time.sleep(2)
            status = request("portainer", "GET", check, allowed=(303, 404, 502, 503))
    if status.status_code == 404:
        request("portainer", "POST", "/api/users/admin/init",
                headers=portainer_setup_header(),
                body={"Username": "admin", "Password": password})
    elif not status.ok or status.status_code == 303:
        raise JihwijaError("Portainer administrator initialization is unavailable.")
    login = request("portainer", "POST", "/api/auth", body={"Username": "admin", "Password": password})
    session = {"Authorization": "Bearer " + login.json()["jwt"]}
    user = request("portainer", "GET", "/api/users/me", headers=session).json()
    token = request("portainer", "POST", f"/api/users/{user['Id']}/tokens", headers=session,
                    body={"password": password, "description": "Jihwija LDAP provisioning"})
    return token.json()["rawAPIKey"]
