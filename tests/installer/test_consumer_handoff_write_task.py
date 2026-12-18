"""The apply path writes the handoff (manifest-apply-entrypoint S12): HT-101, HT-134, AT-DEG06, AT-DEG10, HO-FILE-03.

The REAL `consumer_handoff/tasks/write.yml` runs with `ansible-playbook` in a temporary repository root. The platform probes
are real bounded TCP connects, pointed at a closed local port through an endpoint file, so the platform entries come out
`unavailable` and the run still succeeds. Offline: nothing outside this machine is contacted.
"""
from __future__ import annotations
import json
import os
import subprocess
from pathlib import Path
import pytest
import yaml
import consumer_handoff as ch
import consumer_manifest as cm
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)
import sys  # noqa: E402
REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
WRITE = ROLES / "consumer_handoff" / "tasks" / "write.yml"
PLAYBOOK = REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml"
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
ANSIBLE = ansible_bin.path()
PYTHON = Path(sys.executable)
needs_ansible = ansible_bin.needs_ansible


def flat(tasks):
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from flat(task.get(key))


def run_write(tmp_path: Path, name: str = "database-only", **overrides):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True, exist_ok=True)
    (repo / "scripts" / "installer").symlink_to(REPO / "scripts" / "installer") if not (repo / "scripts" / "installer").exists() else None
    slug = yaml.safe_load((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"))["slug"]
    manifest_rel = f"infra/projects/{slug}/consumer-manifest.yml"
    (repo / "infra" / "projects" / slug).mkdir(parents=True, exist_ok=True)
    (repo / manifest_rel).write_text((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"), encoding="utf-8")
    result = cm.validate_text((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"), platform_domain="platform.example.test")
    extra = {
        "project_slug": slug, "consumer_repo_root": str(repo), "consumer_venv_python": str(PYTHON), "consumer_manifest_path": manifest_rel,
        "consumer_manifest": result.effective, "consumer_manifest_result": {"environment": "dev", "manifest_schema_version": 2},
        "consumer_platform_domain": "platform.example.test", "cluster_env_file": "cluster.dev.env", "consumer_vlan_id": 102,
        "consumer_db_guest_ip": "10.0.102.10", "consumer_openbao_primary_host": "10.0.20.10", "consumer_workload_creds_dir": str(tmp_path / "creds"),
        "consumer_svc03_inventory": "ansible/inventory/svc-03-object-storage.generated.yml", "consumer_handoff_probe_timeout": 1, "consumer_handoff_endpoints_file": str(tmp_path / "closed-endpoints.yaml"),
        "consumer_facts_out": "", "consumer_handoff_exit_code": 0, "consumer_handoff_failed_phase": "", "consumer_handoff_write_strict": True,
        "consumer_apply_recorded": {"db_infra": {"state": "done", "changed": True}, "db_credential_bridge": {"state": "done", "changed": True}},
        **overrides,
    }
    closed = yaml.safe_load((REPO / "scripts" / "installer" / "consumer-platform-endpoints.yaml").read_text(encoding="utf-8"))
    closed["reverse_proxy"]["ingress"] = {"host": "127.0.0.1", "port": 1}
    closed["dns"]["resolver"] = {"host": "127.0.0.1", "port": 1}
    closed["observability"]["prometheus"] = {"host": "127.0.0.1", "port": 1, "scope": "internal", "protocol": "http"}
    closed["mail"]["smtp"] = {"host": "127.0.0.1", "port": 1}
    (tmp_path / "closed-endpoints.yaml").write_text(yaml.safe_dump(closed), encoding="utf-8")
    tasks = [{"ansible.builtin.import_role": {"name": "platform_address"}},  # the index first, as every real play
             {"ansible.builtin.include_tasks": str(WRITE)}]
    (tmp_path / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    env = {**os.environ, "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_ROLES_PATH": str(ROLES)}
    proc = subprocess.run([str(ANSIBLE), "-i", "localhost,", str(tmp_path / "play.yml"), "-e", json.dumps(extra)],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    return proc, repo / "infra" / "projects" / slug / "consumer-handoff.yml"


@needs_ansible
def test_a_clean_run_writes_a_valid_file_and_prints_the_banner(tmp_path):  # HO-FILE-03, HO-FILE-10
    proc, path = run_write(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert ch.validate(doc) == []
    assert doc["slug"] == "example-db" and doc["environment"] == "dev" and doc["manifest"]["schema_version"] == 2
    assert doc["services"]["database"]["status"] == "created" and doc["services"]["database"]["endpoint"]["host"] == "10.0.102.10"
    assert doc["result"] == {"status": "succeeded", "exit_code": 0, "counts": {"created": 1, "reused": 0, "pending": 0, "failed": 0}, "errors": []}
    assert len(doc["manifest"]["sha256"]) == 64 and doc["manifest"]["sha256"] != "0" * 64
    assert "secret/data/example-db/db" in proc.stdout and "never shown" in proc.stdout
    assert oct(path.stat().st_mode & 0o777) == "0o644"


@needs_ansible
def test_unreachable_platform_services_are_reported_and_never_fail_the_run(tmp_path):  # AT-DEG06
    proc, path = run_write(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert set(doc["platform"]) == set(ch.PLATFORM_ORDER)
    for name in ("reverse_proxy", "dns", "observability"):
        assert doc["platform"][name]["availability"] == "unavailable"
        assert doc["platform"][name]["remedy"]["kind"] == "install" and "ansible-playbook" in doc["platform"][name]["remedy"]["command"]
    assert doc["result"]["status"] == "succeeded"


@needs_ansible
def test_a_run_that_stopped_part_way_writes_a_partial_file(tmp_path):  # HO-STAT-05, AT-DEG10
    proc, path = run_write(
        tmp_path, "full-acmefleet",
        consumer_handoff_exit_code=5, consumer_handoff_failed_phase="bootstrap", consumer_handoff_write_strict=False,
        consumer_apply_recorded={"network_slice": {"state": "done", "changed": True}, "gateway": {"state": "done", "changed": True},
                                 "db_infra": {"state": "done", "changed": True}, "db_inventory": {"state": "done"},
                                 "workload_infra": {"state": "done", "changed": True}, "workload_inventory": {"state": "done"},
                                 "l3_reachability": {"state": "done"}, "openbao_isolation": {"state": "done", "changed": True}},
        consumer_db_guest_ip="10.0.100.10", consumer_vlan_id=100,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert ch.validate(doc) == []
    assert doc["result"]["status"] == "failed" or doc["result"]["status"] == "partial"
    assert doc["result"]["exit_code"] == 5
    failed = [k for k, v in doc["services"].items() if v["status"] == "failed"]
    assert failed, "the sections that did not complete are failed, not guessed"
    for name in failed:
        assert doc["services"][name]["error"]["code"] in ("provision_failed", "not_attempted", "secret_write_failed")


@needs_ansible
def test_a_write_failure_fails_a_clean_run_and_only_warns_after_a_failure(tmp_path):  # HO-FILE-05
    (tmp_path / "repo" / "infra" / "projects").mkdir(parents=True)
    bad = {"consumer_vlan_id": 102, "consumer_db_guest_ip": ""}
    proc, _ = run_write(tmp_path / "a", **bad)
    assert proc.returncode != 0 and "handoff_write_failed" in proc.stdout + proc.stderr
    proc, path = run_write(tmp_path / "b", consumer_handoff_write_strict=False, **bad)
    assert proc.returncode == 0 and "WARN: handoff_write_failed" in proc.stdout + proc.stderr


@needs_ansible
def test_the_record_and_the_file_hold_no_secret_value(tmp_path):  # HO-SEC-01
    creds = tmp_path / "creds"
    creds.mkdir(parents=True)
    (creds / "example-db-workload-secret-id").write_text("SENTINEL-secret-id-VALUE", encoding="utf-8")
    proc, path = run_write(tmp_path)
    assert proc.returncode == 0
    assert "SENTINEL-secret-id-VALUE" not in proc.stdout + proc.stderr + path.read_text(encoding="utf-8")


def test_only_the_write_tasks_and_the_launcher_call_the_writer():  # HT-101
    callers = []
    for path in sorted((REPO / "ansible").rglob("*.yml")):
        if "consumer_handoff_facts.py" in path.read_text(encoding="utf-8"):
            callers.append(str(path.relative_to(REPO)))
    assert callers == ["ansible/roles/consumer_handoff/tasks/write.yml"]


def test_the_phase_rescues_write_the_file_without_failing_on_it():  # AT-DEG10, AT-F01
    play = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))[0]
    phases = [t for t in play["tasks"] if str(t.get("name", "")).startswith("Phase ")]
    for phase in phases[1:]:
        names = [str(r.get("name", "")) for r in phase["rescue"]]
        write = next(r for r in phase["rescue"] if "Write the handoff file" in str(r.get("name", "")))
        assert names.index(write["name"]) == 1, "facts flush first, the handoff second, the fail last"
        assert write["vars"]["consumer_handoff_write_strict"] is False and write["vars"]["consumer_handoff_exit_code"] == 5
        assert "ansible.builtin.fail" in phase["rescue"][-1]
    assert not any("Write the handoff file" in str(r.get("name", "")) for r in phases[0]["rescue"]), "preflight failures are the launcher's (S13)"


def test_the_success_path_writes_in_the_handoff_role_and_is_strict():
    tasks = list(flat(yaml.safe_load((ROLES / "consumer_handoff" / "tasks" / "main.yml").read_text(encoding="utf-8"))))
    write = next(t for t in tasks if "Write the handoff file and print its banner" in str(t.get("name", "")))
    assert write["vars"]["consumer_handoff_write_strict"] is True and write["vars"]["consumer_handoff_exit_code"] == 0


def test_probe_tasks_are_bounded_and_read_only():  # HT-134
    probes = next(t for t in flat(yaml.safe_load(WRITE.read_text(encoding="utf-8"))) if "Probe the platform-wide services" in str(t.get("name", "")))
    assert probes["failed_when"] is False and probes["changed_when"] is False
    argv = probes["ansible.builtin.command"]["argv"]
    assert "'--timeout'" in argv and "consumer_handoff_probe_timeout" in argv
    defaults = yaml.safe_load((ROLES / "consumer_handoff" / "defaults" / "main.yml").read_text(encoding="utf-8"))
    assert defaults["consumer_handoff_probe_timeout"] <= 5
