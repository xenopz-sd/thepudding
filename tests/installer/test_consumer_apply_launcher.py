"""The consumer apply launcher, result and lock (manifest-apply-entrypoint S13): AT-X01 to X10, E01, E02, IN01, IN03, L01 to L04, SEC01 to SEC03.

The launcher runs in a temporary repository root with a FAKE playbook runner that writes the facts file the real playbook would write.
The real validator and the real handoff builder and writer run. Offline: no Ansible, no cluster.
"""
from __future__ import annotations
import io
import json
import os
import shutil
import threading
import time
from pathlib import Path
import pytest
import yaml
import consumer_apply as ca
import consumer_apply_lock as lock
import consumer_apply_result as res
import consumer_handoff as ch
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
ENV_TEXT = ("PROXMOX_ENDPOINT=https://192.0.2.1:8006\nPROXMOX_API_TOKEN=SENTINEL-token-ABC123\nPROXMOX_NODE_NAME=node1\n"
            "PROXMOX_LXC_TEMPLATE=local:vztmpl/debian-12.tar.zst\nPLATFORM_DOMAIN=platform.example.test\nPLATFORM_ENVIRONMENT=dev\n"
            "REGISTRATION_MODE=gitlab\n")  # the v0.19.0 behaviour these tests assert; local mode: test_local_mode_*.py


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "infra" / "platform-foundation").mkdir(parents=True)
    shutil.copy(REPO / "infra" / "platform-foundation" / "consumer-policy.yaml", root / "infra" / "platform-foundation" / "consumer-policy.yaml")
    (root / "cluster.dev.env").write_text(ENV_TEXT, encoding="utf-8")
    monkeypatch.chdir(root)
    return root


def put_manifest(root: Path, example: str = "database-only", directory: str | None = None) -> str:
    slug = yaml.safe_load((EXAMPLES / f"{example}.yml").read_text(encoding="utf-8"))["slug"]
    target = root / "infra" / "projects" / (directory or slug)
    target.mkdir(parents=True, exist_ok=True)
    (target / "consumer-manifest.yml").write_text((EXAMPLES / f"{example}.yml").read_text(encoding="utf-8"), encoding="utf-8")
    return f"infra/projects/{directory or slug}/consumer-manifest.yml"


def facts_doc(steps=None, stopped="none", hint="succeeded", mutated=False, preflight_errors=None, vlan=102) -> dict:
    return {"facts_version": 1, "slug": "x", "vlan_id": vlan, "stopped_at": stopped, "outcome_hint": hint, "steps": steps or [], "sections": {},
            "mutated": mutated, "preflight_errors": preflight_errors or {}}


class FakeRunner:
    """Stands in for ansible-playbook: records the argv and the inherited lock, and writes the facts file."""

    def __init__(self, rc=0, facts=None, handoff=None, hold=None):
        self.rc, self.facts, self.handoff, self.hold = rc, facts, handoff, hold
        self.calls: list[dict] = []

    def __call__(self, argv, env, pass_fds, cwd):
        self.calls.append({"argv": list(argv), "env": dict(env), "pass_fds": list(pass_fds), "cwd": cwd})
        out = Path(next(a.split("=", 1)[1] for a in argv if a.startswith("consumer_facts_out=")))
        if self.facts is not None:
            out.write_text(json.dumps(self.facts), encoding="utf-8")
        if self.handoff is not None:
            target = cwd / next(a.split("=", 1)[1] for a in argv if a.startswith("consumer_manifest_path=")).replace("consumer-manifest.yml", "consumer-handoff.yml")
            target.write_text(yaml.safe_dump(self.handoff), encoding="utf-8")
        if self.hold:
            self.hold()
        return self.rc


def run(repo, manifest, runner, fmt="json", **kw):
    out = io.StringIO()
    code = ca.run_apply(manifest, "cluster.dev.env", fmt, kw.pop("lock_timeout", 2), out=out, runner=runner, state_dir=repo / ".apply-state",
                        repo_root=repo, probe=lambda *_a, **_k: {"pki": True, "reverse_proxy": True, "dns": True, "observability": True, "mail": True}, **kw)
    return code, out.getvalue()


