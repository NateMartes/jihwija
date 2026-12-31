"""Service-specific LDAP controls. Never forward provider response bodies to logs."""
from __future__ import annotations

import os
import time
from urllib.parse import urlencode

import requests

from jihwija.lib.ldap.common import ldap_restricted_filter, ldap_service_config
from . import ldap_charts, platform_common
from jihwija.lib.config import validate_hostname
from jihwija.lib.errors import JihwijaError

API_CREDENTIALS = {
    "harbor": "HARBOR_ADMIN_PASSWORD",
    "rancher": "RANCHER_TOKEN",
    "portainer": "PORTAINER_API_KEY",
}


def api(service, method, path, body=None, **kwargs):
    host = os.getenv(service.upper() + "_HOSTNAME")
    if not host:
        raise JihwijaError(f"Set {service.upper()}_HOSTNAME first.")
    validate_hostname(host)
    key = API_CREDENTIALS[service]
    headers = {
        "harbor": lambda secret: platform_common.harbor_headers("admin", secret),
        "rancher": platform_common.rancher_headers,
        "portainer": platform_common.portainer_headers,
    }[service]
    secret = os.getenv(key)
    if not secret:
        raise JihwijaError(f"Set {key} first.")
    try:
        # A successful public ping can precede ingress routing to the new Harbor core.
        # The LDAP probe tests connectivity without changing authentication settings.
        probe = service == "harbor" and method == "POST" and path == "/api/v2.0/ldap/ping"
        deadline = time.monotonic() + 60
        while True:
            response = requests.request(
                method, f"https://{host}{path}", headers=headers(secret), json=body,
                timeout=30, allow_redirects=False, verify=platform_common.service_ca_bundle(), **kwargs,
            )
            if not probe or response.status_code not in (502, 503, 504) or time.monotonic() >= deadline:
                break
            print(f"Harbor LDAP probe returned HTTP {response.status_code}. Retrying in 2s.", flush=True)
            time.sleep(2)
        if not 200 <= response.status_code < 300:
            raise JihwijaError(f"{service} {method} failed with HTTP {response.status_code}.")
        return response.json() if response.content else {}
    except requests.exceptions.SSLError as exc:
        raise JihwijaError(f"{service} HTTPS certificate verification failed for {host}.") from exc
    except (requests.RequestException, ValueError) as exc:
        raise JihwijaError(f"{service} API request failed. Check HTTPS trust and connectivity.") from exc


def harbor_settings(config, users):
    scheme = "ldaps" if config["tls"] else "ldap"
    return {
        "ldap_url": f"{scheme}://{config['host']}:{config['port']}",
        "ldap_base_dn": config["base"], "ldap_search_dn": config["bind"],
        "ldap_uid": config["attribute"], "ldap_scope": 2,
        "ldap_filter": ldap_restricted_filter(config, users),
        "ldap_verify_cert": config["tls"], "ldap_timeout": 10,
    }


def check_collision(service, identity):
    name = identity["username"]
    if service == "harbor":
        users = api(service, "GET", "/api/v2.0/users?" + urlencode({"username": name}))
        if any(user["username"].casefold() == name.casefold() for user in users):
            raise JihwijaError("Existing Harbor account conflicts with the LDAP identity.")
    elif service == "portainer":
        users = api(service, "GET", "/api/users")
        if any(user["Username"].casefold() == name.casefold() for user in users):
            raise JihwijaError("Existing Portainer account conflicts with the LDAP identity.")
        endpoints = api(service, "GET", "/api/endpoints")
        if any(endpoint["Name"] == name + "-docker" for endpoint in endpoints):
            raise JihwijaError("Existing Portainer environment conflicts with the LDAP identity.")
    elif service == "rancher":
        users = api(service, "GET", "/apis/management.cattle.io/v3/users")["items"]
        if any(user.get("username", "").casefold() == name.casefold() for user in users):
            raise JihwijaError("Existing Rancher account conflicts with the LDAP identity.")
        bindings = api(service, "GET", "/apis/management.cattle.io/v3/globalrolebindings")["items"]
        if any(binding["metadata"]["name"] == f"grb-{name}-user" for binding in bindings):
            raise JihwijaError("Existing Rancher role binding conflicts with the LDAP identity.")


