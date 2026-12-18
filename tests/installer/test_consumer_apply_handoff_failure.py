"""A handoff that cannot be written is reported as what it is (fix-handoff-default-role-false, R5, AC-4).

A schema failure repeats on every retry, so it is ``retryable: false`` with an operator remedy and the schema path in ``context``. An I/O failure can pass on
retry and stays ``retryable: true``. The writer leaves a small marker file (``--failure-out``) that the launcher reads; without a marker an exit-5 run is
reported as before. Offline: the real writer and launcher, a fake playbook runner.
"""
from __future__ import annotations
import io
import json
from pathlib import Path

import pytest
import yaml

import consumer_handoff_facts as chf
from test_consumer_apply_launcher import FakeRunner, facts_doc, put_manifest, repo, result_of, run  # noqa: F401 (repo is a fixture)
from test_consumer_handoff_facts import record_for

REPO = Path(__file__).resolve().parents[2]
T0 = "2026-01-01T00:00:00Z"
WRITE_YML = (REPO / "ansible" / "roles" / "consumer_handoff" / "tasks" / "write.yml").read_text(encoding="utf-8")
PLAYBOOK = (REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml").read_text(encoding="utf-8")


def _write(monkeypatch, record, out, marker):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(record)))
    return chf.main(["write", "--stdin", "--out", str(out), "--generated-at", T0, "--failure-out", str(marker)])


def test_the_writer_records_a_schema_failure_with_its_path(tmp_path, monkeypatch, capsys):
    record = record_for("database-only")
    record["captured"]["db_host"] = ""  # an endpoint host the schema refuses
    marker = tmp_path / "failure.json"
    assert _write(monkeypatch, record, tmp_path / "out" / "consumer-handoff.yml", marker) == 1
    doc = json.loads(marker.read_text(encoding="utf-8"))
    assert doc["reason"] == "schema" and doc["path"].startswith("/services/database/endpoint/host")
    assert "handoff_write_failed (schema)" in capsys.readouterr().err
    assert (marker.stat().st_mode & 0o777) == 0o600


def test_the_writer_records_an_io_failure(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory is needed", encoding="utf-8")
    marker = tmp_path / "failure.json"
    assert _write(monkeypatch, record_for("database-only"), blocker / "consumer-handoff.yml", marker) == 2
    doc = json.loads(marker.read_text(encoding="utf-8"))
    assert doc["reason"] == "io" and doc["path"] == ""


def test_a_successful_write_leaves_no_marker(tmp_path, monkeypatch):
    marker = tmp_path / "failure.json"
    assert _write(monkeypatch, record_for("database-only"), tmp_path / "consumer-handoff.yml", marker) == 0
    assert not marker.exists()


def test_the_write_task_and_the_playbook_carry_the_marker_variable():
    assert "--failure-out" in WRITE_YML and "consumer_handoff_failure_out" in WRITE_YML
    assert 'consumer_handoff_failure_out: ""' in PLAYBOOK


class MarkerRunner(FakeRunner):
    """A runner that, like the playbook's write task, leaves a failure marker where the launcher said."""
    def __init__(self, marker: dict | None, **kw):
        super().__init__(**kw)
        self.marker = marker
    def __call__(self, argv, env, pass_fds, cwd):
        for arg in argv:
            if arg.startswith("consumer_handoff_failure_out=") and self.marker is not None:
                Path(arg.split("=", 1)[1]).write_text(self.marker if isinstance(self.marker, str) else json.dumps(self.marker), encoding="utf-8")
        self.last_failure_out = next((a.split("=", 1)[1] for a in argv if a.startswith("consumer_handoff_failure_out=")), None)
        return super().__call__(argv, env, pass_fds, cwd)


def _failed_run(repo, marker):
    manifest = put_manifest(repo)
    runner = MarkerRunner(marker, rc=2, facts=facts_doc(stopped="bootstrap", hint="run_failed", mutated=True))
    code, text = run(repo, manifest, runner)
    return code, result_of(text), runner


def test_a_schema_failure_is_not_retryable(repo):  # F-TP-25: the same check fails on every retry
    code, doc, runner = _failed_run(repo, {"reason": "schema", "path": "/services/sso/default_role", "message": "False is not of type 'string', 'null'"})
    err = doc["errors"][0]
    assert code == 5 and err["code"] == "handoff_write_failed"
    assert err["retryable"] is False and err["remedy"]["kind"] == "operator"
    assert err["context"] == {"reason": "schema", "path": "/services/sso/default_role"}
    assert doc["mutated"] is True and doc["handoff"]["written"] is False


def test_an_io_failure_stays_retryable(repo):
    code, doc, _ = _failed_run(repo, {"reason": "io", "path": "", "message": "OSError: No space left on device"})
    err = doc["errors"][0]
    assert code == 5 and err["code"] == "handoff_write_failed" and err["retryable"] is True
    assert err["remedy"]["kind"] == "retry" and "consumer_apply.py apply" in err["remedy"]["command"]
    assert err["context"]["reason"] == "io"


@pytest.mark.parametrize("marker", [None, "not json", {"reason": "something-else"}, ["a", "list"]])
def test_without_a_usable_marker_an_exit_5_run_is_reported_as_before(repo, marker):
    code, doc, _ = _failed_run(repo, marker)
    err = doc["errors"][0]
    assert code == 5 and err["code"] == "run_failed" and err["retryable"] is True and err["context"] == {"step": "see handoff"}


def test_the_marker_file_is_removed_after_the_run(repo):
    _, _, runner = _failed_run(repo, {"reason": "schema", "path": "/x", "message": "m"})
    assert runner.last_failure_out and not Path(runner.last_failure_out).exists()


def test_the_marker_message_is_never_echoed_into_the_result(repo):
    sentinel = "SENTINEL-marker-message-ZZZ"
    _, doc, _ = _failed_run(repo, {"reason": "schema", "path": "/services/sso/default_role", "message": sentinel})
    assert sentinel not in json.dumps(doc)