def result_of(text: str) -> dict:
    doc = json.loads(text)
    assert res.validate_result(doc) == [], res.validate_result(doc)
    return doc


# --- exit 1, 2, 3: nothing runs --------------------------------------------------------------------------------------------------


def test_an_invalid_manifest_exits_1_and_starts_nothing(repo):  # AT-X02
    manifest = put_manifest(repo)
    path = repo / manifest
    path.write_text(path.read_text(encoding="utf-8") + "\nunknown_top_level: 1\n", encoding="utf-8")
    runner = FakeRunner()
    code, text = run(repo, manifest, runner)
    doc = result_of(text)
    assert code == 1 and doc["outcome"] == "invalid_manifest" and runner.calls == []
    assert any(e["code"] == "unknown_key" for e in doc["validation"]["errors"])
    assert not (repo / ".apply-state" / lock.LOCK_NAME).exists(), "validation failures never take the lock"
    assert doc["handoff"] == {"path": None, "written": False} and doc["result"] is None and doc["mutated"] is False


def test_a_policy_denial_exits_3(repo):  # AT-X03
    manifest = put_manifest(repo, "dev-flags")
    (repo / "cluster.dev.env").write_text(ENV_TEXT.replace("PLATFORM_ENVIRONMENT=dev", "PLATFORM_ENVIRONMENT=prod"), encoding="utf-8")
    runner = FakeRunner()
    code, text = run(repo, manifest, runner)
    assert code == 3 and result_of(text)["outcome"] == "policy_denied" and runner.calls == []


def test_cannot_run_cases_exit_2(repo):  # AT-X04, AT-E02
    manifest = put_manifest(repo)
    runner = FakeRunner()
    assert run(repo, "infra/projects/none/consumer-manifest.yml", runner)[0] == 2
    (repo / "cluster.dev.env").write_text(ENV_TEXT.replace("PLATFORM_DOMAIN=platform.example.test\n", ""), encoding="utf-8")
    code, text = run(repo, manifest, runner)
    doc = result_of(text)
    assert code == 2 and doc["errors"][0]["code"] == "platform_domain_missing"
    (repo / "cluster.dev.env").write_text(ENV_TEXT.replace("platform.example.test", "not a domain"), encoding="utf-8")
    assert result_of(run(repo, manifest, runner)[1])["errors"][0]["code"] == "platform_domain_invalid"
    (repo / "cluster.dev.env").unlink()
    assert result_of(run(repo, manifest, runner)[1])["errors"][0]["code"] == "cluster_env_invalid"
    assert runner.calls == []


def test_a_manifest_in_the_wrong_directory_exits_2_with_slug_path_mismatch(repo):  # AT-IN01
    manifest = put_manifest(repo, directory="other-name")
    code, text = run(repo, manifest, FakeRunner())
    assert code == 2 and result_of(text)["errors"][0]["code"] == "slug_path_mismatch"


def test_the_placeholder_domain_is_never_used(repo):  # AT-IN01
    runner = FakeRunner(facts=facts_doc())
    manifest = put_manifest(repo)
    run(repo, manifest, runner)
    assert "platform.example.test" not in " ".join(runner.calls[0]["argv"]), "the domain comes from the file and is not on the argv"


# --- the playbook argv and the lock ---------------------------------------------------------------------------------------------


def test_the_playbook_argv_is_fixed_and_carries_paths_and_names_only(repo):  # AT-IN03, AT-SEC03 (1)
    manifest = put_manifest(repo)
    runner = FakeRunner(facts=facts_doc())
    run(repo, manifest, runner)
    argv = runner.calls[0]["argv"]
    assert argv[1:4] == ["-i", "ansible/inventory/localhost.yml", "ansible/playbooks/project-consumer-bootstrap.yml"]
    values = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
    assert "consumer_action=apply" in values and "clean_slate=false" in values and "consumer_via_launcher=true" in values
    assert f"cluster_env_file=cluster.dev.env" in values and "project_slug=example-db" in values
    assert not any(v.startswith(("openbao_addr", "OPENBAO", "environment", "policy")) for v in values), "no value of the env file, no override"
    joined = " ".join(argv) + json.dumps(runner.calls[0]["env"].get("PLACEHOLDER", ""))
    assert "SENTINEL-token-ABC123" not in joined
    assert runner.calls[0]["cwd"] == repo and runner.calls[0]["pass_fds"], "the lock descriptor is passed to the child"


