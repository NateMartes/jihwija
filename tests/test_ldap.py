from __future__ import annotations

import argparse
import base64
import json
from concurrent.futures import ThreadPoolExecutor
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from tests.plumbing_harness import PLUMBING

pytest.importorskip("ldap3")
sys.path.insert(0, str(PLUMBING))
from lib import directory, ldap_access, ldap_bootstrap, ldap_charts, ldap_services, user_common, user_privileges
from lib.jihwija_common import JihwijaError

ALICE = {"username": "alice", "id": "00112233-4455-6677-8899-aabbccddeeff",
         "dn": "uid=alice,dc=example,dc=test"}
BOB = {"username": "bob", "id": "11112233-4455-6677-8899-aabbccddeeff",
       "dn": "uid=bob,dc=example,dc=test"}


@pytest.fixture(autouse=True)
def state(monkeypatch, tmp_path):
    monkeypatch.setattr(user_common, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))


@pytest.fixture
def config(tmp_path, monkeypatch):
    password_file = tmp_path / "password"
    password_file.write_text('example-"private"\\secret\n')
    args = options("--ldap", "--ldap-host", "ldap.example.test",
                   "--ldap-base-dn", "dc=example,dc=test", "--ldap-bind-dn", "uid=reader,dc=example,dc=test",
                   "--ldap-bind-password-file", str(password_file))
    monkeypatch.setattr(directory, "check", Mock())
    settings = directory.configure(args)
    directory.save_config(settings)
    return settings


def options(*args):
    parser = argparse.ArgumentParser()
    directory.add_options(parser)
    return parser.parse_args(args)


def test_opt_in_precedes_details(monkeypatch):
    questions = []
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(directory, "prompt_bool", lambda label, default=False: questions.append(label) or False)
    assert not directory.configure(options())
    assert len(questions) == 1 and "all supported services" in questions[0]
    with pytest.raises(JihwijaError, match="explicit --ldap"):
        directory.configure(options("--ldap-host", "example.test"))


def test_automated_init(config, capsys):
    assert config["tls"] and config["port"] == 636
    assert config["auto_apply"]
    assert directory.configure(options()) == config
    assert directory.state_path("config").stat().st_mode & 0o777 == 0o600
    assert config["password"] not in capsys.readouterr().out
    directory.write("access", {"harbor": {"active": True, "users": {}}})
    with pytest.raises(JihwijaError, match="active"):
        directory.configure(options("--no-ldap"))
    with pytest.raises(JihwijaError, match="plaintext"):
        directory.configure(options("--ldap", "--no-ldaps"))


def test_ldap_enables_automatic_activation_without_another_prompt(config, monkeypatch):
    directory.write("access", {"grafana": {"active": True, "users": {}}})
    legacy = dict(config, auto_apply=False)
    directory.write("config", legacy)
    assert directory.configure(options()) == legacy
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    prompt = Mock(return_value=True)
    monkeypatch.setattr(directory, "prompt_bool", prompt)
    assert directory.configure(options("--ldap")) == config
    prompt.assert_not_called()
    assert directory.configure(options()) == config
    prompt.assert_called_once()


