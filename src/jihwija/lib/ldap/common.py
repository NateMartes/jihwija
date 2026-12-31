import fcntl
import json
import os
import re
import ssl
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from jihwija.lib import paths
from jihwija.lib.config import LDAP_SERVICES_READ_ACCOUNT_REQUIRED, validate_hostname
from jihwija.lib.errors import AnonymousSearchUnavailable, LDAPError
from jihwija.lib.io.file import atomic_write
from jihwija.lib.io.logging import logger
from jihwija.lib.io.stdin import prompt, secure_value


def ldap_state_read(name: str) -> dict:
    """Read LDAP state or return an empty mapping when the file is absent."""
    try:
        return json.loads(paths.ldap_state_path(name).read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise LDAPError(f"Cannot read protected LDAP {name} state.") from exc


def ldap_required_config() -> dict:
    """Return the saved LDAP configuration or raise an error if LDAP is disabled."""
    config = ldap_state_read("config")
    if not config:
        raise LDAPError("LDAP is disabled. Use jihwija init INVENTORY --ldap first.")
    return config


def ldap_state_write(name: str, data: dict) -> None:
    """Persist LDAP state as JSON with owner-only permissions."""
    atomic_write(paths.ldap_state_path(name), json.dumps(data, sort_keys=True) + "\n", 0o600)


@contextmanager
def ldap_state_lock() -> Iterator[None]:
    """Hold the LDAP state lock across service changes and related state writes."""
    root = paths.ldap_state_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    lock_path = root / ".ldap.lock"
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.warning(
                "Waiting for another Jihwija operation to release %s. "
                "Check for a running deployment or user operation. Press Ctrl+C to cancel.",
                lock_path,
            )
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
            except KeyboardInterrupt:
                raise SystemExit(130) from None
        yield


def ldap_service_config(service: str, config: dict) -> dict:
    """Select the appropriate directory bind credentials for a service."""
    # Adding a service account must not change anonymous Grafana or Portainer logins.
    if service in LDAP_SERVICES_READ_ACCOUNT_REQUIRED and config.get("service_bind"):
        return {**config, **config["service_bind"]}
    return config


def ldap_password_file(path: Path) -> str:
    """Read a single nonempty LDAP password from a file."""
    try:
        value = path.read_text().rstrip("\r\n")
    except OSError as exc:
        raise LDAPError("Cannot read the LDAP password file.") from exc
    if not value or any(c in value for c in "\r\n\0"):
        raise LDAPError("Expected a single nonempty password.")
    return value


def ldap_bind_account(dn: str | None = None, path: Path | None = None) -> dict[str, str]:
    """Collect and validate a read-only LDAP bind DN and password."""
    if not dn and path:
        raise LDAPError("A password file requires --ldap-bind-dn.")
    if dn is None and sys.stdin.isatty():
        dn = prompt("Read-only LDAP bind DN")
    if not dn or not dn.strip() or any(c in dn for c in "\r\n\0"):
        raise LDAPError("Provide a valid read-only bind DN with --ldap-bind-dn.")
    if path:
        password = ldap_password_file(path)
    elif sys.stdin.isatty():
        password = secure_value("LDAP bind password")
    else:
        raise LDAPError("Provide --ldap-bind-password-file for unattended setup.")
    if not password or any(c in password for c in "\r\n\0"):
        raise LDAPError("Expected a single nonempty password.")
    return {"bind": dn, "password": password}


@contextmanager
def ldap_connection(config: dict) -> Iterator:
    """Bind to the directory with the configured transport and unbind on exit."""
    import ldap3

    tls = None
    if config["tls"]:
        # ldap3 2.9 uses a legacy hostname matcher which ignores IP SANs.
        # Delegate both chain and DNS/IP verification to Python's SSL context.
        class VerifiedTLS(ldap3.Tls):
            def wrap_socket(self, connection, do_handshake=False):
                """Wrap the LDAP socket in TLS and verify the server certificate and hostname."""
                context = ssl.create_default_context(cadata=config["ca"] or None)
                connection.socket = context.wrap_socket(
                    connection.socket, server_hostname=config["host"],
                    do_handshake_on_connect=do_handshake,
                )

        tls = VerifiedTLS(validate=ssl.CERT_REQUIRED)
    server = ldap3.Server(config["host"], port=config["port"], use_ssl=config["tls"],
                         tls=tls, connect_timeout=10, get_info=ldap3.NONE)
    if bool(config["bind"]) != bool(config["password"]):
        raise LDAPError("The bind DN and password must be provided together.")
    client = ldap3.Connection(server, user=config["bind"] or None, password=config["password"] or None,
                              authentication=ldap3.SIMPLE if config["bind"] else ldap3.ANONYMOUS,
                              auto_referrals=False, receive_timeout=15, read_only=True,
                              check_names=False, raise_exceptions=True)
    try:
        if not client.bind():
            raise LDAPError("LDAP bind failed.")
        yield client
    except (ldap3.core.exceptions.LDAPException, OSError, ValueError, TypeError) as exc:
        if not config["bind"] and isinstance(exc, (
            ldap3.core.exceptions.LDAPInsufficientAccessRightsResult,
            ldap3.core.exceptions.LDAPInappropriateAuthenticationResult,
            ldap3.core.exceptions.LDAPNoSuchObjectResult,
            ldap3.core.exceptions.LDAPStrongerAuthRequiredResult,
        )):
            raise AnonymousSearchUnavailable("Anonymous LDAP search was denied or the search base is unavailable.") from exc
        raise LDAPError("LDAP connection failed. Check TLS, bind credentials, search base and filter.") from exc
    finally:
        client.unbind()


def ldap_ping(config: dict) -> None:
    """Verify that the configured directory search returns at least one user."""
    from ldap3.core.exceptions import LDAPSizeLimitExceededResult

    with ldap_connection(config) as client:
        try:
            client.search(config["base"], config["filter"], attributes=["1.1"], size_limit=1)
        except LDAPSizeLimitExceededResult:
            # The server successfully matched more than one directory entry.
            pass
        if not client.entries:
            if not config["bind"]:
                raise AnonymousSearchUnavailable("Anonymous LDAP search returned no users.")
            raise LDAPError("LDAP search returned no users. Check the base, filter and read permissions.")


def ldap_check_initial_search(config: dict) -> dict:
    """Verify directory search access and retry with a bind account when needed."""
    try:
        ldap_ping(config)
    except AnonymousSearchUnavailable as exc:
        if not sys.stdin.isatty():
            raise LDAPError(f"{exc} Provide --ldap-bind-dn and --ldap-bind-password-file.") from exc
        logger.info("%s Try a read-only LDAP account.", exc)
        config = {**config, **ldap_bind_account()}
        ldap_ping(config)
    return config


def ldap_configure(args) -> dict:
    """Resolve LDAP settings from the command options, saved state and interactive prompts."""
    options = any(value is not None for key, value in vars(args).items()
                  if key.startswith("ldap_"))
    existing = ldap_state_read("config")
    if not args.ldap:
        if options or args.ldaps:
            raise LDAPError("Directory options require explicit --ldap.")
        return existing

    logger.warning(
        "Please note that Harbor can lock its authentication mode after users are added, "
        "and disabling Rancher LDAP can remove users, bindings and tokens"
    )
    interactive = sys.stdin.isatty()
    tls = args.ldaps
    if not tls:
        if args.ldap_ca_file:
            raise LDAPError("--ldap-ca-file requires --ldaps.")
        logger.warning("Plain LDAP exposes bind and user credentials on the network.")
    if existing and not options and existing["tls"] == tls:
        return ldap_check_initial_search(dict(existing, auto_apply=True))

    def field(key, label, default=None):
        """Read a directory option or prompt for a valid value when interactive."""
        value = getattr(args, "ldap_" + key)
        if value is None:
            value = prompt(label, default) if interactive else default
        if not value or any(c in str(value) for c in "\r\n\0"):
            raise LDAPError(f"Provide --ldap-{key.replace('_', '-')} with a valid value.")
        return value

    kind = field("type", "Directory type (openldap or active-directory)", "openldap")
    if kind not in {"openldap", "active-directory"}:
        raise LDAPError("Expected openldap or active-directory.")
    ad = kind == "active-directory"
    host = validate_hostname(field("host", "Directory hostname"))
    port = int(field("port", "Directory port", "636" if tls else "389"))
    if not 1 <= port <= 65535:
        raise LDAPError("Invalid LDAP port.")
    base = field("base_dn", "User search base DN")
    group = field("group_base_dn", "Group search base DN", base)
    attribute = field("username_attribute", "Username attribute", "sAMAccountName" if ad else "uid")
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]*", attribute):
        raise LDAPError("Invalid LDAP username attribute.")
    search = field("filter", "LDAP user filter", "(objectClass=user)" if ad else "(objectClass=inetOrgPerson)")
    if not search.startswith("(") or not search.endswith(")") or "%" in search:
        raise LDAPError("Use a parenthesized LDAP filter without format placeholders.")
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
            raise LDAPError("Expected a readable PEM CA certificate bundle.") from exc
    config = dict(kind=kind, host=host, port=port, tls=tls, base=base, group=group,
                  bind="", attribute=attribute, filter=search, ca=ca, password="")
    if args.ldap_bind_dn or args.ldap_bind_password_file:
        config.update(ldap_bind_account(args.ldap_bind_dn, args.ldap_bind_password_file))
    if config == {key: value for key, value in existing.items() if key not in {"auto_apply", "service_bind"}}:
        if "service_bind" in existing:
            config["service_bind"] = existing["service_bind"]
    elif ldap_state_read("access"):
        raise LDAPError("Cannot replace an active directory. Use jihwija ldap status.")
    config["auto_apply"] = True
    return ldap_check_initial_search(config)


