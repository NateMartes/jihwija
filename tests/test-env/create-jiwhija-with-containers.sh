#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

docker compose up --detach --build --wait
docker compose exec --no-TTY operator ansible all --inventory inventory.yml --module-name ping
docker compose exec --no-TTY operator env LDAPTLS_CACERT=/test-ldap/ca.pem \
    ldapwhoami -x -H ldaps://172.31.42.13 -D uid=reader,dc=example,dc=test \
    -y /test-ldap/reader.password

exec docker compose exec operator bash
