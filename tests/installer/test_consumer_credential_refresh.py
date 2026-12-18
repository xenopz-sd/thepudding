"""Secret-zero recovery: `refresh-credential` (manifest-apply-entrypoint S16): AT-C03, AT-C04, HT-95 for the new tasks.

The REAL `refresh_identity.yml` and `consumer_credential_refresh` tasks run with `ansible-playbook` against a fake `docker` that
plays OpenBao (policies, token roles, orphan tokens, a refresh token that may only mint a secret_id). The workload guest is
`localhost` with a fake `docker compose`. Offline.
"""
from __future__ import annotations
import difflib
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
import pytest
import yaml
from fake_bao import TOKEN, make_fake_docker
import consumer_apply as ca
import consumer_apply_result as res
import consumer_handoff as ch
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)
import sys  # noqa: E402
REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
IDENTITY = ROLES / "consumer_bootstrap" / "tasks" / "refresh_identity.yml"
REFRESH = ROLES / "consumer_credential_refresh" / "tasks" / "main.yml"
ADMIN_TEMPLATE = ROLES / "openbao_init_unseal" / "templates" / "platform-admin.hcl.j2"
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
ANSIBLE = ansible_bin.path()
PYTHON = Path(sys.executable)
needs_ansible = ansible_bin.needs_ansible


def run(tmp_path, tasks, extra, env):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False,
                                                         "tasks": [{"ansible.builtin.import_role": {"name": "platform_address"}}, *tasks]}]),  # the index first
                                       encoding="utf-8")
    env = {**env, "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_ROLES_PATH": str(ROLES)}
    return subprocess.run([str(ANSIBLE), "-i", "localhost,", str(tmp_path / "play.yml"), "-e", json.dumps(extra)],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def identity_vars(creds: Path) -> dict:
    return {"project_slug": "x", "consumer_bridge_container": "openbao-openbao-1", "consumer_bridge_connection": "local",
            "consumer_openbao_primary_host": "localhost", "consumer_openbao_tls_self_signed": False, "consumer_openbao_admin_token": TOKEN,
            "consumer_refresh_token_file": str(creds / "x-refresh-token"), "consumer_refresh_token_period": 2592000}


def create_identity(tmp_path, fake, creds):
    creds.mkdir(parents=True, exist_ok=True)
    tasks = [{"ansible.builtin.include_tasks": str(IDENTITY)}, {"ansible.builtin.debug": {"msg": "IDENTITY={{ consumer_refresh_identity }}"}}]
    return run(tmp_path, tasks, identity_vars(creds), fake.env)


@needs_ansible
def test_the_refresh_identity_is_narrow_orphan_and_periodic(tmp_path):  # AT-C03
    fake = make_fake_docker(tmp_path)
    creds = tmp_path / "creds"
    proc = create_identity(tmp_path / "a", fake, creds)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "IDENTITY=created" in proc.stdout
    store = fake.store
    policy = store["_policies"]["refresh-x"]
    paths = [line.split('"')[1] for line in policy.splitlines() if line.startswith("path ")]
    assert paths == ["auth/approle/role/x-workload/secret-id"] and 'capabilities = ["update"]' in policy
    role = store["_roles"]["auth/token/roles/refresh-x"]
    assert role["orphan"] == "true" and role["allowed_policies"] == "refresh-x" and role["token_period"] == "2592000"
    token_file = creds / "x-refresh-token"
    assert oct(token_file.stat().st_mode & 0o777) == "0o600"
    value = token_file.read_text().strip()
    assert value in store["_tokens"] and value not in proc.stdout + proc.stderr
    again = create_identity(tmp_path / "b", fake, creds)
    assert "IDENTITY=present" in again.stdout and len(fake.store["_tokens"]) == 1, "a valid token is kept"


@needs_ansible
def test_an_old_admin_policy_makes_the_identity_unavailable_and_apply_goes_on(tmp_path):  # AP OI-4
    fake = make_fake_docker(tmp_path)
    fake.deny("auth/token/roles/")
    proc = create_identity(tmp_path / "a", fake, tmp_path / "creds")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "IDENTITY=refresh_unavailable" in proc.stdout and not (tmp_path / "creds" / "x-refresh-token").exists()


def refresh_vars(tmp_path, creds) -> dict:
    stack = tmp_path / "stack"
    stack.mkdir(parents=True, exist_ok=True)
    guest = tmp_path / "guest" / "x-workload-secret-id"
    guest.parent.mkdir(parents=True, exist_ok=True)
    guest.write_text("OLD\n")
    return {"project_slug": "x", "consumer_manifest": {"secrets": {"secret_id_ttl": 86400, "secret_id_num_uses": 0}},
            "consumer_cr_creds_dir": str(creds), "consumer_cr_refresh_token_file": str(creds / "x-refresh-token"),
            "consumer_cr_secret_id_file": str(creds / "x-workload-secret-id"), "consumer_cr_guest_secret_id": str(guest),
            "consumer_cr_stack_dir": str(stack), "consumer_cr_primary_host": "localhost", "consumer_cr_connection": "local",
            "consumer_cr_guest_connection": "local", "consumer_workload_guest_ip": "localhost", "consumer_workload_enabled": True,
            "consumer_venv_python": str(PYTHON), "consumer_repo_root": str(tmp_path / "repo"),
            "consumer_cr_guest_owner": os.environ.get("USER", "root")}


def run_refresh(tmp_path, fake, creds, extra=None):
    extra = {**refresh_vars(tmp_path, creds), **(extra or {})}
    env = {k: v for k, v in fake.env.items() if k != "OPENBAO_ADMIN_TOKEN"}
    tasks = [{"ansible.builtin.include_role": {"name": "consumer_credential_refresh"}}]
    return run(tmp_path / "run", tasks, extra, env), extra


def compose_shim(fake) -> None:
    """`docker compose ... up` on the fake guest: record it and succeed; every other call goes to the fake OpenBao."""
    real = fake.bin / "docker"
    shim = fake.bin / "docker-bao"
    real.rename(shim)
    real.write_text(f"#!/bin/sh\nif [ \"$1\" = compose ]; then echo \"$@\" >> {fake.root}/compose.log; exit 0; fi\nexec {shim} \"$@\"\n")
    real.chmod(0o755)


@needs_ansible
def test_refresh_uses_only_the_refresh_token(tmp_path):  # AT-C03
    fake = make_fake_docker(tmp_path)
    creds = tmp_path / "creds"
    assert create_identity(tmp_path / "id", fake, creds).returncode == 0
    compose_shim(fake)
    repo = tmp_path / "repo" / "infra" / "projects" / "x"
    repo.mkdir(parents=True)
    handoff = yaml.safe_load((EXAMPLES / "workload-expose.handoff.yml").read_text(encoding="utf-8"))
    ch.write_atomic(repo / "consumer-handoff.yml", handoff)
    before_calls = len(fake.calls)
    proc, extra = run_refresh(tmp_path, fake, creds)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = fake.calls[before_calls:]
    assert calls and all(c["token"] == "refresh-x" for c in calls), "the admin token is never used"
    assert {"write", "renew"} <= {c["argv"][-1] if c["argv"][-1] == "renew" else ("write" if "write" in c["argv"] else "") for c in calls}
    guest = Path(extra["consumer_cr_guest_secret_id"])
    assert guest.read_text().strip().startswith("SENTINEL-secret-id-") and oct(guest.stat().st_mode & 0o777) == "0o600"
    assert "SENTINEL-secret-id-" not in proc.stdout + proc.stderr
    assert "--force-recreate openbao-agent" in (fake.root / "compose.log").read_text()
    after = yaml.safe_load((repo / "consumer-handoff.yml").read_text(encoding="utf-8"))
    assert ch.validate(after) == []
    diff = [line for line in difflib.unified_diff(yaml.safe_dump(handoff).splitlines(), yaml.safe_dump(after).splitlines(), lineterm="", n=0)
            if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))]
    assert {line.split(":")[0].strip("+- ") for line in diff} <= {"generated_at", "issued_at", "expires_at"}
    assert list(fake.store["_tokens"].values())[0].get("renewals") == 1


