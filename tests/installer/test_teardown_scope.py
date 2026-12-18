"""What a project teardown may skip, from the platform's own evidence (AC-12, 2026-12-16: the run-2 teardown stopped on the user-manager
teardown of an `sso` whose ZITADEL and OpenBao were never installed).
A platform service is in one of four states (the markers of fix MR !264, ``service_adopt``):
* ``never``: no start marker, no inventory, no completion marker: never installed, so nothing of the project can be in it: skip (INFO);
* ``partial``: the launcher's start marker without the completion marker: tear down with "not there" tolerated; a guest that does not
  answer at all has nothing of the project either (skip, INFO);
* ``installed``: the completion marker (or ``legacy``: the inventory of an earlier release without markers): tear down; unreachable is a
  failure in strict mode.
A slug that is not in the registry has nothing remote: apply registers it before it creates anything. A project guest whose inventory and
local Terraform state are both absent was never created.
``child_failure`` turns a child playbook's hidden output into a redacted summary: the failed task, its status, the delegated host, the
return code and the error text, with every secret value replaced.
"""
from __future__ import annotations
import json
import socket
import subprocess
import sys
from pathlib import Path
import pytest
import yaml
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "installer"))
import child_failure as cf  # noqa: E402
import teardown_scope as ts  # noqa: E402
INV = {"SVC-07": "svc-07-secrets-manager", "SVC-06": "svc-06-identity-provider", "SVC-03": "svc-03-object-storage",
       "SVC-09": "svc-09-reverse-proxy"}
def _repo(tmp: Path, states: dict[str, str], *, registered=True, host="127.0.0.1") -> Path:
    inv = tmp / "ansible/inventory"
    inv.mkdir(parents=True)
    for node, state in states.items():
        base = inv / INV[node]
        if state in ("installed", "legacy", "partial-inventory"):
            (inv / f"{INV[node]}.generated.yml").write_text(yaml.safe_dump({"all": {"hosts": {f"{node.lower()}-20-01": {"ansible_host": host}}}}))
        if state in ("installed", "partial", "partial-inventory"):
            base.with_name(INV[node] + ".install-started.json").write_text("{}\n")
        if state == "installed":
            base.with_name(INV[node] + ".installed.json").write_text("{}\n")
    (tmp / "infra/platform-foundation").mkdir(parents=True)
    rows = "  - {slug: notes, vlan_id: 100, status: active}\n" if registered else ""
    (tmp / "infra/platform-foundation/projects.yaml").write_text("projects:\n" + (rows or "  []\n" if not rows else rows))
    if not registered:
        (tmp / "infra/platform-foundation/projects.yaml").write_text("projects: []\n")
    return tmp
FULL = {"slug": "notes", "database": {}, "sso": {"app_registrations": [{"name": "w", "app_type": "confidential-web"}]}, "secrets": {},
        "object_storage": {"buckets": ["a"]}, "workload": {"enabled": True}, "expose": {"enabled": True}}
@pytest.fixture
def listener():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    yield sock.getsockname()[1]
    sock.close()
def _closed_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port
@pytest.mark.parametrize("state, expected", [("installed", "installed"), ("legacy", "legacy"), ("partial", "partial"),
                                             ("partial-inventory", "partial"), ("never", "never")])
def test_the_four_states_come_from_the_markers_and_the_inventory(tmp_path, state, expected):
    repo = _repo(tmp_path, {"SVC-07": state} if state != "never" else {})
    assert ts.service_state(ts.load_graph(REPO), repo, "SVC-07") == expected
def test_after_a_run_that_stopped_right_after_platform_foundation_every_remote_step_is_skipped(tmp_path):
    repo = _repo(tmp_path, {}, registered=False)
    scope = ts.scope(REPO, repo, "notes", FULL, ssh_port=_closed_port())
    assert scope["registered"] is False
    assert {k: v["action"] for k, v in scope["steps"].items()} == {
        "usermgr": "skip", "org": "skip", "object_storage": "skip", "openbao": "skip", "route": "skip", "db": "skip", "workload": "skip"}
    assert "not in the registry" in scope["steps"]["openbao"]["reason"]
