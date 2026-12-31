#!/usr/bin/env python3
import argparse
from jihwija.lib.errors import JihwijaError
from jihwija.lib.ldap.common import ldap_state_lock

from lib.platform_common import require_root
from lib.user_privileges import PRIVILEGES, revoke_privilege


def main():
    parser = argparse.ArgumentParser(
        description="Revoke an allowlisted elevated privilege from a managed user."
    )
    parser.add_argument("username", metavar="USERNAME")
    parser.add_argument(
        "privilege",
        choices=sorted(PRIVILEGES),
        metavar="PRIVILEGE",
        help="Supported: " + ", ".join(sorted(PRIVILEGES)),
    )
    args = parser.parse_args()

    require_root()
    revoke(args)


@ldap_state_lock()
def revoke(args):
    definition = revoke_privilege(args.username, args.privilege)

    print(f"Revoked {definition.token} from {args.username}.")
    if args.privilege == "grafana-viewer":
        print("New Grafana LDAP sign-ins are blocked. Existing sessions can last until expiry.")
    else:
        print("Shared roles and the user's normal read-only access were preserved.")


if __name__ == "__main__":
    try:
        main()
    except JihwijaError as exc:
        raise SystemExit(f"ERROR: {exc}") from exc
