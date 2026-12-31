"""Manage confirmed service allowlists under the directory operation lock."""
from __future__ import annotations

from contextlib import contextmanager
import os
import sys

from jihwija.lib.ldap.common import (
    ldap_bind_account,
    ldap_lookup,
    ldap_password_file,
    ldap_ping,
    ldap_required_config,
    ldap_service_config,
    ldap_state_read,
    ldap_state_write,
)
from . import ldap_bootstrap, ldap_services, user_common
from jihwija.lib.config import LDAP_SERVICES, LDAP_SERVICES_READ_ACCOUNT_REQUIRED
from jihwija.lib.io.env import parse_env, write_env
from jihwija.lib.io.stdin import prompt, secure_value
from jihwija.lib.errors import JihwijaError


def require_active(service, config):
    entry = ldap_state_read("access").get(service)
    if not entry or not entry.get("active") or "pending" in entry:
        raise JihwijaError(f"Run jihwija ldap apply {service} before provisioning.")
    if not ldap_services.live(service, config, entry["users"])[1]:
        raise JihwijaError(f"{service} LDAP settings drifted. Reconcile with jihwija ldap apply {service}.")
    return entry


def preflight(username, services, hosts):
    config = ldap_state_read("config")
    if not config:
        return {}
    identity = ldap_lookup(config, username)
    for service, entry in ldap_state_read("access").items():
        for name, existing in entry["users"].items():
            if name == username or existing["id"] == identity["id"]:
                raise JihwijaError(f"LDAP identity already authorized for {service}. Check existing grants.")
    selected = set(services).intersection(LDAP_SERVICES)
    for service in sorted(selected):
        require_active(service, config)
        if hosts[service] != os.getenv(service.upper() + "_HOSTNAME"):
            raise JihwijaError(f"Use the configured {service} hostname for LDAP provisioning.")
        ldap_services.check_collision(service, identity)
    return {"ldap_identity": identity, "auth_sources": {service: "ldap" for service in selected}}


def publish(service, config, users, *, activate=False, password=None):
    access = ldap_state_read("access")
    entry = access.setdefault(service, {"users": {}, "active": False})
    entry["pending"] = users
    entry.pop("failed", None)
    ldap_state_write("access", access)
    try:
        ldap_services.apply(service, config, users, activating=activate, admin_password=password,
                            administrator=entry.get("administrator"))
    except Exception:
        entry["failed"] = True
        ldap_state_write("access", access)
        raise
    entry["users"] = users
    if service == "rancher" and not entry.get("administrator"):
        entry["administrator"] = next(iter(users))
    entry["active"] = True
    entry.pop("rotation", None)
    entry.pop("pending")
    ldap_state_write("access", access)


def check_service(service, config):
    if not ldap_service_config(service, config)["bind"] and service in LDAP_SERVICES_READ_ACCOUNT_REQUIRED:
        raise JihwijaError(f"{service} requires a read-only LDAP bind account.")


def ensure_service_account(config, services, bind_dn=None, bind_password_file=None):
    needs_account = [service for service in services if service in LDAP_SERVICES_READ_ACCOUNT_REQUIRED]
    if not needs_account or config["bind"] or config.get("service_bind"):
        return config
    if not sys.stdin.isatty() and not bind_dn:
        raise JihwijaError(
            f"{', '.join(needs_account)} requires a read-only LDAP bind account. "
            "Supply --ldap-bind-dn and --ldap-bind-password-file."
        )
    print(f"LDAP activation for {', '.join(needs_account)} needs a read-only directory account.")
    account = ldap_bind_account(bind_dn, bind_password_file)
    ldap_ping({**config, **account})
    config = dict(config, service_bind=account)
    ldap_state_write("config", config)
    return config