@needs_ansible
def test_an_absent_or_denied_refresh_token_is_credential_refresh_unavailable(tmp_path):  # AT-C03
    fake = make_fake_docker(tmp_path)
    creds = tmp_path / "creds"
    creds.mkdir()
    proc, _ = run_refresh(tmp_path / "absent", fake, creds)
    assert proc.returncode != 0 and "credential_refresh_unavailable" in proc.stdout + proc.stderr
    (creds / "x-refresh-token").write_text("SENTINEL-revoked-token\n")
    proc, _ = run_refresh(tmp_path / "denied", fake, creds)
    assert proc.returncode != 0 and "credential_refresh_unavailable" in proc.stdout + proc.stderr
    assert "SENTINEL-revoked-token" not in proc.stdout + proc.stderr
    assert all(c["token"] != "admin" for c in fake.calls), "no fallback to the admin token"


def test_admin_policy_gains_exactly_two_grants():  # AT-C04
    text = ADMIN_TEMPLATE.read_text(encoding="utf-8")
    old = subprocess.run(["git", "show", "4c03811:ansible/roles/openbao_init_unseal/templates/platform-admin.hcl.j2"], cwd=REPO,
                         capture_output=True, text=True)
    if old.returncode == 0:
        added = [l for l in difflib.unified_diff(old.stdout.splitlines(), text.splitlines(), lineterm="", n=0)
                 if l.startswith("+") and not l.startswith("+++") and l.startswith("+path ")]
        removed = [l for l in difflib.unified_diff(old.stdout.splitlines(), text.splitlines(), lineterm="", n=0)
                   if l.startswith("-") and not l.startswith("---")]
        assert added == ['+path "auth/token/roles/refresh-*" {', '+path "auth/token/create/refresh-*" {'] and removed == []
    block = text.split('path "auth/token/roles/refresh-*"', 1)[1].split("}", 1)[0]
    assert '["create", "read", "update", "delete"]' in block and "sudo" not in block
    block = text.split('path "auth/token/create/refresh-*"', 1)[1].split("}", 1)[0]
    assert '["update"]' in block and "sudo" not in block