def test_deploy_activates_enabled_services_once_and_preserves_grants(config, monkeypatch, tmp_path):
    live = {}
    monkeypatch.setattr(directory, "lookup", lambda settings, name: {"alice": ALICE, "bob": BOB}[name])
    monkeypatch.setattr(ldap_services, "live", lambda service, settings, users:
                        ("ldap" if service in live else "local", live.get(service) == users))
    apply = Mock(side_effect=lambda service, settings, users, **kw: live.update({service: dict(users)}))
    monkeypatch.setattr(ldap_services, "apply", apply)
    for key in ldap_services.API_CREDENTIALS.values():
        monkeypatch.setenv(key, "test-only")
    module = runpy.run_path(str(PLUMBING / "deploy-services.py"))
    deploy = module["deploy"].__wrapped__
    scope = deploy.__globals__
    monkeypatch.setitem(scope, "directory", directory)
    monkeypatch.setitem(scope, "ldap_access", ldap_access)
    monkeypatch.setitem(scope, "ldap_charts", ldap_charts)
    for name in ("command", "prepare_cert_manager", "wait_for_workloads",
                 "wait_for_harbor_database_before_upgrade"):
        monkeypatch.setitem(scope, name, Mock())
    monkeypatch.setitem(scope, "render", lambda service: "")
    scope["command"].return_value.returncode = 0
    monkeypatch.setitem(scope, "configured_values", lambda required: {key: "test.example" for key in required})
    monkeypatch.setitem(scope, "enabled_services", lambda: [*directory.SERVICES, "argo"])
    monkeypatch.setattr(ldap_charts, "restore_secrets", Mock())
    monkeypatch.setattr(scope["subprocess"], "run", Mock())
    password = tmp_path / "rancher-password"
    password.write_text("transient")
    args = SimpleNamespace(service=None, timeout="60s", redeploy=False,
                           rancher_admin="bob", rancher_admin_password_file=password)
    deploy(args)
    assert live == {"harbor": {}, "rancher": {"bob": BOB}, "portainer": {}, "grafana": {}}
    assert "transient" not in directory.state_path("access").read_text()
    ldap_access.grant("harbor", ALICE)
    apply.reset_mock()
    args.rancher_admin = args.rancher_admin_password_file = None
    deploy(args)
    apply.assert_not_called()
    assert live["harbor"] == {"alice": ALICE}


def test_grafana_only_deploy_installs_trust_before_ldap(config, monkeypatch):
    deploy = runpy.run_path(str(PLUMBING / "deploy-services.py"))["deploy"].__wrapped__
    scope = deploy.__globals__
    monkeypatch.setitem(scope, "directory", directory)
    monkeypatch.setitem(scope, "ldap_access", ldap_access)
    monkeypatch.setitem(scope, "enabled_services", lambda: ["grafana"])
    monkeypatch.setitem(scope, "render", lambda service: "")
    monkeypatch.setitem(scope, "configured_values", lambda required: {"GRAFANA_HOSTNAME": "grafana.example.test"})
    for name in ("command", "prepare_cert_manager", "wait_for_workloads"):
        monkeypatch.setitem(scope, name, Mock())
    monkeypatch.setattr(scope["ldap_charts"], "restore_secrets", Mock())
    steps = Mock()
    monkeypatch.setattr(scope["subprocess"], "run", steps.trust)
    monkeypatch.setitem(scope, "wait_for_k3s_api", steps.ready)
    monkeypatch.setattr(ldap_access, "activate_on_deploy", steps.activate)

    deploy(SimpleNamespace(service="grafana", timeout="60s", redeploy=False,
                           rancher_admin=None, rancher_admin_password_file=None))

    assert [call[0] for call in steps.mock_calls] == ["trust", "ready", "activate"]
    assert steps.trust.call_args.args[0] == [str(PLUMBING / "trust-k3s-certs.py"), "--skip-node-distribution"]
    assert steps.activate.call_args.args[0] == ["grafana"]


def test_automatic_activation_requires_credentials_before_any_changes(config, monkeypatch):
    monkeypatch.setenv("HARBOR_ADMIN_PASSWORD", "test-only")
    monkeypatch.delenv("RANCHER_TOKEN", raising=False)
    apply = Mock()
    monkeypatch.setattr(ldap_services, "apply", apply)
    with pytest.raises(JihwijaError, match="RANCHER_TOKEN"):
        ldap_access.activate_on_deploy(["harbor", "rancher"])
    apply.assert_not_called()
    assert not directory.read("access")


def test_no_implicit_plaintext():
    assert directory.configure(options()) == {}
    with pytest.raises(JihwijaError, match="plaintext"):
        directory.configure(options("--ldap", "--no-ldaps"))
    with pytest.raises(JihwijaError, match="--ldap-host"):
        directory.configure(options("--ldap"))


