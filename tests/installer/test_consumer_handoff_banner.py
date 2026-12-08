"""Handoff banner tests (consumer-handoff-artifact S8): HT-108.
The banner is a pure function of the artefact, so it cannot disagree with the file (HO-FILE-10).
"""
from __future__ import annotations
import copy
from pathlib import Path
import pytest
import yaml
import consumer_handoff as ch
EXAMPLES = Path(__file__).resolve().parents[2] / "docs" / "examples" / "consumer-manifests"
GOLDENS = sorted(EXAMPLES.glob("*.handoff.yml"))


def doc(name: str) -> dict:
    return yaml.safe_load((EXAMPLES / f"{name}.handoff.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", GOLDENS, ids=lambda p: p.name)
def test_banner_is_a_pure_function_of_the_artefact(path):  # HT-108
    d = yaml.safe_load(path.read_text(encoding="utf-8"))
    before = copy.deepcopy(d)
    first = ch.render_banner(d)
    assert ch.render_banner(d) == first
    assert d == before
    assert first[0] == first[-1] == "=" * 60
    assert d["slug"] in first[1]


def test_the_banner_names_the_app_readable_database_path():  # HT-108
    lines = ch.render_banner(doc("full-dronefleet"))
    text = "\n".join(lines)
    assert "secret/data/dronefleet/db" in text
    assert "secret/proj-" not in text
    assert "never shown" in text


def test_the_banner_never_names_an_operator_path_as_readable():  # HT-108
    d = doc("full-dronefleet")
    refs = d["services"]["database"]["operator_refs"]
    assert refs and all(r["app_readable"] is False for r in refs)
    text = "\n".join(ch.render_banner(d))
    for ref in refs:
        assert ref["path"] not in text


def test_a_state_that_is_not_present_is_shown_as_it_is():  # HT-108
    d = doc("full-dronefleet")
    d["services"]["database"]["secret_refs"][0]["state"] = "not_verified"
    assert "not_verified" in "\n".join(ch.render_banner(d))
    d["services"]["database"]["secret_refs"][0]["state"] = "absent"
    text = "\n".join(ch.render_banner(d))
    assert "absent" in text and "stored" not in text


def test_the_banner_prints_no_value():  # HT-108
    for path in GOLDENS:
        d = yaml.safe_load(path.read_text(encoding="utf-8"))
        text = "\n".join(ch.render_banner(d))
        for marker in ("password", "secret_id=", "token=", "BEGIN ", "eyJ"):
            assert marker not in text.lower() or marker == "password"
        sso = d["services"].get("sso") or {}
        for env in sso.get("public_env", []):
            assert f"{env['env']}=" not in text


def test_the_org_id_line_follows_the_artefact():  # HT-108 (test_consumer_handoff_org_id.py keeps the role contract)
    d = doc("sso-spa")
    text = "\n".join(ch.render_banner(d))
    assert d["services"]["sso"]["org"]["id"] in text
    d["services"]["sso"]["org"]["id"] = None
    assert "not reported by this run" in "\n".join(ch.render_banner(d))


def test_failed_and_not_attempted_sections_are_listed():  # HT-108
    d = doc("full-dronefleet")
    d["services"]["workload"] = {"status": "failed", "error": {
        "code": "provision_failed", "message": "m", "retryable": True, "remedy": {"kind": "none", "command": None, "description": "d"}, "context": {}}}
    d["services"]["expose"] = {"status": "failed", "error": {
        "code": "not_attempted", "message": "m", "retryable": True, "remedy": {"kind": "none", "command": None, "description": "d"},
        "context": {"blocked_by": "workload"}}}
    d["result"] = {"status": "partial", "exit_code": 6, "counts": {"created": 3, "reused": 0, "pending": 0, "failed": 2}, "errors": []}
    assert ch.validate(d) == []
    text = "\n".join(ch.render_banner(d))
    assert "workload: failed, provision_failed" in text
    assert "expose: failed, not_attempted (blocked by workload)" in text
    assert "partial (exit 6)" in text
    assert "Workload:" not in text and "Ingress" not in text


def test_a_pending_expose_is_shown_as_pending():  # HT-108
    text = "\n".join(ch.render_banner(doc("workload-expose")))
    assert "pending" in text and "waiting for the app" in text


def test_banner_cli_prints_the_lines(capsys):  # HT-108
    path = EXAMPLES / "minimal.handoff.yml"
    assert ch.main(["banner", str(path)]) == 0
    assert capsys.readouterr().out.rstrip("\n").splitlines() == ch.render_banner(doc("minimal"))