def harbor_live():
    return api("harbor", "GET", "/api/v2.0/configurations")


def wait_for_ingress(service, path):
    # The deployment can be ready before Traefik sees the replacement endpoints.
    host = validate_hostname(os.environ[service.upper() + "_HOSTNAME"])
    deadline = time.monotonic() + 60
    while True:
        try:
            response = requests.get(f"https://{host}{path}", timeout=5, allow_redirects=False,
                                    verify=platform_common.service_ca_bundle())
            if response.status_code == 200:
                return
            if response.status_code not in (502, 503, 504):
                raise JihwijaError(f"{service} ingress health check returned HTTP {response.status_code}.")
        except requests.exceptions.SSLError as exc:
            raise JihwijaError(f"{service} HTTPS certificate verification failed for {host}.") from exc
        except (requests.ConnectionError, requests.Timeout):
            pass
        if time.monotonic() >= deadline:
            raise JihwijaError(f"Timed out waiting for {service} ingress after the LDAP rollout.")
        time.sleep(2)


def harbor_apply(config, users, activating):
    current = harbor_live()["auth_mode"]
    if current["value"] != "ldap_auth":
        if not activating or current["value"] != "db_auth":
            raise JihwijaError("Conflicting Harbor authentication mode.")
        if not current["editable"]:
            raise JihwijaError("Harbor has existing users and has locked its authentication mode.")
    if activating and config["ca"] and not ldap_charts.matches("harbor", config, users):
        ldap_charts.apply("harbor", config, users)
        wait_for_ingress("harbor", "/api/v2.0/ping")
    settings = harbor_settings(config, users)
    if activating:
        settings["ldap_search_password"] = config["password"]
        api("harbor", "POST", "/api/v2.0/ldap/ping", settings)
        settings["auth_mode"] = "ldap_auth"
    else:
        settings = {"ldap_filter": settings["ldap_filter"]}
    api("harbor", "PUT", "/api/v2.0/configurations", settings)


def portainer_settings(config, users):
    return {
        "URL": f"{config['host']}:{config['port']}", "ReaderDN": config["bind"],
        "AnonymousMode": not config["bind"], "AutoCreateUsers": False, "StartTLS": False,
        "TLSConfig": {"TLS": config["tls"], "TLSSkipVerify": False},
        "SearchSettings": [{
            "BaseDN": config["base"], "UserNameAttribute": config["attribute"],
            "Filter": ldap_restricted_filter(config, users),
        }],
    }


def portainer_apply(config, users, activating):
    current = api("portainer", "GET", "/api/settings")
    if current["AuthenticationMethod"] not in ([1, 2] if activating else [2]):
        raise JihwijaError("Conflicting Portainer authentication mode.")
    settings = portainer_settings(config, users)
    if activating:
        if config["ca"]:
            api("portainer", "POST", "/api/upload/tls/ca",
                data={"folder": "ldap"}, files={"file": ("ca.crt", config["ca"])})
        if config["bind"]:
            settings["Password"] = config["password"]
    api("portainer", "PUT", "/api/settings", {"AuthenticationMethod": 2, "LDAPSettings": settings})


def provider(config):
    return "activedirectory" if config["kind"] == "active-directory" else "openldap"


def principal(config, identity):
    return f"{provider(config)}_user://{identity['dn']}"


def rancher_settings(config, users):
    ad = provider(config) == "activedirectory"
    settings = {
        "enabled": True, "accessMode": "restricted",
        "allowedPrincipalIds": sorted(principal(config, identity) for identity in users.values()),
        "servers": [config["host"]], "port": config["port"], "tls": config["tls"],
        "starttls": False, "certificate": config["ca"], "connectionTimeout": 10000,
        "searchUsingServiceAccount": True,
        "userLoginAttribute": config["attribute"], "userSearchAttribute": config["attribute"],
        "userNameAttribute": "cn", "userSearchBase": config["base"],
        "userObjectClass": "user" if ad else "inetOrgPerson",
        "userLoginFilter": ldap_restricted_filter(config, users),
        "userSearchFilter": config["filter"], "userMemberAttribute": "memberOf",
        "groupSearchBase": config["group"], "groupObjectClass": "group" if ad else "groupOfNames",
        "groupNameAttribute": "cn", "groupSearchAttribute": "cn",
        "groupMemberUserAttribute": "distinguishedName" if ad else "entryDN",
        "groupMemberMappingAttribute": "member", "groupDNAttribute": "distinguishedName" if ad else "entryDN",
        "serviceAccountUsername" if ad else "serviceAccountDistinguishedName": config["bind"],
    }
    if ad:
        settings.update(userEnabledAttribute="userAccountControl", userDisabledBitMask=2)
    return settings