def test_the_lock_is_held_during_the_run_and_released_after(repo):  # AT-L01
    manifest = put_manifest(repo)
    seen = {}

    def hold():
        seen["holder"] = lock.read_holder(repo / ".apply-state")
        seen["probe"] = lock.probe(repo / ".apply-state")

    code, _ = run(repo, manifest, FakeRunner(facts=facts_doc(), hold=hold))
    assert code == 0 and seen["holder"]["holder_slug"] == "example-db" and seen["holder"]["holder_action"] == "apply"
    assert seen["probe"] is not None, "another process sees the lock as held while the playbook runs"
    assert lock.probe(repo / ".apply-state") is None, "released after the run"


def test_the_same_slug_fails_at_once_with_lock_held(repo):  # AT-L02
    manifest = put_manifest(repo)
    held = lock.ApplyLock(repo / ".apply-state", "example-db", "apply").acquire(1)
    try:
        started = time.monotonic()
        code, text = run(repo, manifest, FakeRunner(), lock_timeout=30)
        assert time.monotonic() - started < 5, "no waiting for the same slug"
    finally:
        held.release()
    doc = result_of(text)
    assert code == 6 and doc["outcome"] == "lock_held" and doc["errors"][0]["code"] == "lock_held"
    assert set(doc["errors"][0]["context"]) == {"holder_slug", "holder_action", "since"}
    assert doc["errors"][0]["remedy"]["kind"] == "retry" and "consumer_apply.py apply" in doc["errors"][0]["remedy"]["command"]


def test_a_different_slug_waits_then_times_out(repo):  # AT-L03
    manifest = put_manifest(repo)
    held = lock.ApplyLock(repo / ".apply-state", "other-project", "apply").acquire(1)
    try:
        code, text = run(repo, manifest, FakeRunner(), lock_timeout=0.3)
    finally:
        held.release()
    assert code == 6 and result_of(text)["errors"][0]["code"] == "lock_timeout"


def test_a_different_slug_proceeds_when_the_lock_frees_in_time(repo):  # AT-L03
    manifest = put_manifest(repo)
    held = lock.ApplyLock(repo / ".apply-state", "other-project", "apply").acquire(1)
    threading.Timer(0.4, held.release).start()
    code, _ = run(repo, manifest, FakeRunner(facts=facts_doc()), lock_timeout=10)
    assert code == 0