def test_anonymous_search_does_not_require_a_bind_account(monkeypatch, tmp_path):
    monkeypatch.setattr(directory, "check", Mock())
    flags = ["--ldap", "--ldap-host", "ldap.example.test", "--ldap-base-dn", "dc=example,dc=test"]
    config = directory.configure(options(*flags))
    assert config["auto_apply"] and not config["bind"] and not config["password"]
    directory.save_config(config)
    assert directory.configure(options("--ldap")) == config
    assert ldap_services.portainer_settings(config, {})["AnonymousMode"]
    assert 'bind_password = ""' in ldap_charts.grafana_toml(config, {})
    for service in ("harbor", "rancher"):
        with pytest.raises(JihwijaError, match="bind account"):
            ldap_access.activate(service)
    with pytest.raises(JihwijaError, match="requires --ldap-bind-dn"):
        directory.configure(options(*flags, "--ldap-bind-password-file", str(tmp_path / "secret")))
    with pytest.raises(JihwijaError, match="--ldap-bind-password-file"):
        directory.configure(options(*flags, "--ldap-bind-dn", "uid=reader,dc=example,dc=test"))


def test_init_prompts_only_after_anonymous_search_is_denied(monkeypatch):
    from contextlib import nullcontext

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(directory, "prompt", lambda label, default=None:
                        "uid=reader,dc=example,dc=test" if label == "Read-only LDAP bind DN" else default or "")
    password = Mock(return_value="test-password")
    monkeypatch.setattr(directory, "secure_value", password)
    client = Mock(entries=[])
    monkeypatch.setattr(directory, "connection", lambda config:
                        nullcontext(Mock(entries=[ALICE]) if config["bind"] else client))
    args = options("--ldap", "--ldaps", "--ldap-host", "ldap.example.test", "--ldap-base-dn", "dc=example,dc=test")
    assert directory.configure(args)["bind"] == "uid=reader,dc=example,dc=test"
    password.assert_called_once_with("LDAP bind password")
    client.entries = [ALICE]
    assert directory.configure(args)["bind"] == ""
    assert password.call_count == 1


def test_deploy_prompts_once_for_shared_reader_and_preserves_anonymous_services(config, monkeypatch):
    config = dict(config, bind="", password="")
    directory.write("config", config)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    dn = Mock(return_value="uid=reader,dc=example,dc=test")
    password = Mock(return_value="reader-password")
    monkeypatch.setattr(directory, "prompt", dn)
    monkeypatch.setattr(directory, "secure_value", password)
    monkeypatch.setattr(ldap_access, "secure_value", Mock(return_value="admin-password"))
    monkeypatch.setattr(directory, "lookup", lambda settings, name: BOB)
    for key in ldap_services.API_CREDENTIALS.values():
        monkeypatch.setenv(key, "test-only")
    live = {}
    monkeypatch.setattr(ldap_services, "live", lambda service, settings, users:
                        ("ldap" if service in live else "local", service in live))
    monkeypatch.setattr(ldap_services, "apply", lambda service, settings, users, **kw:
                        live.update({service: directory.service_config(service, settings)["bind"]}))
    ldap_access.activate_on_deploy(["grafana", "portainer"])
    dn.assert_not_called()
    ldap_access.activate_on_deploy(["harbor", "rancher"], rancher_admin="bob")
    ldap_access.activate_on_deploy(directory.SERVICES)
    dn.assert_called_once()
    password.assert_called_once()
    assert live == {"grafana": "", "portainer": "", "harbor": dn.return_value, "rancher": dn.return_value}
    assert directory.required_config()["bind"] == ""