def activate_on_deploy(services, rancher_admin=None, rancher_password_file=None,
                       bind_dn=None, bind_password_file=None):
    """Called under the deployment lock, after ingress trust and workload readiness."""
    config = ldap_required_config()
    ldap_ping(config)
    config = ensure_service_account(config, services, bind_dn, bind_password_file)
    access = ldap_state_read("access")
    interactive = sys.stdin.isatty()
    for service in services:
        check_service(service, config)
        key = ldap_services.API_CREDENTIALS.get(service)
        if key and not os.getenv(key):
            if service == "rancher" and os.getenv("RANCHER_BOOTSTRAP_PASSWORD"):
                print("Creating the Rancher API token from the bootstrap login.", flush=True)
                credential = ldap_bootstrap.rancher_token(os.environ["RANCHER_BOOTSTRAP_PASSWORD"])
            elif service == "portainer" and os.getenv("PORTAINER_ADMIN_PASSWORD"):
                print("Initializing Portainer administrator access and creating an API key.", flush=True)
                credential = ldap_bootstrap.portainer_key(os.environ["PORTAINER_ADMIN_PASSWORD"])
            elif interactive:
                credential = secure_value(key)
            else:
                raise JihwijaError(f"Set {key} with jihwija set secret {key}, then rerun deploy.")
            os.environ[key] = credential
            write_env({**parse_env(), key: credential})

    password = None
    if "rancher" in services:
        entry = access.get("rancher", {})
        if not entry.get("users"):
            if entry.get("pending") and not rancher_admin:
                rancher_admin = next(iter(entry["pending"]))
            if not rancher_admin and interactive:
                rancher_admin = prompt("Directory username to grant Rancher administrator rights")
            if not rancher_admin:
                raise JihwijaError("Provide --rancher-admin and --rancher-admin-password-file for deployment.")
            user_common.validate_username(rancher_admin)
            identity = ldap_lookup(ldap_service_config("rancher", config), rancher_admin)
            if entry.get("pending") and entry["pending"] != {rancher_admin: identity}:
                raise JihwijaError("Retry with the original Rancher activation administrator.")
            print(f"Rancher will grant administrator rights to {rancher_admin}.")
        if not entry.get("users") or entry.get("rotation"):
            if rancher_password_file:
                password = ldap_password_file(rancher_password_file)
            elif interactive:
                password = secure_value("Rancher directory administrator password")
            else:
                raise JihwijaError("Provide --rancher-admin-password-file for deployment.")

    # Validate API access before switching any service's login mode.
    for service in services:
        entry = access.get(service, {})
        mode, _ = ldap_services.live(service, config, entry.get("users", {}))
        if not entry and mode not in {"local", "db_auth", "internal"}:
            raise JihwijaError(f"{service} has an existing external provider. Review its configuration first.")
    for service in services:
        print(f"Configuring LDAP for {service}...", flush=True)
        if service == "rancher":
            activate(service, rancher_admin, password)
        else:
            activate(service)


def activate(service, admin=None, password=None):
    config = ldap_required_config()
    check_service(service, config)
    config = ldap_service_config(service, config)
    ldap_ping(config)
    entry = ldap_state_read("access").get(service)
    users = dict(entry["users"]) if entry else {}
    if entry and "pending" in entry:
        # A failed revocation must never be undone by a retry. An incomplete
        # grant requires a fresh provisioning operation.
        users = {name: identity for name, identity in users.items() if name in entry["pending"]}
        if service == "rancher" and entry.get("rotation") and not password:
            raise JihwijaError("Resume Rancher credential rotation with --rancher-admin-password-file.")
    mode, matches = ldap_services.live(service, config, users)
    if entry and entry.get("active") and matches and "pending" not in entry and not password:
        print(f"{service} LDAP is already active and verified.")
        return
    if not entry and mode not in {"local", "db_auth", "internal"}:
        raise JihwijaError(f"{service} has an existing external provider. Review its configuration first.")
    if service == "rancher" and not users:
        if not admin:
            raise JihwijaError("Specify the directory administrator for Rancher.")
        users[admin] = ldap_lookup(config, admin)
        if entry and entry.get("pending") and entry["pending"] != users:
            raise JihwijaError("Retry with the original Rancher activation administrator.")
    for name, identity in users.items():
        if ldap_lookup(config, name) != identity:
            raise JihwijaError(f"Directory identity changed for {name}. Review the grant before reapplying.")
    publish(service, config, users, activate=True, password=password)
    print(f"{service} LDAP activated and verified.")


