---
title: JIHWIJA-LDAP
section: 7
header: Jihwija Manual
man-name: jihwija-ldap
description: configure read-only LDAP and per-service sign-in
---

# LDAP service access

Jihwija reads directory identities and maintains separate sign-in allowlists for
Harbor, Rancher, Portainer and Grafana. The directory administrator owns accounts,
passwords and groups. Jihwija provisions local Linux users, Docker resources and
Kubernetes access as usual. Argo uses Kubernetes tokens.

## Before enabling LDAP

- Keep a working local administrator for each service and verify emergency access.
  Check the services for existing users, role bindings and external providers.
  Record the current configuration and back up service data before changing modes.
- Harbor 2.15.4 can lock the authentication mode in either direction after users
  are added. Activate it before provisioning users. A locked installation requires
  an administrator-led migration. Jihwija never deletes accounts to unlock it.
- Rancher grants administrator rights to the account used for activation.
  Disabling the provider can delete users, role bindings and tokens. Portainer
  retains its initial emergency administrator. Review existing local access
  before switching Portainer to LDAP.
- The directory must allow searches and expose user entries with
  the login attribute, `entryUUID` on OpenLDAP or `objectGUID` on Active Directory,
  plus the relevant display name and email attributes. Check connectivity from
  the controller and the service pods. The server certificate must cover the
  configured hostname or IP address.
- Install trusted HTTPS certificates for the service APIs. For a private CA,
  use a trusted system bundle or point `REQUESTS_CA_BUNDLE` at a PEM trust bundle
  when running the commands. This is separate from the directory CA.

## Initialize the directory connection

Run `sudo jihwija init ansible/inventory.example.yml` and answer yes to LDAP,
or pass `--ldap` directly. Deployment then activates LDAP for every enabled
service that supports it, including Harbor, Rancher, Portainer and Grafana.
Choose LDAPS, enter the directory details, and provide a PEM CA bundle if needed.
Jihwija tries anonymous search unless you supply a bind DN. If the directory
denies anonymous searches or returns no users, interactive setup prompts for
a read-only bind DN and hides the password. Without a terminal,
Jihwija preserves the saved choice or defaults to off on a fresh installation.

For scripted setup with a read-only bind account, supply the normal inventory
options plus the following flags.

```bash
sudo jihwija init ansible/inventory.example.yml \
  --ldap --ldaps --ldap-type openldap --ldap-host directory.example.org \
  --ldap-base-dn 'ou=people,dc=example,dc=org' \
  --ldap-group-base-dn 'ou=groups,dc=example,dc=org' \
  --ldap-bind-dn 'uid=reader,ou=people,dc=example,dc=org' \
  --ldap-bind-password-file /root/ldap-reader.password \
  --ldap-ca-file /root/directory-ca.pem
```

Jihwija checks search access during initialization. A failed authenticated bind
never falls back to anonymous search. Grafana and Portainer can use anonymous
search. If you initialized with anonymous search, deployment asks for a shared
read-only account when it first activates Harbor or Rancher. This account is
separate from Rancher's directory administrator. For unattended deployment, pass
`--ldap-bind-dn` and `--ldap-bind-password-file` to `deploy` when needed.

LDAPS defaults to port 636. Omit the CA file to use system trust. Plain LDAP
exposes credentials and requires `--no-ldaps --allow-plaintext-ldap` for automation.
Its default port is 389. Override either port with `--ldap-port`.

The default login attribute is `uid` with `(objectClass=inetOrgPerson)` for
OpenLDAP. Use `--ldap-type active-directory` for `sAMAccountName` and
`(objectClass=user)`. Override the attribute and filter with
`--ldap-username-attribute` and `--ldap-filter`. The group base defaults to
the user base. Use exact lowercase usernames compatible with Linux accounts.

Jihwija tests the bind and search before saving the settings. The directory
configuration and CA copy live in `/opt/jihwija/scripts/state/.ldap-config.json`.
The service allowlists live in `.ldap-access.json` in the same root-only
directory. Protect this state across upgrades. Use `--no-ldap` to opt out
before activation. Reinitialization refuses to replace an active directory.

## Activate services

For automatic activation, store the current Harbor administrator password,
Rancher API token and Portainer API key using `jihwija set secret` with
`HARBOR_ADMIN_PASSWORD`, `RANCHER_TOKEN` and `PORTAINER_API_KEY` respectively.
On a fresh installation, set `RANCHER_BOOTSTRAP_PASSWORD` and
`PORTAINER_ADMIN_PASSWORD`. Deployment uses these passwords to create missing
API credentials. For first-time Portainer setup, Jihwija reads the setup token
from the current pod logs. It saves the API credentials in the protected
environment file. Rancher also prompts for
the directory administrator's username and password on first activation.

For unattended deployment, configure the API credentials in advance and run:

```bash
sudo jihwija deploy --rancher-admin clusteroperator \
  --rancher-admin-password-file /root/rancher-activation.password
sudo jihwija ldap status
```

The directory administrator password is used transiently. Subsequent deployments
verify existing settings and preserve confirmed allowlists. To opt an existing
directory into automatic activation, rerun `init` with `--ldap`.

Rancher starts with that administrator on its allowlist. Other services start
with empty LDAP allowlists. Grafana loads its LDAP configuration from a
Kubernetes Secret. Harbor uses the chart's CA bundle mount when a custom CA
is supplied. Service redeployment restores these settings.

## Provision and revoke access

```bash
sudo jihwija add user alice --only harbor,k3s-namespace --no-quota
sudo jihwija grant user alice grafana-viewer
sudo jihwija revoke user alice grafana-viewer
sudo jihwija remove user alice --only harbor --no-purge-data
```

The example gives Alice a private Harbor project and a Kubernetes namespace.
Rancher and Portainer sign-in remain blocked. A separate grant enables Grafana
Viewer. The allowlist ties the username to the directory identifier so a
replacement account cannot inherit access. Removing a selected service revokes
its login before resource cleanup. Final removal also revokes Grafana.
Removal can delete project data. Existing sessions and tokens can remain valid
until expiry. Use the service's administrative controls to terminate them sooner.

## Rotation and recovery

For authenticated searches, after changing the bind credential in the directory, run
`sudo jihwija ldap rotate`. For automation use `--yes --ldap-bind-password-file`
and, when Rancher is active, `--rancher-admin-password-file` for the original
activation administrator. Jihwija verifies the new credential before updating
the services. Run `ldap status` afterward.

If a service is pending, failed or drifted, check its API access, certificate
trust and workload readiness. Correct the cause and rerun `ldap apply SERVICE`.
For interrupted Rancher rotation include `--rancher-admin-password-file`.
For a Harbor mode lock, keep the existing mode and review migration options.
For a failed Grafana rollout, inspect the HelmChart and deployment events,
then reapply Grafana. Avoid printing Secret contents.

If provisioning failed, review the saved user state and run `remove user NAME`
to finish cleanup before retrying. A rejected or changed directory identity
requires a fresh review. Revoke stale grants before provisioning a replacement.