def test_filter_pins_identity_and_denies_empty(config):
    assert "(!(objectClass=*))" in directory.restricted_filter(config, {})
    search = directory.restricted_filter(config, {"alice": ALICE})
    assert "(uid=alice)" in search and "(entryUUID=" + ALICE["id"] + ")" in search
    ad = dict(config, kind="active-directory", attribute="sAMAccountName")
    search = directory.restricted_filter(ad, {"a*)(uid=*)": ALICE})
    assert r"objectGUID=\33\22\11\00\55\44\77\66\88\99\aa\bb\cc\dd\ee\ff" in search
    assert r"sAMAccountName=a\2a\29\28uid=\2a\29" in search


def test_directory_lookup_requires_unique_identity(config, monkeypatch):
    import ldap3

    client = ldap3.Connection(ldap3.Server("mock"), client_strategy=ldap3.MOCK_SYNC,
                              check_names=False, read_only=True)
    client.bind()
    for n in (1, 2):
        client.strategy.add_entry(f"cn=alice{n},dc=example,dc=test", {
            "objectClass": ["inetOrgPerson"], "uid": ["alice"], "entryUUID": [ALICE["id"]],
        })
    from contextlib import nullcontext
    monkeypatch.setattr(directory, "connection", lambda config: nullcontext(client))
    with pytest.raises(JihwijaError, match="exactly one"):
        directory.lookup(config, "alice")
    with pytest.raises(JihwijaError, match="exactly one"):
        directory.lookup(config, "missing")
    with pytest.raises(JihwijaError, match="Reserved"):
        directory.lookup(config, "admin")


def test_grafana_chart_keeps_password_in_secret(config):
    config["ca"] = "test-ca"
    users = {"alice": ALICE}
    values = {}
    ldap_charts.configure_values("grafana", values, config, users)
    assert config["password"] not in yaml.safe_dump(values)
    assert values["ldap"]["existingSecret"] == ldap_charts.SECRET
    data = ldap_charts.secret_data("grafana", config, users)
    toml = base64.b64decode(data["ldap-toml"]).decode()
    assert json.dumps(config["password"]) in toml
    assert "org_role = \"Viewer\"" in toml
    assert "(uid=alice)" in toml and "(uid=%s)" in toml
    assert "ssl_skip_verify = false" in toml
    directory.write("access", {"grafana": {"active": True, "users": users}})
    document = {"kind": "HelmChart", "metadata": {"name": "grafana"},
                "spec": {"valuesContent": "replicas: 1"}}
    ldap_charts.overlay([document])
    rendered = yaml.safe_load(document["spec"]["valuesContent"])
    assert rendered["replicas"] == 1
    assert rendered["ldap"]["enabled"]


@pytest.fixture
def services(config, monkeypatch):
    live = {}
    monkeypatch.setattr(directory, "lookup", lambda settings, name: {"alice": ALICE, "bob": BOB}[name])
    monkeypatch.setattr(ldap_services, "live", lambda service, config, users:
                        ("ldap" if service in live else "local", live.get(service) == users))
    monkeypatch.setattr(ldap_services, "apply", lambda service, config, users, **kw:
                        live.update({service: users.copy()}))
    monkeypatch.setattr(ldap_services, "check_collision", Mock())
    for service in directory.SERVICES:
        monkeypatch.setenv(service.upper() + "_HOSTNAME", service + ".example.test")
        ldap_access.activate(service, admin="bob" if service == "rancher" else None)
    return live


def test_selected_services_and_grafana_grant(services, monkeypatch):
    state = ldap_access.preflight("alice", {"harbor", "k3s-namespace"}, {"harbor": "harbor.example.test"})
    assert state["auth_sources"] == {"harbor": "ldap"}
    with ldap_access.provisioning("harbor", state):
        assert services["harbor"] == {"alice": ALICE}
    assert services["portainer"] == {} and services["rancher"] == {"bob": BOB}
    assert services["grafana"] == {}
    user_common.save_state("alice", dict(state, provisioned=True))
    user_privileges.grant_privilege("alice", "grafana-viewer")
    user_privileges.grant_privilege("alice", "grafana-viewer")
    assert services["grafana"] == {"alice": ALICE}
    monkeypatch.setattr(directory, "lookup", Mock(side_effect=JihwijaError("User disappeared")))
    user_privileges.revoke_privilege("alice", "grafana-viewer")
    assert services["grafana"] == {}
    assert services["harbor"] == {"alice": ALICE}