def test_no_token_on_argv_in_the_new_tasks():  # HT-95, AT-SEC03
    for path in (IDENTITY, REFRESH, ROLES / "consumer_credential_refresh" / "tasks" / "prepare.yml"):
        text = path.read_text(encoding="utf-8")
        assert "BAO_TOKEN=" not in text.replace("BAO_ADDR=", ""), path.name
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        assert "OPENBAO_ADMIN_TOKEN" not in code and "consumer_openbao_admin_token" not in code or path == IDENTITY, path.name
        for task in yaml.safe_load(text):
            if "ansible.builtin.command" in task and "BAO_TOKEN" in json.dumps(task.get("environment", {})):
                assert task["no_log"] is True, task["name"]


def test_the_refresh_path_of_the_playbook_skips_preflight():  # AT-C03 (never reads the admin token)
    play = yaml.safe_load((REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml").read_text(encoding="utf-8"))[0]
    phase1 = next(t for t in play["tasks"] if str(t.get("name", "")).startswith("Phase 1"))
    assert "consumer_action != 'refresh-credential'" in phase1["when"]
    refresh = next(t for t in play["tasks"] if str(t.get("name", "")).startswith("Refresh credential"))
    assert [b["ansible.builtin.include_role"]["name"] for b in refresh["block"]] == ["consumer_credential_refresh"] * 2


ENV_TEXT = ("PROXMOX_ENDPOINT=https://192.0.2.1:8006\nPROXMOX_API_TOKEN=SENTINEL-token-ABC123\nPROXMOX_NODE_NAME=node1\n"
            "PROXMOX_LXC_TEMPLATE=local:vztmpl/debian-12.tar.zst\nPLATFORM_DOMAIN=platform.example.test\nPLATFORM_ENVIRONMENT=dev\n"
            "OPENBAO_ADMIN_TOKEN=SENTINEL-admin-in-file\n")


def test_the_launcher_strips_the_admin_token_and_maps_unavailable_to_exit_5(tmp_path, monkeypatch):  # AT-C03
    root = tmp_path / "repo"
    (root / "infra" / "platform-foundation").mkdir(parents=True)
    shutil.copy(REPO / "infra" / "platform-foundation" / "consumer-policy.yaml", root / "infra" / "platform-foundation" / "consumer-policy.yaml")
    (root / "cluster.dev.env").write_text(ENV_TEXT, encoding="utf-8")
    (root / "infra" / "projects" / "example-web").mkdir(parents=True)
    (root / "infra" / "projects" / "example-web" / "consumer-manifest.yml").write_text((EXAMPLES / "workload-expose.yml").read_text(encoding="utf-8"))
    monkeypatch.chdir(root)
    seen = {}

    def runner(argv, env, pass_fds, cwd):
        seen["argv"], seen["env"], seen["fds"] = list(argv), dict(env), list(pass_fds)
        out = Path(next(a.split("=", 1)[1] for a in argv if a.startswith("consumer_facts_out=")))
        out.write_text(json.dumps({"facts_version": 1, "slug": "example-web", "vlan_id": 108, "stopped_at": "bootstrap",
                                   "outcome_hint": "credential_refresh_unavailable", "steps": [], "sections": {}, "mutated": False,
                                   "preflight_errors": {}}))
        return 2

    buffer = io.StringIO()
    code = ca.run_refresh("infra/projects/example-web/consumer-manifest.yml", "cluster.dev.env", "json", 2, out=buffer, runner=runner,
                          state_dir=root / ".apply-state", repo_root=root, environ={"OPENBAO_ADMIN_TOKEN": "SENTINEL-admin-env", "PATH": "/bin"})
    doc = json.loads(buffer.getvalue())
    assert res.validate_result(doc) == []
    assert code == 5 and doc["errors"][0]["code"] == "credential_refresh_unavailable" and doc["errors"][0]["remedy"]["kind"] == "operator"
    assert "OPENBAO_ADMIN_TOKEN" not in seen["env"] and seen["fds"], "the child never gets the admin token; the lock is held"
    assert "consumer_action=refresh-credential" in seen["argv"]
    assert not any("SENTINEL" in a for a in seen["argv"]) and "SENTINEL" not in buffer.getvalue()
