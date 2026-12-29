# Shared by the playground and the integration driver.
readonly LDAP_TEST_USERS=(alice bob)

readonly LDAP_TEST_OPTIONS=(
    --ldap --ldaps --ldap-type openldap --ldap-host 172.31.42.13
    --ldap-base-dn dc=example,dc=test --ldap-bind-dn uid=reader,dc=example,dc=test
    --ldap-ca-file /test-ldap/ca.pem --ldap-bind-password-file /test-ldap/reader.password
)

configure_test_ldap() {
    log "Connecting Jihwija to the test directory"
    controller jihwija init /opt/jihwija/ansible/inventory.yml --ansible-user ansible "${LDAP_TEST_OPTIONS[@]}"
    controller jihwija ldap check
}

provision_test_users() {
    local user services
    for user in "${LDAP_TEST_USERS[@]}"; do
        log "Provisioning LDAP identity $user through Jihwija"
        services=k3s-namespace
        if [[ "$user" == bob && -n "${1:-}" ]]; then
            services=$1
        fi
        controller jihwija add user "$user" --only "$services" --no-quota \
            --agent-address 172.31.42.10:9001 >/dev/null
        controller python3 -c '
import json, pathlib, sys
name = sys.argv[1]
state = json.loads(pathlib.Path("/opt/jihwija/scripts/state", name + ".json").read_text())
if not state.get("provisioned") or state.get("ldap_identity", {}).get("username") != name:
    raise SystemExit(f"Missing managed LDAP identity for {name}")
' "$user"
    done
}

verify_test_logins() {
    log "Checking LDAP sign-in for Bob and access denial for Alice"
    controller /opt/jihwija/.venv/bin/python -c '
import requests

for user in ("bob", "alice"):
    password = "jihwija-test-" + user
    for service, path, payload, denied in (
        ("harbor", "/api/v2.0/users/current", None, 401),
        ("rancher", "/v3-public/openLdapProviders/openldap?action=login",
         {"username": user, "password": password, "responseType": "json"}, 401),
        ("portainer", "/api/auth", {"Username": user, "Password": password}, 422),
        ("grafana", "/login", {"user": user, "password": password}, 401),
    ):
        url = f"https://{service}.172.31.42.10.sslip.io{path}"
        options = {"verify": "/etc/ssl/certs/ca-certificates.crt", "timeout": 20, "allow_redirects": False}
        if payload is None:
            response = requests.get(url, auth=(user, password), **options)
        else:
            response = requests.post(url, json=payload, **options)
        status = response.status_code
        if (user == "bob" and not 200 <= status < 300) or (user == "alice" and status != denied):
            raise SystemExit(f"Unexpected {service} login status {status} for {user}")
        print(f"{service} {user} HTTP {status}")
'
}