def test_recycled_username_cannot_reuse_grant(services, monkeypatch):
    user_common.save_state("alice", {"ldap_identity": ALICE, "provisioned": True, "auth_sources": {}})
    monkeypatch.setattr(directory, "lookup", lambda config, name: dict(ALICE, id=BOB["id"]))
    with pytest.raises(JihwijaError, match="changed"):
        user_privileges.grant_privilege("alice", "grafana-viewer")
    assert services["grafana"] == {}


def test_failed_provisioning_and_ambiguous_write_roll_back(services, monkeypatch):
    state = {"ldap_identity": ALICE, "auth_sources": {"harbor": "ldap"}}
    with pytest.raises(RuntimeError):
        with ldap_access.provisioning("harbor", state):
            raise RuntimeError("membership failed")
    assert services["harbor"] == {}
    original = ldap_services.apply

    def failed(service, config, users, **kwargs):
        original(service, config, users, **kwargs)
        if users:
            raise JihwijaError("timeout after write")

    monkeypatch.setattr(ldap_services, "apply", failed)
    with pytest.raises(JihwijaError, match="timeout"):
        ldap_access.grant("portainer", ALICE)
    assert services["portainer"] == {}
    assert directory.read("access")["portainer"]["users"] == {}


def test_concurrent_updates_keep_both_identities(services):
    grant = directory.serialized(ldap_access.grant)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(grant, "portainer", identity) for identity in (ALICE, BOB)]
        for job in jobs:
            job.result()
    assert services["portainer"] == {"alice": ALICE, "bob": BOB}


def test_failed_revoke_stays_pending_and_reconcile_finishes_it(services, monkeypatch):
    ldap_access.grant("harbor", ALICE)
    ldap_access.grant("harbor", BOB)
    original = ldap_services.apply
    monkeypatch.setattr(ldap_services, "apply", Mock(side_effect=JihwijaError("unavailable")))
    with pytest.raises(JihwijaError):
        ldap_access.revoke("harbor", "alice")
    entry = directory.read("access")["harbor"]
    assert entry["failed"] and entry["pending"] == {"bob": BOB}
    monkeypatch.setattr(ldap_services, "apply", original)
    ldap_access.activate("harbor")
    assert services["harbor"] == {"bob": BOB}


def test_rotation_validates_before_saving_and_reuses_rancher_admin(config, services, monkeypatch):
    check = Mock(side_effect=JihwijaError("bind rejected"))
    monkeypatch.setattr(directory, "check", check)
    with pytest.raises(JihwijaError):
        ldap_access.rotate(config, "invalid", "transient")
    assert directory.required_config() == config
    check.side_effect = None
    applied = Mock(side_effect=ldap_services.apply)
    monkeypatch.setattr(ldap_services, "apply", applied)
    ldap_access.rotate(config, "new-password", "transient")
    assert directory.required_config()["password"] == "new-password"
    assert "transient" not in directory.state_path("access").read_text()
    rancher = next(call for call in applied.call_args_list if call.args[0] == "rancher")
    assert rancher.kwargs["administrator"] == "bob"
    assert rancher.kwargs["admin_password"] == "transient"