def rotate(config, password, admin_password):
    if not config["bind"] and not config.get("service_bind"):
        raise JihwijaError("Anonymous directory searches have no bind password to rotate.")
    access = ldap_state_read("access")
    if any(not entry.get("active") or "pending" in entry for entry in access.values()):
        raise JihwijaError("Resolve pending LDAP changes before rotating credentials.")
    if config.get("service_bind"):
        config = dict(config, service_bind=dict(config["service_bind"], password=password))
        ldap_ping(ldap_service_config("harbor", config))
        access = {service: entry for service, entry in access.items() if service in LDAP_SERVICES_READ_ACCOUNT_REQUIRED}
    else:
        config = dict(config, password=password)
        ldap_ping(config)
    for entry in access.values():
        entry["pending"] = entry["users"]
        entry["rotation"] = True
    ldap_state_write("access", {**ldap_state_read("access"), **access})
    ldap_state_write("config", config)
    for service, entry in access.items():
        publish(service, config, entry["users"], activate=True,
                password=admin_password if service == "rancher" else None)
        print(f"Updated {service} LDAP credentials.")
    print("LDAP bind password updated.")


def grant(service, identity):
    config = ldap_required_config()
    entry = require_active(service, config)
    name = identity["username"]
    if ldap_lookup(config, name) != identity:
        raise JihwijaError("Directory identity changed. Fresh approval is required.")
    users = dict(entry["users"])
    if name in users:
        if users[name] != identity:
            raise JihwijaError("Conflicting directory identity.")
        return
    users[name] = identity
    try:
        publish(service, config, users)
    except Exception:
        # An API timeout can follow a successful write. Restore the confirmed list.
        publish(service, config, entry["users"])
        raise


def revoke(service, username):
    entry = ldap_state_read("access").get(service)
    if not entry or (username not in entry["users"] and username not in entry.get("pending", {})):
        return
    config = ldap_required_config()
    users = dict(entry["users"])
    users.pop(username, None)
    if service == "rancher" and username == entry.get("administrator"):
        raise JihwijaError("The Rancher activation administrator must be managed separately.")
    publish(service, config, users)


@contextmanager
def provisioning(service, state):
    """Harbor needs LDAP visibility before it can resolve project membership."""
    if state.get("auth_sources", {}).get(service) != "ldap":
        yield
        return
    identity = state["ldap_identity"]
    try:
        if service == "harbor":
            grant(service, identity)
        yield
        if service != "harbor":
            grant(service, identity)
    except BaseException:
        revoke(service, identity["username"])
        raise


def grafana_grant(username):
    state = user_common.load_state(username)
    if not state.get("ldap_identity") or not state.get("provisioned"):
        raise JihwijaError("Grafana requires a fully provisioned LDAP user.")
    if state["ldap_identity"]["username"] != username:
        raise JihwijaError("Managed username and LDAP identity disagree.")
    grant("grafana", state["ldap_identity"])
    state["auth_sources"]["grafana"] = "ldap"
    user_common.save_state(username, state)


def grafana_revoke(username):
    revoke("grafana", username)
    state = user_common.load_state(username)
    if "grafana" in state.get("auth_sources", {}):
        del state["auth_sources"]["grafana"]
        user_common.save_state(username, state)


def status():
    config = ldap_required_config()
    access = ldap_state_read("access")
    for service in LDAP_SERVICES:
        entry = access.get(service, {})
        users = entry.get("users", {})
        try:
            mode, matches = ldap_services.live(service, config, users)
        except JihwijaError as exc:
            mode, matches = str(exc), False
        if not config["bind"] and not config.get("service_bind") and service in LDAP_SERVICES_READ_ACCOUNT_REQUIRED:
            state = "requires bind account"
        elif entry.get("failed"):
            state = "failed"
        elif "pending" in entry:
            state = "pending"
        elif entry.get("active"):
            state = "active" if matches else "drifted or unavailable"
        else:
            state = "pending activation"
        print(f"{service}  {state}  live mode {mode}  confirmed allowlist {', '.join(sorted(users)) or '(empty)'}")
        if "pending" in entry:
            print(f"  Requested allowlist {', '.join(sorted(entry['pending'])) or '(empty)'}")
