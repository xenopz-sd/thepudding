"""Playbook and bootstrap wiring of the apply path (manifest-apply-entrypoint S9).

AT-F01, AT-F04, AT-W04, AT-W05, AT-W06, AT-I02 and the step recorder coverage. Static checks read the task
files; the functional checks RUN the real `bridge.yml` and the real facts tasks with `ansible-playbook`
against a fake `docker` (no network, no OpenBao). Offline.
"""
from __future__ import annotations
import json
import os
import re
import subprocess
from pathlib import Path
import pytest
import yaml
from fake_bao import TOKEN, make_fake_docker
import consumer_apply_resources as car
import secret_stdin  # noqa: E402  token-not-on-argv: the secret-on-stdin prefix
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)
import sys  # noqa: E402
REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
PLAYBOOK = REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml"
BOOTSTRAP = ROLES / "consumer_bootstrap" / "tasks" / "main.yml"
BRIDGE = ROLES / "consumer_bootstrap" / "tasks" / "bridge.yml"
PROVISION = ROLES / "consumer_provision" / "tasks" / "main.yml"
FACTS_ROLE = ROLES / "consumer_facts"
ANSIBLE = ansible_bin.path()
PYTHON = Path(sys.executable)
needs_ansible = ansible_bin.needs_ansible


def load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def walk_tasks(tasks):
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from walk_tasks(task.get(key))


# --- Static wiring ---------------------------------------------------------------------------------


def test_no_rollback_and_any_errors_fatal():  # AT-F01
    play = load(PLAYBOOK)[0]
    assert play["any_errors_fatal"] is True
    text = PLAYBOOK.read_text(encoding="utf-8")
    for word in ("rollback", "state: absent", "clean_slate: true"):
        assert word not in text.replace("clean_slate: false", "").split("tasks:", 1)[1] or word == "clean_slate: true"
    for task in walk_tasks(play["tasks"]):
        for rescue in task.get("rescue", []):
            assert "ansible.builtin.file" not in rescue, "a rescue must not undo earlier steps"


def test_playbook_contract():  # AT-W05
    play = load(PLAYBOOK)[0]
    assert play["vars"]["consumer_action"] == "apply"
    assert play["vars"]["consumer_facts_out"] == ""
    phases = [t for t in play["tasks"] if str(t.get("name", "")).startswith("Phase ")]
    assert [t["name"][:7] for t in phases] == ["Phase 1", "Phase 2", "Phase 3", "Phase 4"]
    for phase, key in zip(phases, ("preflight", "provision", "bootstrap", "handoff")):
        rescue = phase["rescue"]
        assert rescue[0]["ansible.builtin.include_role"]["name"] == "consumer_facts"
        assert rescue[0]["vars"]["consumer_facts_failed_phase"] == key
        assert "ansible.builtin.fail" in rescue[-1], "the existing fail stays last"
    final = play["tasks"][-1]
    assert final["ansible.builtin.include_role"]["name"] == "consumer_facts"
    assert "consumer_failed_phase" not in json.dumps(final)


def test_the_playbook_refuses_an_unsupported_action():  # AP-ENT-03
    play = load(PLAYBOOK)[0]
    asserts = [t for t in play["tasks"] if "ansible.builtin.assert" in t]
    assert any("consumer_action in ['apply', 'plan', 'status', 'refresh-credential']" in json.dumps(t) for t in asserts)


def test_failure_messages_are_visible_and_secrets_stay_hidden():  # AT-F04
    """A task that carries a secret keeps no_log. Every phase rescue flushes the facts before it fails."""
    for path in (BRIDGE, FACTS_ROLE / "tasks" / "main.yml", FACTS_ROLE / "tasks" / "step.yml"):
        for task in walk_tasks(load(path)):
            module = next((k for k in task if k.startswith("ansible.builtin.")), "")
            text = json.dumps(task)
            if module == "ansible.builtin.command" and ("BAO_TOKEN" in text or "stdin" in text):
                assert task.get("no_log") is True, task["name"]
    play = load(PLAYBOOK)[0]
    for phase in (t for t in play["tasks"] if str(t.get("name", "")).startswith("Phase ")):
        names = [list(r)[0] if "name" not in r else r["name"] for r in phase["rescue"]]
        assert names[0].startswith("Facts | Flush"), names


def test_the_facts_flush_never_fails_the_play():  # AP-PART-04
    tasks = load(FACTS_ROLE / "tasks" / "main.yml")
    write = next(t for t in tasks if t["name"] == "Facts | Write the facts file")
    assert write["failed_when"] is False
    assert "no_log" not in write, "the flush carries no secret, so its failure text stays visible"