def test_a_killed_holder_leaves_no_stale_lock(repo):  # AT-L04
    import subprocess
    import sys

    state = repo / ".apply-state"
    child = subprocess.Popen([sys.executable, "-c", (
        "import sys,time; sys.path.insert(0, %r); import consumer_apply_lock as l; "
        "l.ApplyLock(%r,'crashed','apply').acquire(1); print('held', flush=True); time.sleep(60)") % (str(REPO / "scripts" / "installer"), str(state))],
        stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline().strip() == "held"
    assert lock.probe(state)["holder_slug"] == "crashed"
    child.kill()
    child.wait()
    assert lock.probe(state) is None


def test_the_lock_check_command(repo, capsys):  # AT-L06 (AP-LOCK-08)
    state = str(repo / ".apply-state")
    assert lock.main(["check", "--state-dir", state]) == 0
    with lock.ApplyLock(state, "x", "apply").acquire(1):
        assert lock.main(["check", "--state-dir", state]) == 6
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["code"] == "lock_held"


# --- the playbook outcome ---------------------------------------------------------------------------------------------------------


def test_a_clean_run_exits_0_and_reports_the_handoff(repo):  # AT-X01
    manifest = put_manifest(repo)
    handoff = {"schema_version": 1, "result": {"status": "succeeded", "exit_code": 0, "counts": {"created": 1, "reused": 0, "pending": 0, "failed": 0}, "errors": []}}
    code, text = run(repo, manifest, FakeRunner(facts=facts_doc(mutated=True), handoff=handoff))
    doc = result_of(text)
    assert code == 0 and doc["outcome"] == "succeeded" and doc["mutated"] is True
    assert doc["handoff"] == {"path": "infra/projects/example-db/consumer-handoff.yml", "written": True}
    assert doc["result"] == handoff["result"]


def test_the_exit_code_in_the_file_must_equal_the_process_exit_code(repo):  # AT-X07 (AP-EXIT-03)
    manifest = put_manifest(repo)
    handoff = {"schema_version": 1, "result": {"status": "succeeded", "exit_code": 0, "counts": {"created": 1, "reused": 0, "pending": 0, "failed": 0}, "errors": []}}
    code, text = run(repo, manifest, FakeRunner(rc=2, facts=facts_doc(stopped="bootstrap", hint="run_failed"), handoff=handoff))
    assert code == 9 and result_of(text)["outcome"] == "internal_error"


def test_a_failed_run_exits_5_with_the_retry_command(repo):  # AT-X05
    manifest = put_manifest(repo)
    handoff = {"schema_version": 1, "result": {"status": "partial", "exit_code": 5, "counts": {"created": 1, "reused": 0, "pending": 0, "failed": 1}, "errors": []}}
    code, text = run(repo, manifest, FakeRunner(rc=2, facts=facts_doc(stopped="bootstrap", hint="run_failed", mutated=True), handoff=handoff))
    doc = result_of(text)
    assert code == 5 and doc["outcome"] == "run_failed" and doc["mutated"] is True and doc["handoff"]["written"] is True
    assert doc["errors"][0]["retryable"] is True and "consumer_apply.py apply --manifest infra/projects/example-db/consumer-manifest.yml" in doc["errors"][0]["remedy"]["command"]


def test_no_readable_facts_exits_9(repo):  # AT-X09
    manifest = put_manifest(repo)
    code, text = run(repo, manifest, FakeRunner(rc=2, facts=None))
    assert code == 9 and result_of(text)["outcome"] == "internal_error"
    code, _ = run(repo, manifest, FakeRunner(rc=0, facts=None))
    assert code == 9, "a clean return code without a result is not success"


def test_an_unregistered_slug_exits_7_and_writes_no_file(repo):  # AT-X06
    manifest = put_manifest(repo)
    code, text = run(repo, manifest, FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="slug_not_registered")))
    doc = result_of(text)
    assert code == 7 and doc["errors"][0]["code"] == "slug_not_registered" and doc["handoff"]["written"] is False
    assert not (repo / "infra" / "projects" / "example-db" / "consumer-handoff.yml").exists()


def closure_error(service="SVC-03", block="database"):
    return {"code": "missing_platform_service", "message": "A platform service that the block needs is not installed.", "retryable": False,
            "remedy": {"kind": "install", "command": "~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml ansible/playbooks/svc-03-bootstrap.yml",
                       "description": "Install the service, then run apply again."},
            "context": {"service": service, "required_by": block, "check": "generated inventory is absent"}}


def test_a_missing_platform_service_exits_4_and_the_launcher_writes_the_handoff(repo):  # AT-X06, HO-ERR-06, AP-DEG-03
    manifest = put_manifest(repo)
    facts = facts_doc(stopped="preflight", hint="missing_platform_service", preflight_errors={"database": [closure_error("SVC-03", "database")]})
    code, text = run(repo, manifest, FakeRunner(rc=2, facts=facts))
    doc = result_of(text)
    assert code == 4 and doc["outcome"] == "missing_platform_service" and doc["mutated"] is False
    assert doc["closure"]["missing"][0]["service"] == "SVC-03" and doc["closure"]["missing"][0]["required_by"] == ["database"]
    assert doc["handoff"]["written"] is True and doc["result"]["exit_code"] == 4
    written = yaml.safe_load((repo / "infra" / "projects" / "example-db" / "consumer-handoff.yml").read_text(encoding="utf-8"))
    assert ch.validate(written) == []
    assert written["services"]["database"]["error"]["code"] == "missing_platform_service" and written["result"]["exit_code"] == 4


def test_an_unreachable_platform_service_exits_8(repo):  # AT-X08
    manifest = put_manifest(repo)
    err = {**closure_error("SVC-07", "database"), "code": "platform_service_unreachable", "retryable": True,
           "remedy": {"kind": "operator", "command": None, "description": "Check that the service answers, then run apply again."}}
    code, text = run(repo, manifest, FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="platform_service_unreachable", preflight_errors={"database": [err]})))
    doc = result_of(text)
    assert code == 8 and doc["closure"]["unreachable"][0]["service"] == "SVC-07" and doc["result"]["exit_code"] == 8


