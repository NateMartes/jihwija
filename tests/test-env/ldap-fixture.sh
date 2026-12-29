#!/usr/bin/env bash
# Disposable OpenLDAP directory. Reuse the database and CA on container restart
# so previously granted identities retain their entryUUIDs.
set -euo pipefail
umask 077
trust=/trust
work=/tmp/jihwija-ldap
mkdir -p "$work"
cd "$work"
if [[ -f slapd.conf && -f data/data.mdb ]]; then
    exec slapd -f slapd.conf -h ldaps://0.0.0.0:636/ -d 0
fi
mkdir data
openssl req -new -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=Jihwija-test-CA \
    -addext 'basicConstraints=critical,CA:TRUE' -keyout ca.key -out "$trust/ca.pem"
openssl req -new -newkey rsa:2048 -nodes -subj /CN=ldap -keyout server.key -out server.csr
openssl x509 -req -in server.csr -CA "$trust/ca.pem" -CAkey ca.key -CAcreateserial \
    -days 2 -out server.pem -extfile <(printf 'subjectAltName=DNS:ldap,IP:172.31.42.13\n')
printf '%s' 'jihwija-test-reader' >"$trust/reader.password"
printf '%s' 'jihwija-test-clusteroperator' >"$trust/clusteroperator.password"

cat >slapd.conf <<EOF
include /etc/ldap/schema/core.schema
include /etc/ldap/schema/cosine.schema
include /etc/ldap/schema/inetorgperson.schema
modulepath /usr/lib/ldap
moduleload back_mdb
pidfile $work/slapd.pid
TLSCertificateFile $work/server.pem
TLSCertificateKeyFile $work/server.key
TLSCACertificateFile $trust/ca.pem
database mdb
suffix "dc=example,dc=test"
directory $work/data
access to attrs=userPassword by anonymous auth by * none
access to * by dn.exact="uid=reader,dc=example,dc=test" read by * none
EOF
cat >seed.ldif <<EOF
dn: dc=example,dc=test
objectClass: domain
dc: example

dn: uid=reader,dc=example,dc=test
objectClass: account
objectClass: simpleSecurityObject
uid: reader
userPassword: jihwija-test-reader
EOF
for name in alice bob clusteroperator; do
    cat >>seed.ldif <<EOF

dn: uid=$name,dc=example,dc=test
objectClass: inetOrgPerson
uid: $name
cn: $name
sn: $name
mail: $name@example.test
userPassword: jihwija-test-$name
EOF
done
slapadd -f slapd.conf -l seed.ldif
exec slapd -f slapd.conf -h ldaps://0.0.0.0:636/ -d 0
