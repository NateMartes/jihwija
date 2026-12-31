#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

docker compose up --detach --build --wait
docker compose exec --no-TTY controller sh -ec '
    for address in 172.31.42.10 172.31.42.11 172.31.42.12; do
        ssh -o BatchMode=yes -o StrictHostKeyChecking=no \
            -o UserKnownHostsFile=/root/.ssh/known_hosts \
            "ansible@$address" true
    done
'
docker compose exec --no-TTY controller env DEBIAN_FRONTEND=noninteractive /workspace/install.sh
docker compose exec --no-TTY controller \
    ansible all --inventory /workspace/tests/test-env/inventory.yml --module-name ping
docker compose exec --no-TTY operator env LDAPTLS_CACERT=/test-ldap/ca.pem \
    ldapwhoami -x -H ldaps://172.31.42.13 -D uid=reader,dc=example,dc=test \
    -y /test-ldap/reader.password

exec docker compose exec --workdir /workspace/tests/test-env controller bash