def test_an_interrupt_after_preflight_is_exit_5_and_before_it_exit_9():  # AT-X10 (AP-EXIT-04)
    assert res.map_exit(facts=facts_doc(stopped="bootstrap"), ansible_rc=-15, interrupted=True) == 5
    assert res.map_exit(facts=facts_doc(stopped="preflight"), ansible_rc=-15, interrupted=True) == 9
    assert res.map_exit(facts=None, ansible_rc=-15, interrupted=True) == 9


# --- the pure mapping, the schema and the text form --------------------------------------------------------------------------------


@pytest.mark.parametrize("kwargs, expected", [
    (dict(validation_exit=1), 1), (dict(validation_exit=2), 2), (dict(validation_exit=3), 3),
    (dict(lock_error="lock_held"), 6), (dict(validation_exit=1, lock_error="lock_held"), 1),
    (dict(facts=facts_doc(hint="slug_not_registered"), ansible_rc=2), 7), (dict(facts=facts_doc(hint="missing_platform_service"), ansible_rc=2), 4),
    (dict(facts=facts_doc(hint="platform_service_unreachable"), ansible_rc=2), 8), (dict(facts=facts_doc(hint="run_failed"), ansible_rc=2), 5),
    (dict(facts=None, ansible_rc=2), 9), (dict(facts=facts_doc(), ansible_rc=0), 0), (dict(facts=None, ansible_rc=0), 9),
    (dict(facts={"facts_version": 2, "steps": [], "stopped_at": "none"}, ansible_rc=0), 9),
])
def test_map_exit_order(kwargs, expected):  # AT-X07
    assert res.map_exit(**kwargs) == expected


def test_the_exit_code_table_is_the_released_one():  # AT-E01 (the baseline snapshot)
    baseline = json.loads((REPO / "tests" / "fixtures" / "consumer-apply-codes.baseline.json").read_text(encoding="utf-8"))
    assert {int(k): v for k, v in baseline["exit_codes"].items()} == res.EXIT_OUTCOMES
    schema = json.loads(res.SCHEMA_PATH.read_text(encoding="utf-8"))
    assert set(baseline["error_codes"]) <= set(schema["$defs"]["error"]["properties"]["code"]["enum"])
    # every exit code's outcome, plus the extra outcomes that share an exit code (stopped_after_install: exit 0, --stop-after)
    assert set(schema["properties"]["outcome"]["enum"]) == set(res.EXIT_OUTCOMES.values()) | set(res.EXTRA_OUTCOMES)
    assert all(code in res.EXIT_OUTCOMES for code in res.EXTRA_OUTCOMES.values())


def test_a_result_that_fails_its_schema_is_exit_9(repo):  # AT-X09 (AP-RES-03)
    manifest = put_manifest(repo)
    out = io.StringIO()
    bad = res.build_result(slug="x", environment="dev", exit_code=0, validation=None, facts=None, handoff_path=None, handoff_written=False,
                           handoff_result=None, errors=[])
    bad["extra"] = 1
    assert res.validate_result(bad)
    assert ca._finish(bad, "json", out) == 9
    assert json.loads(out.getvalue())["outcome"] == "internal_error"


def test_the_json_output_is_one_document_and_the_text_ends_with_the_outcome_line(repo):  # AT-X01 (AP-RES-01)
    manifest = put_manifest(repo)
    code, text = run(repo, manifest, FakeRunner(facts=facts_doc()), fmt="json")
    assert json.loads(text)["exit_code"] == code and text.count("\n") > 1
    code, text = run(repo, manifest, FakeRunner(facts=facts_doc()), fmt="text")
    assert text.strip().splitlines()[-1] == "OUTCOME: succeeded (exit 0)"