def test_a_registered_slug_on_a_platform_without_its_services_skips_what_was_never_installed(tmp_path):
    repo = _repo(tmp_path, {"SVC-07": "installed"}, registered=True)
    scope = ts.scope(REPO, repo, "notes", FULL, ssh_port=_closed_port())
    steps = scope["steps"]
    assert steps["openbao"]["action"] == "run"
    assert steps["usermgr"]["action"] == "skip" and "SVC-06 was never installed" in steps["usermgr"]["reason"]
    assert steps["object_storage"]["action"] == "skip" and "SVC-03 was never installed" in steps["object_storage"]["reason"]
    assert steps["db"]["action"] == "skip" and "never created" in steps["db"]["reason"]
    assert steps["workload"]["action"] == "skip"
def test_a_partial_service_whose_guest_answers_is_torn_down_and_one_that_does_not_is_skipped(tmp_path, listener):
    repo = _repo(tmp_path / "a", {"SVC-07": "installed", "SVC-06": "partial-inventory"})
    steps = ts.scope(REPO, repo, "notes", FULL, ssh_port=listener)["steps"]
    assert steps["usermgr"]["action"] == "run" and "partially installed" in steps["usermgr"]["reason"]
    repo = _repo(tmp_path / "b", {"SVC-07": "installed", "SVC-06": "partial-inventory"})
    steps = ts.scope(REPO, repo, "notes", FULL, ssh_port=_closed_port())["steps"]
    assert steps["usermgr"]["action"] == "skip" and "does not answer" in steps["usermgr"]["reason"]
    repo = _repo(tmp_path / "c", {"SVC-07": "installed", "SVC-06": "partial"})  # started, no inventory yet: no guest to answer
    steps = ts.scope(REPO, repo, "notes", FULL, ssh_port=listener)["steps"]
    assert steps["usermgr"]["action"] == "skip"
@pytest.mark.parametrize("state", ["installed", "legacy"])
def test_an_installed_service_is_torn_down_even_when_its_guest_does_not_answer(tmp_path, state):
    """Unreachable is not 'not there' for an installed service: the teardown runs and fails in strict mode."""
    repo = _repo(tmp_path, {"SVC-07": state, "SVC-06": state})
    steps = ts.scope(REPO, repo, "notes", FULL, ssh_port=_closed_port())["steps"]
    assert steps["usermgr"]["action"] == "run" and steps["org"]["action"] == "run"
def test_the_project_guests_are_torn_down_when_their_inventory_or_state_exists_or_a_vmid_is_given(tmp_path):
    repo = _repo(tmp_path, {"SVC-07": "installed"})
    (repo / "infra/projects/notes/db").mkdir(parents=True)
    (repo / "infra/projects/notes/db/notes-db.tfstate").write_text(json.dumps({"resources": [{"type": "x"}]}))
    (repo / "ansible/inventory/notes-workload.generated.yml").write_text("all: {}\n")
    steps = ts.scope(REPO, repo, "notes", FULL, ssh_port=_closed_port())["steps"]
    assert steps["db"]["action"] == "run" and steps["workload"]["action"] == "run"
    empty = _repo(tmp_path / "e", {"SVC-07": "installed"})
    (empty / "infra/projects/notes/db").mkdir(parents=True)
    (empty / "infra/projects/notes/db/notes-db.tfstate").write_text(json.dumps({"resources": []}))
    assert ts.scope(REPO, empty, "notes", FULL, ssh_port=_closed_port())["steps"]["db"]["action"] == "skip"
    assert ts.scope(REPO, empty, "notes", FULL, ssh_port=_closed_port(), db_vmid=100000)["steps"]["db"]["action"] == "run"
def test_a_block_the_manifest_does_not_declare_is_not_a_step(tmp_path):
    repo = _repo(tmp_path, {"SVC-07": "installed"})
    steps = ts.scope(REPO, repo, "notes", {"slug": "notes", "secrets": {}}, ssh_port=_closed_port())["steps"]
    assert steps["usermgr"]["action"] == steps["object_storage"]["action"] == steps["db"]["action"] == "not_declared"
    assert steps["openbao"]["action"] == "run"
def test_the_cli_prints_one_json_document(tmp_path):
    repo = _repo(tmp_path, {}, registered=False)
    (repo / "m.yml").write_text(yaml.safe_dump(FULL))
    out = subprocess.run([sys.executable, str(REPO / "scripts/installer/teardown_scope.py"), "--repo-root", str(repo), "--slug", "notes",
                          "--manifest", str(repo / "m.yml"), "--ssh-port", str(_closed_port())], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout)["steps"]["openbao"]["action"] == "skip"