def test_bridge_paths_match_the_secret_path_shape_rule():  # AT-W04 (B-8)
    """No variable of the bridge ends in `_secret_path`: the runtime-wiring guard reserves that shape."""
    for path in (BRIDGE, BOOTSTRAP, ROLES / "consumer_bootstrap" / "defaults" / "main.yml", ROLES / "consumer_clean_slate" / "defaults" / "main.yml"):
        names = set(re.findall(r"\b([a-z0-9_]+_secret_path)\b", path.read_text(encoding="utf-8")))
        new = {n for n in names if "bridge" in n or n.startswith("consumer_cs_")}
        assert new == set(), (path.name, new)
    code = "\n".join(l for l in BRIDGE.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
    assert "secret/proj-" not in code and "_secret_path" not in code, "records come from the caller"


def test_no_token_value_on_any_bridge_argv():  # HT-95
    text = BRIDGE.read_text(encoding="utf-8")
    assert "'BAO_TOKEN='" not in text and "BAO_TOKEN=" not in re.sub(r"BAO_ADDR=[^']*", "", text).replace("BAO_TOKEN: ", "")
    for task in walk_tasks(load(BRIDGE)):
        if "ansible.builtin.command" in task:
            # The token reaches `docker exec` by name, its value on stdin; never in `environment:` (token-not-on-argv).
            assert secret_stdin.stdin_value(task, "BAO_TOKEN") == "{{ consumer_openbao_admin_token }}"
            assert "environment" not in task
            assert task["no_log"] is True


def test_every_implemented_step_is_recorded_exactly_once():
    catalogue = car.load_catalogue()
    recorded: list[str] = []
    for path in (PROVISION, BOOTSTRAP, ROLES / "consumer_handoff" / "tasks" / "write.yml"):
        for task in walk_tasks(load(path)):
            include = task.get("ansible.builtin.include_role")
            if include and include.get("name") == "consumer_facts" and include.get("tasks_from") == "step":
                recorded.append(task["vars"]["consumer_step_id"])
    assert sorted(recorded) == sorted(car.step_ids(catalogue, implemented_only=True))
    assert len(recorded) == len(set(recorded))


def test_steps_are_recorded_in_catalogue_order():
    catalogue = car.load_catalogue()
    order = car.step_ids(catalogue, implemented_only=True)
    for path in (PROVISION, BOOTSTRAP):
        seen = [t["vars"]["consumer_step_id"] for t in walk_tasks(load(path))
                if (t.get("ansible.builtin.include_role") or {}).get("tasks_from") == "step"]
        assert seen == sorted(seen, key=order.index), path.name


def test_the_zitadel_role_prints_only_id_markers():
    text = (ROLES / "zitadel-org-provision" / "tasks" / "main.yml").read_text(encoding="utf-8")
    assert "ZITADEL_PROJECT_ID=" in text and "ZITADEL_APP_CLIENT=" in text
    for task in walk_tasks(load(ROLES / "zitadel-org-provision" / "tasks" / "main.yml")):
        msg = json.dumps(task.get("ansible.builtin.debug", {}))
        if "ZITADEL_APP_CLIENT" in msg or "ZITADEL_PROJECT_ID" in msg:
            assert "client_secret" not in msg and "secret" not in msg.lower().replace("secret_id", "")


def test_the_project_and_client_id_capture_accepts_only_ids():
    task = next(t for t in walk_tasks(load(BOOTSTRAP)) if str(t.get("name", "")).endswith("(non-secret ids only)"))
    facts = task["ansible.builtin.set_fact"]
    assert "([0-9]+)" in facts["consumer_sso_project_id"]
    # Digits, optionally `@<project>` (older API-app shape); anchored on the closing quote of the debug message.
    assert '([0-9]+(?:@[A-Za-z0-9_.-]+)?)"' in facts["consumer_sso_client_ids"]


# --- Functional: the real tasks, run by ansible-playbook -------------------------------------------


def run_play(tmp_path: Path, tasks: list, extra: dict, env: dict) -> subprocess.CompletedProcess:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    (tmp_path / "play.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}]), encoding="utf-8")
    env = {**env, "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"}
    return subprocess.run([str(ANSIBLE), "-i", "localhost,", str(tmp_path / "play.yml"), "-e", json.dumps(extra)],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def bridge_vars(src: str, dst: str, fields: list[str], required: bool = True) -> dict:
    return {
        "consumer_bridge_src_record": src, "consumer_bridge_dst_record": dst, "consumer_bridge_fields": fields,
        "consumer_bridge_required": required, "consumer_bridge_container": "openbao-openbao-1",
        "consumer_bridge_connection": "local", "consumer_openbao_primary_host": "localhost",
        "consumer_openbao_tls_self_signed": False, "consumer_openbao_admin_token": TOKEN,
    }


def bridge_play(tmp_path, fake, **kw):
    tasks = [{"ansible.builtin.include_tasks": str(BRIDGE)}, {"ansible.builtin.debug": {"msg": "OUTCOME={{ consumer_bridge_outcome }}"}}]
    return run_play(tmp_path, tasks, bridge_vars(**kw), fake.env)


S3_SRC = {"access_key_id": "GK-key-id-1", "secret_access_key": "s3-secret-VALUE-1", "endpoint": "ignored"}


@needs_ansible
def test_bridges_write_only_when_absent_or_different(tmp_path):  # AT-I02
    fake = make_fake_docker(tmp_path)
    fake.seed({"secret/proj-x/garage": S3_SRC})
    kw = dict(src="secret/proj-x/garage", dst="secret/x/s3", fields=["access_key_id", "secret_access_key"])
    first = bridge_play(tmp_path / "r1", fake, **kw)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "OUTCOME=written" in first.stdout
    assert fake.store["secret/x/s3"] == {"access_key_id": "GK-key-id-1", "secret_access_key": "s3-secret-VALUE-1"}
    assert len(fake.puts()) == 1
    second = bridge_play(tmp_path / "r2", fake, **kw)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "OUTCOME=unchanged" in second.stdout
    assert len(fake.puts()) == 1, "a re-run must not write again"
    assert fake.store["secret/proj-x/garage"] == S3_SRC, "the source is never changed"
    fake.seed({"secret/x/s3": {"access_key_id": "OLD", "secret_access_key": "OLD"}})
    third = bridge_play(tmp_path / "r3", fake, **kw)
    assert "OUTCOME=written" in third.stdout and len(fake.puts()) == 2
    assert fake.store["secret/x/s3"]["access_key_id"] == "GK-key-id-1"


@needs_ansible
def test_the_bridge_never_prints_or_passes_a_value(tmp_path):  # AT-SEC03, HT-95
    fake = make_fake_docker(tmp_path)
    fake.seed({"secret/proj-x/garage": S3_SRC})
    proc = bridge_play(tmp_path / "r", fake, src="secret/proj-x/garage", dst="secret/x/s3", fields=["access_key_id", "secret_access_key"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for value in ("s3-secret-VALUE-1", "GK-key-id-1", TOKEN):
        assert value not in proc.stdout + proc.stderr
    for call in fake.calls:
        assert call["token_in_env"] is True
        for value in ("s3-secret-VALUE-1", "GK-key-id-1", TOKEN):
            assert all(value not in a for a in call["argv"]), call["argv"]
    put = fake.puts()[0]
    assert put["argv"][-1] == "-" and "s3-secret-VALUE-1" in put["stdin"]


@needs_ansible
def test_a_required_source_that_is_absent_fails_by_path_only(tmp_path):
    fake = make_fake_docker(tmp_path)
    proc = bridge_play(tmp_path / "r", fake, src="secret/proj-x/garage", dst="secret/x/s3", fields=["access_key_id", "secret_access_key"])
    assert proc.returncode != 0
    assert "secret_write_failed" in proc.stdout + proc.stderr and "secret/proj-x/garage" in proc.stdout + proc.stderr
    assert fake.puts() == []


@needs_ansible
def test_a_source_that_lacks_a_field_fails(tmp_path):
    fake = make_fake_docker(tmp_path)
    fake.seed({"secret/proj-x/garage": {"access_key_id": "only-one"}})
    proc = bridge_play(tmp_path / "r", fake, src="secret/proj-x/garage", dst="secret/x/s3", fields=["access_key_id", "secret_access_key"])
    assert proc.returncode != 0 and fake.puts() == []


@needs_ansible
def test_an_optional_source_that_is_absent_is_skipped(tmp_path):
    fake = make_fake_docker(tmp_path)
    proc = bridge_play(tmp_path / "r", fake, src="secret/proj-x/zitadel/oidc/spa", dst="secret/x/oidc/spa", fields=["client_id", "client_secret"], required=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OUTCOME=source_absent" in proc.stdout and fake.puts() == []


@needs_ansible
def test_the_oidc_bridge_copies_each_confidential_app(tmp_path):
    fake = make_fake_docker(tmp_path)
    fake.seed({"secret/proj-x/zitadel/oidc/web": {"client_id": "12@x", "client_secret": "oidc-VALUE"}})
    proc = bridge_play(tmp_path / "r", fake, src="secret/proj-x/zitadel/oidc/web", dst="secret/x/oidc/web", fields=["client_id", "client_secret"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert fake.store["secret/x/oidc/web"] == {"client_id": "12@x", "client_secret": "oidc-VALUE"}
    assert "oidc-VALUE" not in proc.stdout + proc.stderr


@needs_ansible
def test_the_real_facts_tasks_record_steps_and_write_the_file(tmp_path):
    out = tmp_path / "facts.json"
    tasks = [
        {"ansible.builtin.include_role": {"name": "consumer_facts", "tasks_from": "step"}, "vars": {"consumer_step_id": "network_slice", "consumer_step_changed": True}},
        {"ansible.builtin.include_role": {"name": "consumer_facts", "tasks_from": "step"}, "vars": {"consumer_step_id": "gateway"}},
        {"ansible.builtin.include_role": {"name": "consumer_facts"}, "vars": {"consumer_facts_failed_phase": "provision"}},
    ]
    extra = {"consumer_facts_out": str(out), "consumer_venv_python": str(PYTHON), "consumer_repo_root": str(REPO), "project_slug": "x",
             "consumer_vlan_id": 109, "consumer_manifest": {"database": {"engine": "postgres"}, "workload": {"enabled": False}}}
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(ROLES)}
    proc = run_play(tmp_path / "run", tasks, extra, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    facts = json.loads(out.read_text(encoding="utf-8"))
    assert facts["slug"] == "x" and facts["vlan_id"] == 109 and facts["stopped_at"] == "provision"
    states = {s["id"]: s["state"] for s in facts["steps"]}
    assert states["network_slice"] == "done" and states["gateway"] == "done"
    assert states["db_infra"] == "failed"
    assert states["openbao_isolation"] == "not_attempted"
    assert "workload_infra" not in states
    assert facts["mutated"] is True
    assert oct(out.stat().st_mode & 0o777) == "0o600"


@needs_ansible
def test_no_facts_file_is_written_without_consumer_facts_out(tmp_path):
    extra = {"consumer_facts_out": "", "consumer_venv_python": str(PYTHON), "consumer_repo_root": str(REPO), "project_slug": "x"}
    proc = run_play(tmp_path / "run", [{"ansible.builtin.include_role": {"name": "consumer_facts"}}], extra, {**os.environ, "ANSIBLE_ROLES_PATH": str(ROLES)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not list(tmp_path.glob("**/facts.json"))


@needs_ansible
def test_the_real_capture_task_lifts_only_ids_from_the_child_output(tmp_path):
    task = next(t for t in walk_tasks(load(BOOTSTRAP)) if str(t.get("name", "")).endswith("(non-secret ids only)"))
    stdout = "\n".join([
        'TASK [x] ok: "msg": "ZITADEL_ORG_ID=398761863216627714"',
        '    "msg": "ZITADEL_PROJECT_ID=398761863216627715"',
        '    "msg": "ZITADEL_APP_CLIENT=dronefleet-spa|398761863216627716@dronefleet"',
        '    "msg": "ZITADEL_APP_CLIENT=dronefleet-web|398761863216627717@dronefleet"',
        '    "msg": "ZITADEL_APP_CLIENT=e2e-notes-web|398761863216627718"',  # live shape (E2E L1): a bare numeric OIDC client id
        '    "msg": "ZITADEL_APP_CLIENT=evil|12;rm -rf /@x"',
        '    "msg": "ZITADEL_PROJECT_ID=abc"',
        "client_secret=SHOULD-NOT-APPEAR",
    ])
    tasks = [task, {"ansible.builtin.debug": {"msg": "PROJECT={{ consumer_sso_project_id }} CLIENTS={{ consumer_sso_client_ids | to_json }}"}}]
    extra = {"consumer_sso_run": {"stdout": stdout}, "consumer_manifest": {"sso": {}}}
    proc = run_play(tmp_path, tasks, extra, os.environ.copy())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    line = next(l for l in proc.stdout.splitlines() if "PROJECT=" in l)
    assert "PROJECT=398761863216627715" in line
    clients = json.loads(line.split("CLIENTS=", 1)[1].rstrip('" '). replace('\\"', '"'))
    assert clients == {"dronefleet-spa": "398761863216627716@dronefleet", "dronefleet-web": "398761863216627717@dronefleet",
                       "e2e-notes-web": "398761863216627718"}
    assert "SHOULD-NOT-APPEAR" not in line