def test_partial_removal_revokes_before_cleanup(services, monkeypatch):
    module = runpy.run_path(str(PLUMBING / "remove-user.py"))
    remove = module["remove_user"]
    state = {"username": "alice", "services": ["harbor", "portainer"], "linux_user_created": False,
             "home": "/nonexistent", "harbor_host": "harbor.example.test",
             "portainer_host": "portainer.example.test", "ldap_identity": ALICE, "provisioned": True,
             "auth_sources": {"harbor": "ldap", "portainer": "ldap"}}
    user_common.save_state("alice", state)
    for service in ("harbor", "portainer"):
        ldap_access.grant(service, ALICE)
    user_privileges.grant_privilege("alice", "grafana-viewer")

    def cleanup(name, args, **kwargs):
        assert name == "uninstall-harbor-account.py"
        assert "--ldap" in args and services["harbor"] == {}
        return SimpleNamespace(returncode=0)

    globals_ = remove.__wrapped__.__globals__
    monkeypatch.setitem(globals_, "ldap_access", ldap_access)
    monkeypatch.setitem(globals_, "load_state", user_common.load_state)
    monkeypatch.setitem(globals_, "save_state", user_common.save_state)
    monkeypatch.setitem(globals_, "run_plumbing", cleanup)
    monkeypatch.setitem(globals_, "user_exists", lambda name: False)
    remove(SimpleNamespace(only={"harbor"}, yes=True, purge_data=False, raw_logs=False), "alice")
    assert user_common.load_state("alice")["services"] == ["portainer"]
    assert services["portainer"] == services["grafana"] == {"alice": ALICE}


def test_harbor_mode_lock_and_preflight(config, monkeypatch):
    api = Mock(return_value={"auth_mode": {"value": "db_auth", "editable": False}})
    monkeypatch.setattr(ldap_services, "api", api)
    with pytest.raises(JihwijaError, match="locked"):
        ldap_services.harbor_apply(config, {}, True)
    assert api.call_count == 1
    api.return_value["auth_mode"]["editable"] = True
    ldap_services.harbor_apply(config, {}, True)
    assert api.call_args_list[-2].args[2] == "/api/v2.0/ldap/ping"
    settings = api.call_args.args[-1]
    assert settings["auth_mode"] == "ldap_auth" and settings["ldap_verify_cert"]
    assert "(!(objectClass=*))" in settings["ldap_filter"]


def test_harbor_retries_probe_without_repeating_configuration_writes(monkeypatch):
    monkeypatch.setenv("HARBOR_HOSTNAME", "harbor.example.test")
    monkeypatch.setenv("HARBOR_ADMIN_PASSWORD", "test-only")
    monkeypatch.setattr(ldap_services.time, "sleep", Mock())
    request = Mock(side_effect=[
        SimpleNamespace(status_code=502), SimpleNamespace(status_code=200, content=b""),
        SimpleNamespace(status_code=502),
    ])
    monkeypatch.setattr(ldap_services.requests, "request", request)
    ldap_services.api("harbor", "POST", "/api/v2.0/ldap/ping", {})
    with pytest.raises(JihwijaError, match="HTTP 502"):
        ldap_services.api("harbor", "PUT", "/api/v2.0/configurations", {})
    assert [call.args[0] for call in request.call_args_list] == ["POST", "POST", "PUT"]


def test_ldap_ingress_waits_for_replacement_endpoints(monkeypatch):
    monkeypatch.setenv("HARBOR_HOSTNAME", "harbor.example.test")
    get = Mock(side_effect=[SimpleNamespace(status_code=504), SimpleNamespace(status_code=200)])
    monkeypatch.setattr(ldap_services.requests, "get", get)
    monkeypatch.setattr(ldap_services.time, "sleep", Mock())
    ldap_services.wait_for_ingress("harbor", "/api/v2.0/ping")
    assert get.call_count == 2
    assert get.call_args.kwargs["verify"]


def test_rancher_bootstrap_retries_login_only(monkeypatch):
    monkeypatch.setenv("RANCHER_HOSTNAME", "rancher.example.test")
    sleep = Mock()
    monkeypatch.setattr(ldap_bootstrap.time, "sleep", sleep)
    request = Mock(side_effect=[
        SimpleNamespace(status_code=500), SimpleNamespace(status_code=503),
        SimpleNamespace(status_code=200, json=lambda: {"token": "session"}),
        SimpleNamespace(status_code=201, json=lambda: {"token": "api-token"}),
    ])
    monkeypatch.setattr(ldap_bootstrap.requests, "request", request)
    assert ldap_bootstrap.rancher_token("password") == "api-token"
    assert [call.args[0] for call in sleep.call_args_list] == [2, 4]
    assert [call.args[1].rsplit("/", 1)[-1] for call in request.call_args_list] == [
        "local?action=login", "local?action=login", "local?action=login", "tokens",
    ]