# --- child_failure: a redacted summary of a hidden child run ------------------------------------------------------------------------
TOKEN = "SENTINEL-admin-token-9f3a"
CHILD_OUT = f"""PLAY [ZITADEL user-manager identity] ****
TASK [ZITADEL-user | Bind the instance provisioning token env override (no_log)] ***
ok: [localhost]
TASK [ZITADEL-user | Read provision_token from OpenBao when the env override is empty (no_log)] ***
fatal: [localhost -> 10.1.20.10]: UNREACHABLE! => {{"changed": false, "msg": "Failed to connect to the host via ssh: ssh: connect to host 10.1.20.10 port 22: No route to host BAO_TOKEN={TOKEN}", "unreachable": true}}
PLAY RECAP *****
localhost : ok=1 changed=0 unreachable=1 failed=0
"""
def test_the_summary_names_task_status_host_rc_and_cause_without_the_token():
    summary = cf.summarise(CHILD_OUT, rc=4, secrets=[TOKEN])
    assert summary["task"] == "ZITADEL-user | Read provision_token from OpenBao when the env override is empty (no_log)"
    assert summary["status"] == "UNREACHABLE" and summary["host"] == "10.1.20.10" and summary["rc"] == 4
    assert "No route to host" in summary["error"] and TOKEN not in json.dumps(summary) and "<redacted>" in summary["error"]
def test_a_censored_failure_says_so_and_still_names_the_task():
    out = ("TASK [Garage | Delete the key (no_log)] ***\nfatal: [localhost]: FAILED! => {\"censored\": \"the output has been hidden due to "
           "the fact that 'no_log: true' was specified for this result\", \"changed\": true}\n")
    summary = cf.summarise(out, rc=2, secrets=[])
    assert summary["task"] == "Garage | Delete the key (no_log)" and summary["status"] == "FAILED" and summary["censored"] is True
    assert "hidden by no_log" in summary["error"]
def test_an_assert_failure_keeps_its_message():
    out = ("TASK [ZITADEL-user | Assert an instance token resolved] ***\nfatal: [localhost]: FAILED! => {\"assertion\": \"x\", \"changed\": "
           "false, \"msg\": \"No ZITADEL instance provisioning token could be resolved. Nothing was removed.\"}\n")
    summary = cf.summarise(out, rc=2, secrets=[])
    assert summary["error"].startswith("No ZITADEL instance provisioning token could be resolved")
def test_secrets_are_redacted_also_in_the_task_name_and_long_texts_are_bounded():
    out = f"TASK [x {TOKEN}] ***\nfatal: [h]: FAILED! => {{\"msg\": \"{'y' * 2000} {TOKEN}\"}}\n"
    summary = cf.summarise(out, rc=2, secrets=[TOKEN, ""])
    assert TOKEN not in json.dumps(summary) and len(summary["error"]) <= 400
def test_the_cli_reads_the_output_on_stdin_and_the_secrets_from_named_environment_variables(tmp_path):
    proc = subprocess.run([sys.executable, str(REPO / "scripts/installer/child_failure.py"), "--rc", "4", "--secret-env", "OPENBAO_ADMIN_TOKEN"],
                          input=CHILD_OUT, capture_output=True, text=True, check=True,
                          env={"OPENBAO_ADMIN_TOKEN": TOKEN, "PATH": "/usr/bin:/bin"})
    assert TOKEN not in proc.stdout and json.loads(proc.stdout)["status"] == "UNREACHABLE"
def test_no_output_at_all_is_still_a_summary():
    assert cf.summarise("", rc=1, secrets=[])["error"] == "the child playbook printed no failed task (exit 1)"
def test_the_cli_takes_the_secrets_on_the_first_stdin_line_never_on_a_command_line():
    proc = subprocess.run([sys.executable, str(REPO / "scripts/installer/child_failure.py"), "--rc", "4", "--secrets-first-line"],
                          input=json.dumps([TOKEN]) + "\n" + CHILD_OUT, capture_output=True, text=True, check=True)
    summary = json.loads(proc.stdout)
    assert TOKEN not in proc.stdout and summary["task"].startswith("ZITADEL-user | Read provision_token") and summary["rc"] == 4