def test_the_result_holds_no_secret_value(repo):  # AT-SEC01, AT-SEC02 (AP-RES-04)
    manifest = put_manifest(repo)
    facts = facts_doc(stopped="preflight", hint="missing_platform_service", preflight_errors={"database": [closure_error()]})
    for fmt in ("json", "text"):
        code, text = run(repo, manifest, FakeRunner(rc=2, facts=facts), fmt=fmt)
        assert "SENTINEL-token-ABC123" not in text and "PROXMOX_API_TOKEN" not in text


def test_the_cli_rejects_unknown_actions_and_missing_arguments(capsys):  # AT-X04
    assert ca.main(["plan", "--manifest", "m", "--cluster-env", "c"]) == 2
    assert ca.main(["apply"]) == 2


def test_no_foreign_build_tool_and_no_shell_in_the_launcher():  # AT-E01 (AP-ENT-03)
    text = (REPO / "scripts" / "installer" / "consumer_apply.py").read_text(encoding="utf-8")
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith(("#", '"""')) and "Never SIGKILL" not in l)
    for forbidden in ("shell=True", "os.system", "signal.SIGKILL", "killpg(proc.pid, 9)", "'make'", "'just'"):
        assert forbidden not in code
    assert not list(REPO.glob("Makefile")) and not (REPO / "justfile").exists()
    assert "state_dir" in text and ".apply-state" in (REPO / ".gitignore").read_text(encoding="utf-8")


def test_the_reference_exit_table_matches_the_code():  # AT-E01
    import re

    text = (REPO / "docs" / "CONSUMER-APPLY-REFERENCE.md").read_text(encoding="utf-8")
    rows = {int(m.group(1)): m.group(2) for m in re.finditer(r"^\| (\d+) \| `([a-z_]+)` \|", text, flags=re.M)}
    assert rows == res.EXIT_OUTCOMES


def test_the_real_runner_keeps_the_playbook_stream_off_stdout(tmp_path, capfd):  # AT-X01 (AP-RES-01), found by the live E2E L1 run
    """The playbook's own output goes to stderr, so stdout carries only the one JSON document. A fake runner cannot show this."""
    child = [os.environ.get("PYTHON", "python3"), "-c", "import sys; print('PLAY [stream]'); print('to-stderr', file=sys.stderr)"]
    assert ca.default_runner(child, dict(os.environ), (), tmp_path) == 0
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "PLAY [stream]" in captured.err and "to-stderr" in captured.err


def test_an_unreachable_host_is_a_retryable_run_failure_not_an_internal_error():  # live E2E run 3: ansible exit 4, no facts
    """A lost SSH connection skips the play's rescue, so no facts file exists. That is a run that did not finish (5, retryable),
    not a launcher defect (9). Exit 8 is not used: it is the preflight finding, before anything changed."""
    assert res.map_exit(facts=None, ansible_rc=4) == 5
    assert res.map_exit(facts=facts_doc(stopped="bootstrap"), ansible_rc=4) == 5
    assert res.map_exit(facts=None, ansible_rc=2) == 9, "any other failure without facts stays an internal error"


def test_the_launcher_reports_host_unreachable_with_a_retry(repo):  # live E2E run 3
    manifest = put_manifest(repo)
    code, text = run(repo, manifest, FakeRunner(rc=4, facts=None))
    doc = json.loads(text)
    assert code == 5 and doc["exit_code"] == 5 and doc["outcome"] == "run_failed"
    err = doc["errors"][0]
    assert err["code"] == "run_failed" and err["retryable"] is True and err["context"]["reason"] == "host_unreachable"
    assert err["remedy"]["kind"] == "retry" and "apply" in err["remedy"]["command"]
    assert res.validate_result(doc) == []


def test_missing_ledger_rows_exit_7_with_the_register_remedy(repo):  # item 3: was a retryable exit 5 `run_failed`
    assert res.map_exit(facts=facts_doc(stopped="preflight", hint="ledger_rows_missing"), ansible_rc=2) == 7
    manifest = put_manifest(repo)
    code, text = run(repo, manifest, FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="ledger_rows_missing")))
    doc = result_of(text)
    err = doc["errors"][0]
    assert code == 7 and doc["exit_code"] == 7 and err["code"] == "ledger_rows_missing" and err["retryable"] is False
    assert err["remedy"]["kind"] == "retry" and "register" in err["remedy"]["command"]
    assert doc["handoff"]["written"] is False and res.validate_result(doc) == []

