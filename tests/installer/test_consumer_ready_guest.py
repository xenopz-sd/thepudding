"""The ready workload guest (manifest-apply-entrypoint S10): AT-R01 to AT-R05, AT-C01, AT-C02, AT-W01, AT-W02.

Static checks read the task files. Functional checks run the REAL tasks with `ansible-playbook`: the check assembly of
`consumer_ready_guest` against synthetic stat and command results (one passing and one failing fixture per check), and
the mint decision of `consumer_bootstrap` against real files with chosen modification times. Offline.
"""
from __future__ import annotations
import json
import os
import re
import subprocess
import time
from pathlib import Path
import pytest
import yaml
import consumer_secret_refs as refs
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)
REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
READY = ROLES / "consumer_ready_guest" / "tasks" / "main.yml"
READY_DEFAULTS = ROLES / "consumer_ready_guest" / "defaults" / "main.yml"
DECISION = ROLES / "consumer_bootstrap" / "tasks" / "credential_decision.yml"
BOOTSTRAP = ROLES / "consumer_bootstrap" / "tasks" / "main.yml"
PLAYBOOK = REPO / "ansible" / "playbooks" / "consumer-workload-ready.yml"
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
ANSIBLE = ansible_bin.path()
needs_ansible = ansible_bin.needs_ansible


def load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def flat(tasks):
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from flat(task.get(key))