def rancher_live(config):
    providers = api("rancher", "GET", "/v3/authConfigs")["data"]
    name = provider(config)
    if any(item.get("enabled") and item["id"] not in {"local", name} for item in providers):
        raise JihwijaError("Rancher already has another external provider enabled.")
    if not any(item["id"] == name for item in providers):
        raise JihwijaError(f"Rancher provider {name} is unavailable.")
    # The collection can return stale provider defaults immediately after testAndApply.
    return api("rancher", "GET", "/v3/authConfigs/" + name)


def rancher_apply(config, users, activating, admin_password, administrator=None):
    current = rancher_live(config)
    settings = rancher_settings(config, users)
    ad = provider(config) == "activedirectory"
    path = "/v3/activeDirectoryConfigs/activedirectory" if ad else "/v3/openLdapConfigs/openldap"
    if not current.get("enabled") or admin_password:
        if not activating or not admin_password:
            raise JihwijaError("Rancher activation requires an explicit directory administrator.")
        settings["serviceAccountPassword"] = config["password"]
        key = "activeDirectoryConfig" if ad else "ldapConfig"
        payload = {key: settings, "username": administrator or next(iter(users)),
                   "password": admin_password}
        if ad:
            payload["enabled"] = True
        api("rancher", "POST", path + "?action=testAndApply", payload)
    else:
        # Avoid repeating the administrator mapping during ordinary provisioning.
        keys = ("accessMode", "allowedPrincipalIds", "userLoginFilter")
        api("rancher", "PUT", path, {key: settings[key] for key in keys})


def live(service, config, users):
    """Return the live mode and whether it enforces precisely the requested list."""
    config = ldap_service_config(service, config)
    if service == "harbor":
        current = harbor_live()
        mode = current["auth_mode"]["value"]
        if mode != "ldap_auth":
            return mode, False
        expected = harbor_settings(config, users)
        matches = all(current.get(k, {}).get("value") == v for k, v in expected.items())
        if matches and config["ca"]:
            matches = ldap_charts.matches(service, config, users)
        return mode, matches
    if service == "portainer":
        current = api(service, "GET", "/api/settings")
        mode = {1: "internal", 2: "ldap", 3: "oauth"}.get(current["AuthenticationMethod"], "unknown")
        if mode != "ldap":
            return mode, False
        settings = current["LDAPSettings"]
        expected = portainer_settings(config, users)
        tls = expected.pop("TLSConfig")
        matches = all(settings.get(k) == v for k, v in expected.items())
        return mode, matches and all(settings["TLSConfig"].get(k) == v for k, v in tls.items())
    if service == "rancher":
        current = rancher_live(config)
        if not current.get("enabled"):
            return "local", False
        expected = rancher_settings(config, users)
        keys = ("accessMode", "userLoginFilter", "servers", "port", "tls", "userLoginAttribute",
                "userSearchBase", "searchUsingServiceAccount")
        matches = all(current.get(k) == expected[k] for k in keys)
        return provider(config), matches and sorted(current.get("allowedPrincipalIds", [])) == expected["allowedPrincipalIds"]
    values = ldap_charts.chart_values("grafana")
    if not values.get("grafana.ini", {}).get("auth.ldap", {}).get("enabled"):
        return "local", False
    return "ldap", ldap_charts.matches("grafana", config, users)


def apply(service, config, users, activating=False, admin_password=None, administrator=None):
    config = ldap_service_config(service, config)
    if service == "harbor":
        harbor_apply(config, users, activating)
    elif service == "portainer":
        portainer_apply(config, users, activating)
    elif service == "rancher":
        rancher_apply(config, users, activating, admin_password, administrator)
    else:
        ldap_charts.apply(service, config, users)
        wait_for_ingress("grafana", "/api/health")
    if not live(service, config, users)[1]:
        raise JihwijaError(f"Could not verify the {service} LDAP allowlist.")
