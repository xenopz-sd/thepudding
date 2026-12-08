"""Step and resource catalogue tests (manifest-apply-entrypoint S9): AT-F02 (catalogue part), AP-PART-02.
The mapping of a step failure to an exit code and to the handoff sections is slice S13 (`test_consumer_apply_result.py`).
Offline.
"""
from __future__ import annotations
import copy
import json
import os
import stat
from pathlib import Path
import pytest
import yaml
import consumer_apply_resources as car
REPO = Path(__file__).resolve().parents[2]
BASELINE = REPO / "tests" / "fixtures" / "consumer-apply-step-ids.baseline.json"
CAT = car.load_catalogue()
#: The 21 ids of AP-PART-02, in execution order, plus `ready_checks` (the design's step map adds it).
AP_PART_02 = [
    "network_slice", "gateway", "db_infra", "db_inventory", "workload_infra", "workload_inventory", "l3_reachability",
    "openbao_isolation", "db_credential_bridge", "workload_approle", "refresh_identity", "sso_org", "object_storage",
    "s3_bridge", "oidc_bridge", "ready_guest", "credential_staging", "agent_sidecar", "route_registration", "app_probe",
    "handoff_write",
]
HANDOFF_SECTIONS = {"database", "sso", "secrets", "object_storage", "workload", "expose"}


def test_the_catalogue_validates_against_its_schema():
    assert CAT["schema_version"] == 1
    schema = json.loads(car.SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["$id"] == "consumer-apply-resources.schema.json"


def test_every_ap_part_02_id_exists_in_order_and_ready_checks_is_added():
    ids = car.step_ids(CAT)
    assert [i for i in ids if i != "ready_checks"] == AP_PART_02
    assert "ready_checks" in ids and len(ids) == 22


def test_step_ids_are_never_renamed_or_dropped():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))["step_ids"]
    assert set(baseline) <= set(car.step_ids(CAT))
    assert car.step_ids(CAT)[: len(baseline)] == baseline or set(car.step_ids(CAT)) >= set(baseline)


def test_every_step_maps_to_known_sections_and_a_phase():
    for step in CAT["steps"]:
        assert set(step["sections"]) <= HANDOFF_SECTIONS, step["id"]
        assert set(step["applies_when"]) <= HANDOFF_SECTIONS, step["id"]
        assert step["phase"] in car.PHASES[1:]


def test_steps_are_in_phase_order():
    phases = [car.PHASES.index(s["phase"]) for s in CAT["steps"]]
    assert phases == sorted(phases)


def test_every_step_of_the_catalogue_is_implemented_now():
    assert [s["id"] for s in CAT["steps"] if not s["implemented"]] == []


def test_the_catalogue_rejects_a_bad_file(tmp_path):
    bad = copy.deepcopy(CAT)
    bad["steps"][0]["phase"] = "somewhere"
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(bad), encoding="utf-8")
    with pytest.raises(car.CatalogueError):
        car.load_catalogue(path)
    bad = copy.deepcopy(CAT)
    bad["resources"][0]["created_by"] = "no_such_step"
    path.write_text(yaml.safe_dump(bad), encoding="utf-8")
    with pytest.raises(car.CatalogueError, match="unknown step"):
        car.load_catalogue(path)
    bad = copy.deepcopy(CAT)
    bad["steps"].append(copy.deepcopy(bad["steps"][0]))
    path.write_text(yaml.safe_dump(bad), encoding="utf-8")
    with pytest.raises(car.CatalogueError, match="duplicate"):
        car.load_catalogue(path)
    bad = copy.deepcopy(CAT)
    bad["steps"][-1]["implemented"] = False
    bad["steps"][-1].pop("since", None)
    path.write_text(yaml.safe_dump(bad), encoding="utf-8")
    with pytest.raises(car.CatalogueError):
        car.load_catalogue(path)


def test_applicable_steps_follow_the_declared_blocks():
    ids = lambda blocks: [s["id"] for s in car.applicable_steps(CAT, blocks)]  # noqa: E731
    assert ids([]) == ["handoff_write"], "the handoff is written for every run"
    assert ids(["database"]) == ["network_slice", "gateway", "db_infra", "db_inventory", "openbao_isolation", "db_credential_bridge", "handoff_write"]
    assert "oidc_bridge" in ids(["sso"]) and "s3_bridge" not in ids(["sso"])
    assert ids(["object_storage"]) == ["object_storage", "s3_bridge", "handoff_write"]
    assert "l3_reachability" in ids(["workload", "expose"]) and "l3_reachability" not in ids(["workload"])
    unimplemented = {s["id"] for s in CAT["steps"] if not s["implemented"]}
    assert not unimplemented & set(ids(["database", "sso", "secrets", "object_storage", "workload", "expose"]))