def ldap_save_config(config: dict) -> None:
    """Persist changed LDAP settings and log the remaining activation steps."""
    if config:
        if ldap_state_read("config") != config:
            ldap_state_write("config", config)
        if config.get("auto_apply"):
            logger.info("LDAP configured. Deployment will activate LDAP for enabled services.")
        else:
            logger.info("Saved LDAP configuration retained. Run init with --ldap to enable automatic activation.")
        if not config["bind"] and not config.get("service_bind"):
            logger.info("Anonymous search is available. Deployment will request a bind account for Harbor or Rancher.")
        logger.info("For a fresh deployment, set HARBOR_ADMIN_PASSWORD, RANCHER_BOOTSTRAP_PASSWORD "
              "and PORTAINER_ADMIN_PASSWORD for the enabled services.")
        logger.info("Deployment can also use existing RANCHER_TOKEN and PORTAINER_API_KEY credentials.")
        logger.info("Rancher requires a directory administrator login.")
        logger.info("Grafana requires individual grafana-viewer grants.")


def ldap_lookup(config: dict, username: str) -> dict[str, str]:
    """Resolve a username to an exact directory identity and stable identifier."""
    from ldap3.utils.conv import escape_filter_chars

    if username.casefold() in {"admin", "administrator", "root"}:
        raise LDAPError("Reserved administrator name.")
    attribute = config["attribute"]
    ad = config["kind"] == "active-directory"
    identifier = "objectGUID" if ad else "entryUUID"
    query = f"(&{config['filter']}({attribute}={escape_filter_chars(username)}))"
    with ldap_connection(config) as client:
        client.search(config["base"], query, attributes=[attribute, identifier], size_limit=2)
        if len(client.entries) != 1:
            raise LDAPError("Expected exactly one matching LDAP identity.")
        entry = client.entries[0]
        names = entry[attribute].raw_values
        ids = entry[identifier].raw_values
        if names != [username.encode()] or len(ids) != 1:
            raise LDAPError("LDAP username must match exactly and have a unique stable identifier.")
        try:
            uid = UUID(bytes_le=ids[0]) if ad else UUID(ids[0].decode())
        except ValueError as exc:
            raise LDAPError("Invalid directory identifier.") from exc
        return {"username": username, "id": str(uid), "dn": entry.entry_dn}


def ldap_restricted_filter(config: dict, users: dict[str, dict]) -> str:
    """Restrict the directory search to allowlisted usernames and their stable IDs."""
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
