# CLI migration checklist

This records the command surface before the Click rewrite. Each unchecked
entry is pending. Prefix each invocation with `jihwija`. Brackets indicate
optional arguments. Each migrated command has its own module in `src/jihwija/commands/`.
The remaining handlers live under `scripts/plumbing-scripts/`.

The dispatcher had 21 routes. One route, `ldap`, had four subcommands,
giving 24 command paths including the `set hostname` alias.

| Done | Invocation | Implementation | Behavior |
| --- | --- | --- | --- |
| [x] | `init INVENTORY` | `commands/init.py` | Initialize cluster inventory, settings and optional LDAP access. |
| [x] | `install k3s` | `commands/install.py` | Install or reconcile K3s. |
| [x] | `uninstall k3s` | `commands/uninstall.py` | Confirm and remove K3s from all inventory nodes. |
| [x] | `add node HOSTNAME IP` | `commands/add.py` | Add and provision a worker. |
| [x] | `remove node HOSTNAME` | `commands/remove.py` | Drain and remove a worker. |
| [ ] | `enable quotas PATH` | `enable-quotas.py` | Enable filesystem user quotas. |
| [ ] | `disable quotas PATH` | `disable-quotas.py` | Disable filesystem user quotas. |
| [ ] | `deploy` | `deploy-services.py` | Deploy enabled services, wait for readiness, establish trust and apply configured LDAP access. |
| [ ] | `enable service SERVICE` | `enable-service.py` | Enable the service and deploy it immediately, even if already enabled. |
| [ ] | `disable service SERVICE` | `disable-service.py` | Disable the service, delete its HelmChart and reconcile the remaining services. |
| [ ] | `trust certs` | `trust-k3s-certs.py` | Install and distribute service certificate trust. |
| [ ] | `set variable NAME\|all [VALUE]` | `set-variable.py` | Update service variables, including hostnames and Rancher cluster ID. |
| [ ] | `set hostname NAME\|all [VALUE]` | `set-variable.py` | Legacy alias accepting service names. |
| [ ] | `set secret NAME\|all` | `set-secret.py` | Store protected service secrets. |
| [ ] | `ldap check` | `ldap.py` | Test directory binding and search. |
| [ ] | `ldap status` | `ldap.py` | Inspect authentication modes and confirmed allowlists. |
| [ ] | `ldap apply SERVICE` | `ldap.py` | Activate or reconcile restricted LDAP access for one enabled service. |
| [ ] | `ldap rotate` | `ldap.py` | Rotate the read-only bind password across active services. |
| [ ] | `add user [USERNAME]` | `create-user.py` | Provision a managed user and selected resources. |
| [ ] | `remove user [USERNAME]` | `remove-user.py` | Remove selected resources or the entire managed user. |
| [ ] | `set user quota [USERNAME] [QUOTA]` | `change-user-quota.py` | Update filesystem, K3s and Harbor quotas. |
| [ ] | `set user password [USERNAME]` | `change-user-password.py` | Change managed user passwords. |
| [ ] | `grant user USERNAME PRIVILEGE` | `grant-user-privilege.py` | Grant an allowlisted privilege. |
| [ ] | `revoke user USERNAME PRIVILEGE` | `revoke-user-privilege.py` | Revoke an allowlisted privilege. |

## Arguments and workflow details

- `init` requires an inventory path. It accepts LDAP options, repeatable node
  and DNS settings, per-host overrides and an optional gateway override.
  Each `--desktop-node` adds a host to the desktop nodes marked in the inventory.
- `add node` accepts group, Ansible user, role and network overrides.
  `remove node` supports `--yes`, `--delete-emptydir-data` and
  `--drain-timeout` (default `10m`). `uninstall k3s` also accepts `--yes`.
- `deploy --service SERVICE` was hidden from help. It skips disabled
  services. `enable service` used this path. Preserve `--redeploy`,
  `--timeout` (default `30m`), `--ldap-bind-dn`, `--ldap-bind-password-file`,
  `--rancher-admin` and `--rancher-admin-password-file`.
- `trust certs` accepts repeatable `-n/--namespace` and `--registry-host`,
  plus `--kubectl`, `--ssh-user` and `--skip-node-distribution`. Single-service
  deployment uses local trust and supplies the registry host for Rancher.
- `set variable` and `set hostname` support `--redeploy/--no-redeploy`.
  A supplied value requires a single variable. `set secret` supports
  `--value-file` or `--stdin`.
- `ldap apply` and `ldap rotate` support `--yes` and
  `--rancher-admin-password-file`. Apply also accepts `--rancher-admin`
  for Rancher. Rotation accepts `--ldap-bind-password-file`.
- The four user commands with optional usernames accept `-u/--username`.
  Add and remove support `-o/--only` and `--raw-logs`. Preserve provisioning
  rollback, partial cleanup and the removal choices `--yes` and
  `--purge-data/--no-purge-data`. Password changes accept `--password-file`
  or `--stdin`. Check the original parsers for component-specific options.

## Entry point behavior

- [x] Bare `jihwija`, `-h` and `--help` display root help.
- [x] `-V` and `--version` print `jihwija VERSION`.
- [x] `-d/--debug` and `-v/--verbose` pass logging options to subcommands.
- [ ] The old CLI also accepted `help`, `help COMMAND ...` and
  `GROUP help`. Intermediate groups displayed help when invoked alone.
- [ ] Check nested help, unknown commands and invalid arguments. Unknown
  commands returned exit code 2. Operational failures could return a
  child process exit code.
- [ ] Account for `JIHWIJA_ROOT`, checkout discovery and the
  `/opt/jihwija` fallback when resolving cluster assets. The old dispatcher
  also set up `PATH` and `VIRTUAL_ENV` for its child scripts.

The [container suite](../tests/test-env/test-jihwija-with-containers.sh)
starts with `init` and exercises K3s installation, single-service deployment
and managed user operations. Run it once those paths are available.