def facts(recorded_ids, failed_phase=None, declared=("database", "secrets")):
    recorded = {i: {"state": "done", "changed": i == "db_infra"} for i in recorded_ids}
    return car.build_facts(CAT, slug="x", vlan_id=100, declared=declared, recorded=recorded, failed_phase=failed_phase)


def test_a_clean_run_marks_recorded_steps_done_and_the_rest_unrecorded():
    all_ids = [s["id"] for s in car.applicable_steps(CAT, ["database", "secrets"])]
    doc = facts(all_ids)
    assert {s["state"] for s in doc["steps"]} == {"done"}
    assert doc["stopped_at"] == "none" and doc["outcome_hint"] == "succeeded" and doc["mutated"] is True
    partial = facts(all_ids[:-1])
    assert partial["steps"][-1]["state"] == "unrecorded"


def test_the_first_unrecorded_step_of_the_failed_phase_fails_and_later_steps_are_not_attempted():
    doc = facts(["network_slice", "gateway", "db_infra"], failed_phase="provision")
    states = {s["id"]: s["state"] for s in doc["steps"]}
    assert states["db_inventory"] == "failed"
    assert states["openbao_isolation"] == "not_attempted" and states["db_credential_bridge"] == "not_attempted"
    assert [s for s in doc["steps"] if s["state"] == "failed"][0]["error"] == {"code": "provision_failed"}
    assert doc["stopped_at"] == "provision" and doc["outcome_hint"] == "run_failed"


def test_a_failure_in_a_later_phase_keeps_earlier_steps_done():
    done = [s["id"] for s in car.applicable_steps(CAT, ["database", "secrets"]) if s["phase"] == "provision"]
    doc = facts(done + ["openbao_isolation"], failed_phase="bootstrap")
    states = {s["id"]: s["state"] for s in doc["steps"]}
    assert all(states[i] == "done" for i in done)
    assert states["db_credential_bridge"] == "failed" and states["workload_approle"] == "not_attempted"


def test_a_preflight_failure_attempts_nothing():
    doc = facts([], failed_phase="preflight")
    assert doc["stopped_at"] == "preflight"
    assert {s["state"] for s in doc["steps"]} == {"not_attempted"}
    assert doc["mutated"] is False


def test_an_unknown_phase_is_refused():
    with pytest.raises(car.CatalogueError):
        facts([], failed_phase="somewhere")


def test_facts_carry_ids_states_and_booleans_only():
    doc = facts(["network_slice"], failed_phase="provision")
    text = json.dumps(doc)
    for forbidden in ("password", "token", "secret_id", "client_secret", "BEGIN"):
        assert forbidden not in text
    assert set(doc) == {"facts_version", "slug", "vlan_id", "stopped_at", "outcome_hint", "steps", "sections", "mutated", "preflight_errors"}
    for step in doc["steps"]:
        assert set(step) <= {"id", "sections", "state", "changed", "error"}


def test_the_cli_writes_a_private_atomic_file(tmp_path, capsys):
    out = tmp_path / "state" / "facts.json"
    rc = car.main(["facts", "--out", str(out), "--slug", "x", "--vlan-id", "100", "--declared", "database",
                   "--recorded", json.dumps({"network_slice": {"state": "done", "changed": True}}), "--failed-phase", "provision"])
    assert rc == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["steps"][0] == {"id": "network_slice", "sections": ["database", "workload"], "state": "done", "changed": True}
    assert [p.name for p in out.parent.iterdir()] == ["facts.json"]
    assert car.main(["ids"]) == 0 and "network_slice" in capsys.readouterr().out


def test_the_cli_refuses_bad_input_without_writing(tmp_path, capsys):
    out = tmp_path / "facts.json"
    assert car.main(["facts", "--out", str(out), "--slug", "x", "--recorded", "[1]"]) == 2
    assert car.main(["facts", "--out", str(out), "--slug", "x", "--recorded", "not json"]) == 2
    assert not out.exists()
    assert "error:" in capsys.readouterr().err


def test_a_failed_write_leaves_no_temp_file(tmp_path, monkeypatch):
    out = tmp_path / "facts.json"
    monkeypatch.setattr(car.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError(28, "full")))
    with pytest.raises(OSError):
        car.write_facts(out, {"a": 1})
    assert list(tmp_path.iterdir()) == []
