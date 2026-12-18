"""A clean per-slug reset: every onboarder reverses what it created, and the consumer clean-slate gates on no residue.

Found by the live E2E runs: after a consumer clean-slate the ZITADEL org, secret/proj-<slug>/postgres, the org's OIDC records,
secret/<slug>/db, policy-<slug> and the AppRole were left, so each counted run needed a platform rebuild (e2e-ai-scenario.md
precondition 5). These tests run the real task files with ansible-playbook against the fake `docker ... bao` (fake_bao.py),
which also refuses any token on an argv.
"""
from __future__ import annotations
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from fake_bao import TOKEN, make_fake_docker
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)

REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
ANSIBLE = ansible_bin.path()
needs_ansible = ansible_bin.needs_ansible


def play(tmp_path: Path, tasks: list, extra: dict, env: dict) -> subprocess.CompletedProcess:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False,
                                                         "tasks": [{"ansible.builtin.import_role": {"name": "platform_address"}}, *tasks]}]), encoding="utf-8")  # the index first, as every real play
    env = {**env, "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_ROLES_PATH": str(ROLES)}
    return subprocess.run([str(ANSIBLE), "-i", "localhost,", str(tmp_path / "play.yml"), "-e", json.dumps(extra)],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def include(role: str) -> list:
    return [{"ansible.builtin.include_role": {"name": role, "tasks_from": "teardown"}}]


# --- openbao_project_onboard -------------------------------------------------------------------------------------------------

ONBOARD = {"project_slug": "x", "openbao_admin_token_value": TOKEN, "openbao_onboard_delegate_host": "localhost",
           "openbao_teardown_connection": "local", "openbao_primary_tls_skip_verify": False}


def seed_onboarding(fake):
    fake.seed({"secret/x": {}, "secret/y": {}, "_policies": {"policy-x": "p", "policy-y": "p"},
               "_roles": {"auth/jwt/role/x-ci": {}, "auth/jwt/role/y-ci": {}}})


@needs_ansible
def test_the_project_onboarding_teardown_removes_only_its_slug_and_is_idempotent(tmp_path):
    fake = make_fake_docker(tmp_path)
    seed_onboarding(fake)
    proc = play(tmp_path / "a", include("openbao_project_onboard"), ONBOARD, fake.env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    store = fake.store
    assert "policy-x" not in store["_policies"] and "auth/jwt/role/x-ci" not in store["_roles"] and "secret/x" not in store
    assert "policy-y" in store["_policies"] and "auth/jwt/role/y-ci" in store["_roles"] and "secret/y" in store
    assert play(tmp_path / "b", include("openbao_project_onboard"), ONBOARD, fake.env).returncode == 0, "a second run is a no-op"
    assert all(c["token_in_env"] for c in fake.calls)


@needs_ansible
def test_the_project_onboarding_teardown_fails_closed_on_a_denied_call(tmp_path):
    fake = make_fake_docker(tmp_path)
    seed_onboarding(fake)
    fake.deny("sys/policies/acl/policy-x")
    proc = play(tmp_path, include("openbao_project_onboard"), ONBOARD, fake.env)
    assert proc.returncode != 0 and "policy-x" in fake.store["_policies"]


# --- openbao_workload_approle ------------------------------------------------------------------------------------------------

WORKLOAD = {"project_slug": "x", "openbao_admin_token_value": TOKEN, "openbao_workload_delegate_host": "localhost",
            "openbao_teardown_connection": "local", "openbao_primary_tls_skip_verify": False}


@needs_ansible
def test_the_workload_approle_teardown_removes_only_its_role(tmp_path):
    fake = make_fake_docker(tmp_path)
    fake.seed({"_roles": {"auth/approle/role/x-workload": {}, "auth/approle/role/y-workload": {}}})
    proc = play(tmp_path / "a", include("openbao_workload_approle"), WORKLOAD, fake.env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert list(fake.store["_roles"]) == ["auth/approle/role/y-workload"]
    assert play(tmp_path / "b", include("openbao_workload_approle"), WORKLOAD, fake.env).returncode == 0


# --- zitadel-org-provision ---------------------------------------------------------------------------------------------------

STUB = '''import json, sys, pathlib
state = pathlib.Path(sys.argv[0]).with_suffix(".json")
calls = json.loads(state.read_text()) if state.exists() else []
calls.append(sys.argv[1:])
state.write_text(json.dumps(calls))
org = sys.argv[sys.argv.index("--org") + 1]
print(json.dumps({"org_name": org, "removed": len(calls) == 1, "already_absent": len(calls) > 1}))
'''


@needs_ansible
def test_the_sso_org_teardown_deletes_the_org_and_its_oidc_records(tmp_path):
    fake = make_fake_docker(tmp_path)
    fake.seed({"secret/proj-x/zitadel/oidc/web": {"client_id": "1"}, "secret/proj-y/zitadel/oidc/web": {"client_id": "2"}})
    stub = tmp_path / "remove_org_stub.py"
    stub.write_text(STUB, encoding="utf-8")
    extra = {"zop_project_slug": "x", "zop_provision_token": "instance-token", "zop_bao_token": TOKEN, "zop_openbao_addr": "10.0.20.10",
             "zop_openbao_cli_host": "localhost", "zop_openbao_cli_connection": "local", "zop_openbao_tls_skip_verify": False,
             "zop_venv_python": sys.executable, "zop_teardown_helper": str(stub), "zop_repo_root": str(tmp_path),
             "zop_base_url": "https://auth.platform.example.test", "zop_zitadel_guest_host": ""}
    proc = play(tmp_path / "run", include("zitadel-org-provision"), extra, fake.env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "secret/proj-x/zitadel/oidc/web" not in fake.store and "secret/proj-y/zitadel/oidc/web" in fake.store
    calls = json.loads(stub.with_suffix(".json").read_text())
    assert calls[0][-3:] == ["remove-org", "--org", "proj-x"] and len(calls) == 2, "delete, then verify"
    assert "instance-token" not in json.dumps(calls)


# --- consumer_clean_slate: the DB credential record and the residue gate ------------------------------------------------------

def gate_tasks(first: str = "Clean-Slate | Remove the project DB's credential record (after the DB was destroyed, no_log)") -> list:
    tasks = yaml.safe_load((ROLES / "consumer_clean_slate" / "tasks" / "main.yml").read_text(encoding="utf-8"))
    names = [t.get("name", "") for t in tasks]
    start = names.index(first)
    end = names.index("Clean-Slate | GATE — no OpenBao residue of the slug (a denied read fails closed)")
    return tasks[start:end + 1]


GATE = {"project_slug": "x", "consumer_manifest": {"database": {}}, "openbao_addr": "10.0.20.10", "consumer_openbao_admin_token": TOKEN,
        "consumer_cs_openbao_primary_host": "localhost", "consumer_cs_bridge_connection": "local",
        "consumer_cs_scope": {"openbao": {"action": "run", "reason": "installed"}, "db": {"action": "run", "reason": "the guest exists"}},
        "consumer_cs_bridge_container": "openbao-openbao-1", "consumer_cs_tls_self_signed": False,
        "consumer_cs_project_tree_purge_script": yaml.safe_load(
            (ROLES / "consumer_clean_slate" / "defaults" / "main.yml").read_text(encoding="utf-8"))["consumer_cs_project_tree_purge_script"]}
# The residue gate alone (from its read-back), so a record the KV-tree purge would remove still shows the gate names it.
READ_BACK = "Clean-Slate | Read back what the slug may have left in OpenBao (read-only, no_log)"


@needs_ansible
def test_the_db_credential_record_goes_and_the_gate_passes_on_a_clean_slug(tmp_path):
    fake = make_fake_docker(tmp_path)
    fake.seed({"secret/proj-x/postgres": {"app_password": "p"}, "secret/proj-x/first-user": {"password": "f"},
               "secret/proj-x/zitadel/oidc/web": {"c": 1}, "secret/proj-y/postgres": {"app_password": "q"},
               "secret/proj-x2/postgres": {"app_password": "r"}, "secret/proj-shared-zitadel/zitadel": {"k": 1}})
    proc = play(tmp_path, gate_tasks(), GATE, fake.env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    left = {k for k in fake.store if k.startswith("secret/")}
    assert left == {"secret/proj-y/postgres", "secret/proj-x2/postgres", "secret/proj-shared-zitadel/zitadel"}, left


@needs_ansible
@pytest.mark.parametrize("residue", [{"secret/x/db": {"u": 1}}, {"secret/proj-x/zitadel/oidc/web": {"c": 1}},
                                     {"_policies": {"policy-x": "p"}}, {"_roles": {"auth/approle/role/x-workload": {}}},
                                     {"_roles": {"auth/jwt/role/x-ci": {}}}])
def test_the_gate_names_what_survives(tmp_path, residue):
    fake = make_fake_docker(tmp_path)
    fake.seed(residue)
    proc = play(tmp_path, gate_tasks(READ_BACK), GATE, fake.env)
    assert proc.returncode != 0 and "residue" in proc.stdout


@needs_ansible
def test_the_gate_fails_closed_on_a_denied_read(tmp_path):
    fake = make_fake_docker(tmp_path)
    fake.deny("sys/policies/acl/policy-x")
    proc = play(tmp_path, gate_tasks(), GATE, fake.env)
    assert proc.returncode != 0
