"""Read-only LDAP client and protected cluster configuration."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import ssl
import sys
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from uuid import UUID

from . import user_common
from .jihwija_common import (
    JihwijaError, atomic_write, prompt, prompt_bool, secure_value, validate_hostname,
)

SERVICES = ("harbor", "rancher", "portainer", "grafana")
ACCOUNT_SERVICES = ("harbor", "rancher")
WARNING = (
    "Harbor can lock its authentication mode after users are added. "
    "Disabling Rancher LDAP can remove users, bindings and tokens. "
    "Portainer retains its initial emergency administrator."
)


def state_path(name):
    return user_common.STATE_ROOT / f".ldap-{name}.json"


def read(name):
    try:
        return json.loads(state_path(name).read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise JihwijaError(f"Cannot read protected LDAP {name} state.") from exc


def write(name, data):
    atomic_write(state_path(name), json.dumps(data, sort_keys=True) + "\n", 0o600)


def serialized(func):
    """Hold one lock across service changes and the corresponding user state writes."""
    @wraps(func)
    def locked(*args, **kwargs):
        root = user_common.STATE_ROOT
        try:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(root, 0o700)
            lock_path = root / ".ldap.lock"
            with lock_path.open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    print(
                        f"Waiting for another Jihwija operation to release {lock_path}. "
                        "Check for a running deployment or user operation. Press Ctrl+C to cancel.",
                        file=sys.stderr, flush=True,
                    )
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                    except KeyboardInterrupt:
                        raise SystemExit(130) from None
                return func(*args, **kwargs)
        except JihwijaError as exc:
            user_common.die(str(exc))
    return locked


def add_options(parser):
    group = parser.add_argument_group("Read-only directory access")
    group.add_argument("--ldap", action=argparse.BooleanOptionalAction,
                       help="Enable LDAP on all supported services during deployment")
    group.add_argument("--ldaps", action=argparse.BooleanOptionalAction, help="Verify TLS (default)")
    group.add_argument("--allow-plaintext-ldap", action="store_true")
    group.add_argument("--ldap-type", choices=("openldap", "active-directory"))
    group.add_argument("--ldap-host")
    group.add_argument("--ldap-port", type=int)
    group.add_argument("--ldap-base-dn")
    group.add_argument("--ldap-group-base-dn")
    group.add_argument("--ldap-bind-dn", help="Optional read-only bind DN for directory searches")
    group.add_argument("--ldap-username-attribute")
    group.add_argument("--ldap-filter")
    group.add_argument("--ldap-ca-file", type=Path)
    group.add_argument("--ldap-bind-password-file", type=Path, help="Bind password for unattended authenticated search")


def required_config():
    config = read("config")
    if not config:
        raise JihwijaError("LDAP is disabled. Use jihwija init INVENTORY --ldap first.")
    return config


def service_config(service, config):
    # Adding a service account must not change anonymous Grafana or Portainer logins.
    if service in ACCOUNT_SERVICES and config.get("service_bind"):
        return {**config, **config["service_bind"]}
    return config


def password_file(path):
    try:
        value = path.read_text().rstrip("\r\n")
    except OSError as exc:
        raise JihwijaError("Cannot read the LDAP password file.") from exc
    if not value or any(c in value for c in "\r\n\0"):
        raise JihwijaError("Expected a single nonempty password.")
    return value


class AnonymousSearchUnavailable(JihwijaError):
    """The directory did not permit an anonymous search or returned no users."""


def bind_account(dn=None, path=None):
    if not dn and path:
        raise JihwijaError("A password file requires --ldap-bind-dn.")
    if dn is None and sys.stdin.isatty():
        dn = prompt("Read-only LDAP bind DN")
    if not dn or not dn.strip() or any(c in dn for c in "\r\n\0"):
        raise JihwijaError("Provide a valid read-only bind DN with --ldap-bind-dn.")
    if path:
        password = password_file(path)
    elif sys.stdin.isatty():
        password = secure_value("LDAP bind password")
    else:
        raise JihwijaError("Provide --ldap-bind-password-file for unattended setup.")
    if not password or any(c in password for c in "\r\n\0"):
        raise JihwijaError("Expected a single nonempty password.")
    return {"bind": dn, "password": password}


def check_initial_search(config):
    try:
        check(config)
    except AnonymousSearchUnavailable as exc:
        if not sys.stdin.isatty():
            raise JihwijaError(f"{exc} Provide --ldap-bind-dn and --ldap-bind-password-file.") from exc
        print(f"{exc} Try a read-only LDAP account.")
        config = {**config, **bind_account()}
        check(config)
    return config


def configure(args):
    existing = read("config")
    interactive = sys.stdin.isatty()
    options = any(value is not None for key, value in vars(args).items()
                  if key.startswith("ldap_") or key == "ldaps") or args.allow_plaintext_ldap
    enabled = args.ldap
    if options and enabled is not True:
        raise JihwijaError("Directory options require explicit --ldap.")
    if enabled is not False and (interactive or enabled):
        print(WARNING)
    if enabled is None:
        enabled = prompt_bool(
            "Enable LDAP for all supported services during deployment (Harbor, Rancher, Portainer, Grafana)?",
            bool(existing),
        ) if interactive else bool(existing)
    if read("access") and not enabled:
        raise JihwijaError("LDAP is active or pending. Use jihwija ldap status and reconcile before changing settings.")
    if not enabled:
        return {}
    if existing and not options:
        # A noninteractive reinitialization without --ldap preserves the saved choice.
        config = existing if args.ldap is None and not interactive else dict(existing, auto_apply=True)
        return check_initial_search(config)

    def field(key, label, default=None):
        value = getattr(args, "ldap_" + key)
        if value is None:
            value = prompt(label, default) if interactive else default
        if not value or any(c in str(value) for c in "\r\n\0"):
            raise JihwijaError(f"Provide --ldap-{key.replace('_', '-')} with a valid value.")
        return value

    tls = args.ldaps
    if tls is None:
        tls = prompt_bool("Use LDAPS with certificate verification?", True) if interactive else True
    if not tls:
        print("WARNING: Plain LDAP exposes bind and user credentials on the network.")
        if args.ldap_ca_file:
            raise JihwijaError("--ldap-ca-file requires LDAPS.")
        if not args.allow_plaintext_ldap and not (interactive and prompt_bool("Allow plaintext LDAP?")):
            raise JihwijaError("Plain LDAP requires explicit confirmation or --allow-plaintext-ldap.")
    elif args.allow_plaintext_ldap:
        raise JihwijaError("--allow-plaintext-ldap requires --no-ldaps.")

    kind = field("type", "Directory type (openldap or active-directory)", "openldap")
    if kind not in {"openldap", "active-directory"}:
        raise JihwijaError("Expected openldap or active-directory.")
    ad = kind == "active-directory"
    host = validate_hostname(field("host", "Directory hostname"))
    port = int(field("port", "Directory port", "636" if tls else "389"))
    if not 1 <= port <= 65535:
        raise JihwijaError("Invalid LDAP port.")
    base = field("base_dn", "User search base DN")
    group = field("group_base_dn", "Group search base DN", base)
    attribute = field("username_attribute", "Username attribute", "sAMAccountName" if ad else "uid")
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]*", attribute):
        raise JihwijaError("Invalid LDAP username attribute.")
    search = field("filter", "LDAP user filter", "(objectClass=user)" if ad else "(objectClass=inetOrgPerson)")
    if not search.startswith("(") or not search.endswith(")") or "%" in search:
        raise JihwijaError("Use a parenthesized LDAP filter without format placeholders.")
    ca_path = args.ldap_ca_file
    if tls and not ca_path and interactive:
        value = prompt("PEM CA bundle path (blank for system trust)")
        ca_path = Path(value) if value else None
    ca = ""
    if ca_path:
        try:
            ca = ca_path.read_text()
            if "PRIVATE KEY" in ca or "BEGIN CERTIFICATE" not in ca:
                raise ValueError
            ssl.create_default_context(cadata=ca)
        except (OSError, ValueError) as exc:
            raise JihwijaError("Expected a readable PEM CA certificate bundle.") from exc
    config = dict(kind=kind, host=host, port=port, tls=tls, base=base, group=group,
                  bind="", attribute=attribute, filter=search, ca=ca, password="")
    if args.ldap_bind_dn or args.ldap_bind_password_file:
        config.update(bind_account(args.ldap_bind_dn, args.ldap_bind_password_file))
    if config == {key: value for key, value in existing.items() if key not in {"auto_apply", "service_bind"}}:
        if "service_bind" in existing:
            config["service_bind"] = existing["service_bind"]
    elif read("access"):
        raise JihwijaError("Cannot replace an active directory. Use jihwija ldap status.")
    config["auto_apply"] = True
    return check_initial_search(config)


def save_config(config):
    if config:
        if read("config") != config:
            write("config", config)
        if config.get("auto_apply"):
            print("LDAP configured. Deployment will activate LDAP for enabled services.")
        else:
            print("Saved LDAP configuration retained. Run init with --ldap to enable automatic activation.")
        if not config["bind"] and not config.get("service_bind"):
            print("Anonymous search is available. Deployment will request a bind account for Harbor or Rancher.")
        print("For a fresh deployment, set HARBOR_ADMIN_PASSWORD, RANCHER_BOOTSTRAP_PASSWORD "
              "and PORTAINER_ADMIN_PASSWORD for the enabled services.")
        print("Deployment can also use existing RANCHER_TOKEN and PORTAINER_API_KEY credentials.")
        print("Rancher requires a directory administrator login.")
        print("Grafana requires individual grafana-viewer grants.")
    else:
        state_path("config").unlink(missing_ok=True)


@contextmanager
def connection(config):
    import ldap3

    tls = None
    if config["tls"]:
        # ldap3 2.9 uses a legacy hostname matcher which ignores IP SANs.
        # Delegate both chain and DNS/IP verification to Python's SSL context.
        class VerifiedTLS(ldap3.Tls):
            def wrap_socket(self, connection, do_handshake=False):
                context = ssl.create_default_context(cadata=config["ca"] or None)
                connection.socket = context.wrap_socket(
                    connection.socket, server_hostname=config["host"],
                    do_handshake_on_connect=do_handshake,
                )

        tls = VerifiedTLS(validate=ssl.CERT_REQUIRED)
    server = ldap3.Server(config["host"], port=config["port"], use_ssl=config["tls"],
                         tls=tls, connect_timeout=10, get_info=ldap3.NONE)
    if bool(config["bind"]) != bool(config["password"]):
        raise JihwijaError("The bind DN and password must be provided together.")
    client = ldap3.Connection(server, user=config["bind"] or None, password=config["password"] or None,
                              authentication=ldap3.SIMPLE if config["bind"] else ldap3.ANONYMOUS,
                              auto_referrals=False, receive_timeout=15, read_only=True,
                              check_names=False, raise_exceptions=True)
    try:
        if not client.bind():
            raise JihwijaError("LDAP bind failed.")
        yield client
    except (ldap3.core.exceptions.LDAPException, OSError, ValueError, TypeError) as exc:
        if not config["bind"] and isinstance(exc, (
            ldap3.core.exceptions.LDAPInsufficientAccessRightsResult,
            ldap3.core.exceptions.LDAPInappropriateAuthenticationResult,
            ldap3.core.exceptions.LDAPNoSuchObjectResult,
            ldap3.core.exceptions.LDAPStrongerAuthRequiredResult,
        )):
            raise AnonymousSearchUnavailable("Anonymous LDAP search was denied or the search base is unavailable.") from exc
        raise JihwijaError("LDAP connection failed. Check TLS, bind credentials, search base and filter.") from exc
    finally:
        client.unbind()


def check(config):
    from ldap3.core.exceptions import LDAPSizeLimitExceededResult

    with connection(config) as client:
        try:
            client.search(config["base"], config["filter"], attributes=["1.1"], size_limit=1)
        except LDAPSizeLimitExceededResult:
            # The server successfully matched more than one directory entry.
            pass
        if not client.entries:
            if not config["bind"]:
                raise AnonymousSearchUnavailable("Anonymous LDAP search returned no users.")
            raise JihwijaError("LDAP search returned no users. Check the base, filter and read permissions.")


def lookup(config, username):
    from ldap3.utils.conv import escape_filter_chars

    if username.casefold() in {"admin", "administrator", "root"}:
        raise JihwijaError("Reserved administrator name.")
    attribute = config["attribute"]
    ad = config["kind"] == "active-directory"
    identifier = "objectGUID" if ad else "entryUUID"
    query = f"(&{config['filter']}({attribute}={escape_filter_chars(username)}))"
    with connection(config) as client:
        client.search(config["base"], query, attributes=[attribute, identifier], size_limit=2)
        if len(client.entries) != 1:
            raise JihwijaError("Expected exactly one matching LDAP identity.")
        entry = client.entries[0]
        names = entry[attribute].raw_values
        ids = entry[identifier].raw_values
        if names != [username.encode()] or len(ids) != 1:
            raise JihwijaError("LDAP username must match exactly and have a unique stable identifier.")
        try:
            uid = UUID(bytes_le=ids[0]) if ad else UUID(ids[0].decode())
        except ValueError as exc:
            raise JihwijaError("Invalid directory identifier.") from exc
        return {"username": username, "id": str(uid), "dn": entry.entry_dn}


def restricted_filter(config, users):
    from ldap3.utils.conv import escape_filter_chars

    matches = []
    for name, identity in sorted(users.items()):
        uid = UUID(identity["id"])
        if config["kind"] == "active-directory":
            identifier = "objectGUID=" + "".join(f"\\{byte:02x}" for byte in uid.bytes_le)
        else:
            identifier = f"entryUUID={uid}"
        matches.append(f"(&({config['attribute']}={escape_filter_chars(name)})({identifier}))")
    allowed = "(|" + "".join(matches) + ")" if matches else "(!(objectClass=*))"
    return f"(&{config['filter']}{allowed})"