@pytest.mark.parametrize(("status", "attempts"), [(401, 1), (500, 6)])
def test_rancher_bootstrap_stops_on_denial_or_retry_limit(monkeypatch, status, attempts):
    monkeypatch.setenv("RANCHER_HOSTNAME", "rancher.example.test")
    monkeypatch.setattr(ldap_bootstrap.time, "sleep", Mock())
    request = Mock(return_value=SimpleNamespace(status_code=status))
    monkeypatch.setattr(ldap_bootstrap.requests, "request", request)
    with pytest.raises(JihwijaError, match=f"HTTP {status}"):
        ldap_bootstrap.rancher_token("password")
    assert request.call_count == attempts


def test_portainer_initialization_uses_current_setup_token(monkeypatch, capsys):
    logs = Mock(return_value="setup_token=old\n\x1b[36msetup_token=private-value\x1b[0m\n")
    monkeypatch.setattr(ldap_charts, "kubectl", logs)
    request = Mock(side_effect=[
        SimpleNamespace(status_code=404), Mock(), Mock(json=lambda: {"jwt": "session"}),
        Mock(json=lambda: {"Id": 1}), Mock(json=lambda: {"rawAPIKey": "key"}),
    ])
    monkeypatch.setattr(ldap_bootstrap, "request", request)
    assert ldap_bootstrap.portainer_key("password") == "key"
    assert request.call_args_list[1].kwargs["headers"] == {"X-Setup-Token": "private-value"}
    assert "private-value" not in capsys.readouterr().out
    logs.return_value = "no token"
    with pytest.raises(JihwijaError, match="setup token"):
        ldap_bootstrap.portainer_setup_header()


def test_rancher_admin_and_portainer_settings(config, monkeypatch):
    api = Mock(return_value={"AuthenticationMethod": 1})
    monkeypatch.setattr(ldap_services, "api", api)
    monkeypatch.setattr(ldap_services, "rancher_live", lambda config: {"enabled": False})
    ldap_services.rancher_apply(config, {"alice": ALICE}, True, "transient")
    assert api.call_args.args[2] == "/v3/openLdapConfigs/openldap?action=testAndApply"
    payload = api.call_args.args[-1]
    assert payload["username"] == "alice" and payload["password"] == "transient"
    assert payload["ldapConfig"]["accessMode"] == "restricted"
    assert payload["ldapConfig"]["searchUsingServiceAccount"]
    assert payload["ldapConfig"]["allowedPrincipalIds"] == ["openldap_user://" + ALICE["dn"]]
    ldap_services.portainer_apply(config, {"alice": ALICE}, True)
    settings = api.call_args.args[-1]["LDAPSettings"]
    assert not settings["AutoCreateUsers"] and not settings["TLSConfig"]["TLSSkipVerify"]
    assert "(uid=alice)" in settings["SearchSettings"][0]["Filter"]


def test_api_error_does_not_expose_secrets(config, monkeypatch):
    monkeypatch.setenv("HARBOR_HOSTNAME", "harbor.example.test")
    monkeypatch.setenv("HARBOR_ADMIN_PASSWORD", "admin-password")
    monkeypatch.setattr(ldap_services.requests, "request",
                        Mock(return_value=SimpleNamespace(status_code=400, text=config["password"])))
    with pytest.raises(JihwijaError) as exc:
        ldap_services.api("harbor", "POST", "/api/v2.0/ldap/ping", config)
    assert config["password"] not in str(exc.value)