def run_play(tmp_path: Path, tasks: list, extra: dict, env: dict | None = None) -> subprocess.CompletedProcess:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}]), encoding="utf-8")
    env = {**(env or os.environ), "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"}
    return subprocess.run([str(ANSIBLE), "-i", "localhost,", str(tmp_path / "play.yml"), "-e", json.dumps(extra)],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


# --- AT-R01: the platform side names no app -------------------------------------------------------------------------


def test_platform_side_names_no_app():  # AT-R01
    files = [READY, READY_DEFAULTS, PLAYBOOK, ROLES / "consumer_facts" / "tasks" / "main.yml"]
    for path in files:
        code = "\n".join(l for l in path.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
        for forbidden in ("workload_image", "busybox", "hello_workload", "docker_compose_v2", "docker-compose-app", "image:", "ports:"):
            assert forbidden not in code, (path.name, forbidden)
    ready = load(READY)
    include = next(t for t in flat(ready) if (t.get("ansible.builtin.include_role") or {}).get("name") == "openbao-agent")
    assert include["vars"]["openbao_agent_workload_enabled"] is False
    assert "workload_image" not in include["vars"]


# --- AT-R02: one passing and one failing fixture per check ----------------------------------------------------------


def assemble_tasks() -> list:
    tasks = load(READY)
    start = next(i for i, t in enumerate(tasks) if t["name"] == "Ready | Assemble the check results")
    return tasks[start:]


def base_vars() -> dict:
    ok_file = {"exists": True, "isdir": False, "mode": "0600", "size": 36, "pw_name": "root"}
    return {
        "project_slug": "x", "consumer_ready_result_out": "", "consumer_ready_secrets_declared": True,
        "consumer_app_mappings": [{"kv_subpath": "db", "kv_field": "database_url", "env_key": "DATABASE_URL"}],
        "consumer_ready_stack_dir": "/opt/compose/x-openbao-agent",
        "consumer_ready_openbao_health_codes": [200, 429, 472, 473, 501, 503],
        "consumer_ready_runtime": {"rc": 0},
        "consumer_ready_root_stat": {"stat": {"exists": False}},
        "consumer_ready_ca_stat": {"stat": {"exists": True, "mode": "0644"}},
        "consumer_ready_cred_stat": {"results": [{"stat": {"exists": True, "isdir": True, "mode": "0700", "pw_name": "root", "size": 4096}},
                                                  {"stat": dict(ok_file)}, {"stat": dict(ok_file)}]},
        "consumer_ready_openbao": {"status": 200},
        "consumer_ready_sidecar": {"stdout": "healthy\n"},
        "consumer_ready_rendered": {"stat": {"exists": True, "mode": "0600", "size": 120}},
        "consumer_ready_rendered_names": {"rc": 0, "stdout_lines": ["DATABASE_URL="]},
        "ansible_host": "10.0.108.11", "ansible_user": "root", "inventory_hostname": "workload-108-01",
    }


def checks_of(tmp_path, overrides: dict) -> tuple[subprocess.CompletedProcess, list | None, dict | None]:
    out = tmp_path / "result.json"
    extra = {**base_vars(), **overrides, "consumer_ready_result_out": str(out)}
    proc = run_play(tmp_path / "run", assemble_tasks(), extra)
    data = json.loads(out.read_text(encoding="utf-8")) if out.exists() else None
    return proc, (data["ready_checks"] if data else None), data


def ids(checks) -> list[str]:
    return [c["id"] for c in checks]


@needs_ansible
def test_every_check_passes_when_the_guest_is_ready(tmp_path):  # AT-R02
    proc, checks, data = checks_of(tmp_path, {})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert ids(checks) == ["ssh_reachable", "container_runtime", "credential_staged", "openbao_reachable_from_guest", "agent_rendered"]
    assert all(c["passed"] for c in checks) and data["ready"] is True and data["first_failed"] is None
    assert oct((tmp_path / "result.json").stat().st_mode & 0o777) == "0o600"


FAILING = {
    "container_runtime": {"consumer_ready_runtime": {"rc": 1}},
    "credential_staged": {"consumer_ready_cred_stat": {"results": [
        {"stat": {"exists": True, "isdir": True, "mode": "0755", "pw_name": "root", "size": 4096}},
        {"stat": {"exists": True, "mode": "0600", "size": 36}}, {"stat": {"exists": True, "mode": "0600", "size": 36}}]}},
    "openbao_reachable_from_guest": {"consumer_ready_openbao": {"status": -1}},
    "agent_rendered": {"consumer_ready_sidecar": {"stdout": "starting\n"}},
}


@needs_ansible
@pytest.mark.parametrize("check", sorted(FAILING))
def test_a_failed_check_gives_guest_not_ready_with_that_check_first(tmp_path, check):  # AT-R02
    proc, checks, data = checks_of(tmp_path, FAILING[check])
    assert proc.returncode != 0 and "guest_not_ready" in proc.stdout + proc.stderr
    assert data["first_failed"] == check and data["ready"] is False
    assert [c["passed"] for c in checks if c["id"] == check] == [False]
    assert len(checks) == 5, "all results stay in ready_checks"


@needs_ansible
def test_ca_trust_applies_only_when_a_root_is_published(tmp_path):  # AT-R02
    proc, checks, _ = checks_of(tmp_path / "a", {"consumer_ready_root_stat": {"stat": {"exists": True}}})
    assert "ca_trust" in ids(checks) and all(c["passed"] for c in checks)
    proc, checks, data = checks_of(tmp_path / "b", {"consumer_ready_root_stat": {"stat": {"exists": True}},
                                                    "consumer_ready_ca_stat": {"stat": {"exists": True, "mode": "0600"}}})
    assert proc.returncode != 0 and data["first_failed"] == "ca_trust"
    _, checks, _ = checks_of(tmp_path / "c", {})
    assert "ca_trust" not in ids(checks)


@needs_ansible
def test_no_secrets_means_no_credential_or_openbao_or_sidecar_check(tmp_path):  # AT-R02
    proc, checks, _ = checks_of(tmp_path, {"consumer_ready_secrets_declared": False, "consumer_app_mappings": []})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert ids(checks) == ["ssh_reachable", "container_runtime"]


@needs_ansible
def test_no_mappings_means_no_sidecar_check(tmp_path):  # AT-R02
    _, checks, _ = checks_of(tmp_path, {"consumer_app_mappings": []})
    assert "agent_rendered" not in ids(checks) and "credential_staged" in ids(checks)


@needs_ansible
def test_an_unknown_openbao_status_fails_closed(tmp_path):  # AT-R02
    for status in (404, 500, 302):
        proc, checks, data = checks_of(tmp_path / str(status), {"consumer_ready_openbao": {"status": status}})
        assert proc.returncode != 0 and data["first_failed"] == "openbao_reachable_from_guest"
    for status in (200, 429, 472, 473, 501, 503):
        proc, _, _ = checks_of(tmp_path / f"ok{status}", {"consumer_ready_openbao": {"status": status}})
        assert proc.returncode == 0


@needs_ansible
def test_access_comes_from_the_generated_inventory(tmp_path):  # AT-R04
    _, _, data = checks_of(tmp_path, {"ansible_host": "10.0.100.11", "ansible_user": "root"})
    assert data["access"] == {"ssh": {"host": "10.0.100.11", "user": "root"}}
    assert data["stack_dir"] == "/opt/compose/x-openbao-agent"
    inventory = REPO / "ansible" / "inventory" / "dronefleet-workload.generated.yml"
    if inventory.exists():
        host = next(iter(load(inventory)["all"]["children"]["workload"]["hosts"].values()))
        assert host["ansible_user"] == "root" and host["ansible_host"].startswith("10.0.")


def test_the_check_result_holds_ids_and_booleans_only():  # HO-SEC-04
    text = READY.read_text(encoding="utf-8")
    block = text.split("Write the check results", 1)[1].split("Fail with guest_not_ready", 1)[0]
    for forbidden in ("secret_id", "role_id", "content: \"{{ lookup", "slurp", "stdout"):
        assert forbidden not in block.replace("consumer_ready_result_out", "")


# --- AT-R03, AT-R05: order, deploy playbook -------------------------------------------------------------------------


def test_ready_guest_order():  # AT-R03
    names = [str(t.get("name", "")) for t in load(READY)]
    order = ["Stage the credential", "Run the openbao-agent sidecar", "Check container_runtime", "Assemble the check results"]
    positions = [next(i for i, n in enumerate(names) if o in n) for o in order]
    assert positions == sorted(positions)
    play = load(PLAYBOOK)[0]
    assert play["hosts"] == "workload"
    assert [r["role"] for r in play["roles"]] == ["platform_address", "common", "consumer_ready_guest"], (
        "common runs first after the platform index resolver (AP-RDY-03, platform-address-plan R5)")
    steps = [t["vars"]["consumer_step_id"] for t in flat(load(BOOTSTRAP))
             if (t.get("ansible.builtin.include_role") or {}).get("tasks_from") == "step"]
    assert steps.index("oidc_bridge") < steps.index("ready_guest") < steps.index("credential_staging") < steps.index("agent_sidecar") < steps.index("ready_checks")
    child = next(t for t in flat(load(BOOTSTRAP)) if "Make the workload guest ready (child run" in str(t.get("name", "")))
    argv = child["ansible.builtin.command"]["argv"]
    assert "{{ consumer_workload_inventory }}" in argv and "{{ consumer_ready_playbook }}" in argv
    inv = yaml.safe_load((ROLES / "consumer_bootstrap" / "defaults" / "main.yml").read_text(encoding="utf-8"))["consumer_workload_inventory"]
    assert inv.endswith("{{ project_slug }}-workload.generated.yml")


def test_a_guest_not_ready_failure_is_named_in_the_bootstrap():  # AT-R03
    fail = next(t for t in flat(load(BOOTSTRAP)) if "Fail with guest_not_ready" in str(t.get("name", "")))
    assert "guest_not_ready" in fail["ansible.builtin.fail"]["msg"]
    assert "container_runtime" in fail["ansible.builtin.fail"]["msg"], "a `common` failure maps to container_runtime"


def test_the_ready_playbook_is_not_a_bootstrap_playbook():  # AT-E03, AT-W06
    assert PLAYBOOK.name == "consumer-workload-ready.yml" and not PLAYBOOK.name.endswith("-bootstrap.yml")


def test_reference_deployer_only_deploys_the_app():  # AT-R05
    play = load(REPO / "ansible" / "playbooks" / "hello-workload-deploy.yml")[0]
    assert [r["role"] for r in play["roles"]] == ["platform_address", "hello_workload_deploy"]
    names = [str(t.get("name", "")) for t in flat(load(ROLES / "hello_workload_deploy" / "tasks" / "main.yml"))]
    assert not any("Stage the secret_id" in n or "Stage the role_id" in n for n in names)
    assert any("Stand up the reference workload via the existing openbao-agent role" in n for n in names)


# --- AT-C01: staging ------------------------------------------------------------------------------------------------


def test_staging_paths_modes_and_no_log():  # AT-C01
    tasks = list(flat(load(READY)))
    dir_task = next(t for t in tasks if "Ensure the credential directory" in str(t.get("name", "")))
    assert dir_task["ansible.builtin.file"]["mode"] == "0700" and dir_task["ansible.builtin.file"]["owner"] == "root"
    copies = [t for t in tasks if "ansible.builtin.copy" in t and "secret_id" in json.dumps(t["ansible.builtin.copy"]) or
              ("ansible.builtin.copy" in t and "role_id" in json.dumps(t["ansible.builtin.copy"]))]
    assert len(copies) == 2
    for task in copies:
        copy = task["ansible.builtin.copy"]
        assert copy["mode"] == "0600" and copy["owner"] == "root" and copy["group"] == "root"
    secret = next(t for t in copies if "secret_id" in t["ansible.builtin.copy"]["dest"])
    assert secret["no_log"] is True
    defaults = load(READY_DEFAULTS)
    assert defaults["consumer_ready_role_id_dest"].endswith("{{ project_slug }}-workload-role-id")
    assert defaults["consumer_ready_secret_id_dest"].endswith("{{ project_slug }}-workload-secret-id")
    assert defaults["consumer_ready_cred_dir"] == "/etc/openbao-workload/{{ project_slug }}"
    text = READY.read_text(encoding="utf-8")
    assert not re.search(r"secret_id=|BAO_TOKEN|argv:.*secret", text)
    staged_after_approle = [t["vars"]["consumer_step_id"] for t in flat(load(BOOTSTRAP))
                            if (t.get("ansible.builtin.include_role") or {}).get("tasks_from") == "step"]
    assert staged_after_approle.index("workload_approle") < staged_after_approle.index("credential_staging")


# --- AT-C02: mint only when needed ----------------------------------------------------------------------------------


def decision(tmp_path: Path, age_seconds: float | None, ttl: int = 86400, force: bool = False, control_file: bool = True) -> bool:
    creds = tmp_path / "creds"
    creds.mkdir(parents=True, exist_ok=True)
    secret = creds / "x-workload-secret-id"
    if control_file and age_seconds is not None:
        secret.write_text("v", encoding="utf-8")
        past = time.time() - age_seconds
        os.utime(secret, (past, past))
    extra = {"project_slug": "x", "consumer_workload_creds_dir": str(creds), "consumer_manifest": {"secrets": {"secret_id_ttl": ttl}},
             "consumer_workload_enabled": False, "consumer_force_mint": force}
    proc = run_play(tmp_path / "run", [{"ansible.builtin.include_tasks": str(DECISION)},
                                       {"ansible.builtin.debug": {"msg": "MINT={{ consumer_mint_secret_id | bool }}"}}], extra)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return "MINT=True" in proc.stdout


@needs_ansible
def test_mint_only_when_needed(tmp_path):  # AT-C02
    assert decision(tmp_path / "none", None) is True, "no staged file mints"
    assert decision(tmp_path / "old", 60000, ttl=86400) is True, "older than half of the ttl mints"
    assert decision(tmp_path / "fresh", 100, ttl=86400) is False, "a fresh file does not mint"
    assert decision(tmp_path / "edge", 43000, ttl=86400) is False
    assert decision(tmp_path / "force", 100, ttl=86400, force=True) is True, "refresh-credential always mints"
    assert decision(tmp_path / "zero", 10, ttl=0) is False, "an unlimited ttl keeps a staged file"


def test_the_default_of_the_mint_switch_is_todays_behaviour():  # AT-C02 regression
    defaults = load(ROLES / "openbao_workload_approle" / "defaults" / "main.yml")
    assert defaults["openbao_workload_approle_mint_secret_id"] is True
    step3 = next(t for t in flat(load(BOOTSTRAP)) if "STEP 3 — Compose openbao_workload_approle" in str(t.get("name", "")))
    assert "consumer_mint_secret_id | default(true)" in step3["vars"]["openbao_workload_approle_mint_secret_id"]


def test_every_mint_task_of_the_approle_role_honours_the_switch():  # AT-C02
    tasks = load(ROLES / "openbao_workload_approle" / "tasks" / "main.yml")
    for needle in ("Mint a Secret_ID", "Extract the minted Secret_ID", "Assert a non-empty Secret_ID", "Write the Secret_ID file", "PUT the Secret_ID"):
        task = next(t for t in tasks if needle in str(t.get("name", "")))
        assert "openbao_workload_approle_mint_secret_id" in json.dumps(task.get("when")), needle
    for needle in ("Read the Workload_AppRole Role_ID", "Write the Role_ID file"):
        task = next(t for t in tasks if needle in str(t.get("name", "")))
        assert "mint_secret_id" not in json.dumps(task.get("when")), "the role_id is not a secret and is always written"


# --- AT-W01, AT-W02: wiring ------------------------------------------------------------------------------------------


def test_new_files_are_inside_the_wiring_guard_scope():  # AT-W01
    playbooks = sorted((REPO / "ansible" / "playbooks").glob("*.yml"))
    assert PLAYBOOK in playbooks and len(playbooks) >= 25
    roles = sorted(p.parent.parent.name for p in (REPO / "ansible" / "roles").glob("*/tasks/main.yml"))
    assert {"consumer_ready_guest", "consumer_facts"} <= set(roles) and len(roles) >= 30


def test_new_delegate_targets_are_connectable():  # AT-W02
    for path in (READY, DECISION):
        for task in flat(load(path)):
            target = task.get("delegate_to")
            if target is None or target == "localhost":
                continue
            assert task["vars"]["ansible_connection"] and task["vars"]["ansible_user"] == "root", task["name"]


# --- the secret references and mappings -----------------------------------------------------------------------------


def effective_of(name: str) -> dict:
    import consumer_manifest as cm

    result = cm.validate_text((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"), platform_domain="platform.example.test")
    assert result.valid, [f.to_dict() for f in result.errors]
    return result.effective


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("*.handoff.yml")), ids=lambda p: p.name)
def test_app_secret_refs_equal_the_example_handoff(path):  # HO-SCR-04
    """The refs are the union of every app-readable reference of every section of the example handoff."""
    handoff = load(path)
    union = []
    for section in handoff["services"].values():
        union += [r for r in section.get("secret_refs", []) if r.get("app_readable")]
    key = lambda r: (r["path"], r["field"], r["env"])  # noqa: E731
    got = refs.app_secret_refs(effective_of(path.name[: -len(".handoff.yml")]), handoff["slug"])
    assert sorted(map(key, got)) == sorted(map(key, union))
    declared = (handoff["services"].get("secrets") or {}).get("app_secret_refs")
    if declared is not None:
        assert [key(r) for r in got] == [key(r) for r in declared]


def test_mappings_use_the_subpath_and_field_names_only():
    got = refs.agent_mappings(refs.app_secret_refs(effective_of("full-acmefleet"), "dronefleet"))
    assert got == [{"kv_subpath": "db", "kv_field": "database_url", "env_key": "DATABASE_URL"},
                   {"kv_subpath": "s3", "kv_field": "access_key_id", "env_key": "AWS_ACCESS_KEY_ID"},
                   {"kv_subpath": "s3", "kv_field": "secret_access_key", "env_key": "AWS_SECRET_ACCESS_KEY"}]


def test_a_confidential_web_application_gets_an_oidc_reference():
    effective = {"sso": {"app_registrations": [{"name": "web", "app_type": "confidential-web"}, {"name": "spa", "app_type": "public-spa"}]}}
    one = refs.app_secret_refs(effective, "x")
    assert [(r["path"], r["field"], r["env"]) for r in one] == [("secret/data/x/oidc/web", "client_secret", "OIDC_CLIENT_SECRET")]
    effective["sso"]["app_registrations"].append({"name": "admin-web", "app_type": "confidential-web"})
    two = refs.app_secret_refs(effective, "x")
    assert [r["env"] for r in two] == ["OIDC_CLIENT_SECRET_ADMIN_WEB", "OIDC_CLIENT_SECRET_WEB"]


def test_the_refs_cli_reads_stdin_and_prints_names_only(monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"database": {"engine": "postgres"}})))
    assert refs.main(["mappings", "--slug", "x", "--stdin"]) == 0
    assert json.loads(capsys.readouterr().out) == [{"kv_subpath": "db", "kv_field": "database_url", "env_key": "DATABASE_URL"}]
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert refs.main(["refs", "--slug", "x", "--stdin"]) == 2


@needs_ansible
def test_agent_rendered_fails_when_a_mapped_variable_is_missing(tmp_path):  # AT-R02, live E2E L1 finding
    """A non-empty file is not enough: on a live guest it held one of four mapped variables and the check passed."""
    two = [{"kv_subpath": "db", "kv_field": "database_url", "env_key": "DATABASE_URL"},
           {"kv_subpath": "s3", "kv_field": "access_key_id", "env_key": "AWS_ACCESS_KEY_ID"}]
    proc, checks, data = checks_of(tmp_path / "missing", {"consumer_app_mappings": two,
                                                          "consumer_ready_rendered_names": {"rc": 0, "stdout_lines": ["DATABASE_URL="]}})
    assert proc.returncode != 0 and data["first_failed"] == "agent_rendered"
    proc, checks, data = checks_of(tmp_path / "all", {"consumer_app_mappings": two, "consumer_ready_rendered_names":
                                                      {"rc": 0, "stdout_lines": ["DATABASE_URL=", "AWS_ACCESS_KEY_ID="]}})
    assert proc.returncode == 0 and data["ready"] is True
