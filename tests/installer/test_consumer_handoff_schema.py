"""Handoff schema tests (consumer-handoff-artifact S7): HT-01 to HT-10, HT-124.
The schema is the authoritative description of the artefact. Offline.
"""
from __future__ import annotations
import copy
import json
from pathlib import Path
import pytest
import yaml
from jsonschema import Draft202012Validator
import consumer_handoff as ch
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
BASELINE = REPO / "tests" / "fixtures" / "consumer-handoff.schema.baseline.json"
SCHEMA = ch.load_schema()
GOLDENS = sorted(EXAMPLES.glob("*.handoff.yml"))
SECRET_KEYS = ("password", "secret_id_value", "token", "client_secret", "access_key", "private_key", "role_id")


def doc(name: str) -> dict:
    return yaml.safe_load((EXAMPLES / f"{name}.handoff.yml").read_text(encoding="utf-8"))


def walk(node, path=()):
    yield path, node
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk(v, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, path + (i,))


def test_there_are_ten_goldens():
    assert len(GOLDENS) == 10


def test_schema_is_valid_draft_2020_12_and_documented():  # HT-01
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["$schema"].endswith("2020-12/schema")
    assert SCHEMA["unevaluatedProperties"] is False
    for key in ("title", "description"):
        assert SCHEMA[key]
    for name, definition in SCHEMA["$defs"].items():
        assert definition, name
    described = sum(1 for p, n in walk(SCHEMA) if p and p[-1] == "description" and isinstance(n, str))
    assert described >= 40


@pytest.mark.parametrize("path", GOLDENS, ids=lambda p: p.name)
def test_every_golden_validates(path):
    assert ch.validate(yaml.safe_load(path.read_text(encoding="utf-8"))) == []


def test_top_level_and_section_keys():  # HT-02
    required = {"schema_version", "generated_at", "slug", "vlan_id", "environment", "platform_domain", "manifest", "result", "services", "platform"}
    assert required <= set(SCHEMA["required"])
    for path in GOLDENS:
        d = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert set(d) == required
        assert set(d["services"]) <= set(ch.SECTION_ORDER)
    d = doc("minimal")
    d["extra"] = 1
    assert ch.validate(d)
    d = doc("minimal")
    del d["result"]
    assert ch.validate(d)
    d = doc("database-only")
    d["services"]["queue"] = {"status": "created", "changes": []}
    assert ch.validate(d)


def _break_failed_without_error(s):
    s["status"] = "failed"
    s.pop("error", None)


def _break_pending_without_waiting(s):
    s["status"] = "pending"
    s.pop("waiting_for", None)


def _break_created_without_changes(s):
    s["status"] = "created"
    s["changes"] = []


def _break_reused_with_changes(s):
    s["status"] = "reused"
    s["changes"] = [{"resource": "x", "action": "create", "destructive": False}]


def _break_error_on_created(s):
    s["error"] = {"code": "provision_failed", "message": "m", "retryable": True, "remedy": {"kind": "none"}, "context": {}}


@pytest.mark.parametrize(
    "mutate",
    [_break_failed_without_error, _break_pending_without_waiting, _break_created_without_changes, _break_reused_with_changes, _break_error_on_created],
)
def test_inconsistent_status_cases_are_rejected(mutate):  # HT-03
    d = doc("database-only")
    mutate(d["services"]["database"])
    assert ch.validate(d)


def test_enums_equal_the_catalogues():  # HT-04
    defs = SCHEMA["$defs"]
    assert set(defs["error"]["properties"]["code"]["enum"]) == {
        "missing_platform_service", "platform_service_unreachable", "provision_failed", "secret_write_failed",
        "credential_stage_failed", "guest_not_ready", "route_registration_failed", "not_attempted", "handoff_write_failed",
    }
    assert set(defs["note"]["properties"]["id"]["enum"]) == set(ch.NOTE_TEXT) == set(ch.NOTE_PLACES)
    assert set(defs["remedy"]["properties"]["kind"]["enum"]) == {"retry", "install", "operator", "none"}
    assert defs["waitingFor"]["properties"]["condition"]["enum"] == ["app_health"]


@pytest.mark.parametrize("key", SECRET_KEYS)
@pytest.mark.parametrize("where", [("secrets",), ("secrets", "credential"), ("database",), ("workload",)])
def test_value_bearing_keys_are_rejected(key, where):  # HT-05
    d = doc("full-dronefleet")
    node = d["services"]
    for part in where:
        node = node[part]
    node[key] = "s3cr3t-value"
    assert ch.validate(d)


def test_platform_section_shape():  # HT-06
    d = doc("minimal")
    assert set(d["platform"]) == set(ch.PLATFORM_ORDER)
    for entry in d["platform"].values():
        assert entry["availability"] in ("available", "unavailable", "not_applicable")
    bad = copy.deepcopy(d)
    bad["platform"]["dns"]["availability"] = "maybe"
    assert ch.validate(bad)
    bad = copy.deepcopy(d)
    bad["platform"]["mail"] = {"availability": "unavailable"}
    assert ch.validate(bad)
    bad = copy.deepcopy(d)
    del bad["platform"]["mail"]
    assert ch.validate(bad)


def additive_violations(old, new, path="") -> list[str]:
    """Removed properties, narrowed enums and new required keys, recursively."""
    out: list[str] = []
    if isinstance(old, dict) and isinstance(new, dict):
        if "enum" in old and not set(map(json.dumps, old["enum"])) <= set(map(json.dumps, new.get("enum", []))):
            out.append(f"{path}: enum narrowed")
        for k in old.get("properties", {}):
            if k not in new.get("properties", {}):
                out.append(f"{path}/properties/{k}: removed")
        added = set(new.get("required", [])) - set(old.get("required", []))
        if added:
            out.append(f"{path}: new required {sorted(added)}")
        for k, v in old.items():
            if k in ("required", "enum") or k not in new:
                continue
            if isinstance(v, dict):
                out += additive_violations(v, new[k], f"{path}/{k}")
            elif isinstance(v, list) and isinstance(new[k], list):
                for i, item in enumerate(v):
                    if i < len(new[k]):
                        out += additive_violations(item, new[k][i], f"{path}/{k}/{i}")
    return out


def test_handoff_schema_changes_are_additive_against_baseline():  # HT-07
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert additive_violations(baseline, SCHEMA) == []


def test_the_additive_check_catches_removal_and_narrowing():
    new = copy.deepcopy(SCHEMA)
    new["$defs"]["remedy"]["properties"]["kind"]["enum"].remove("none")
    assert additive_violations(SCHEMA, new)
    new = copy.deepcopy(SCHEMA)
    del new["properties"]["slug"]
    assert additive_violations(SCHEMA, new)
    new = copy.deepcopy(SCHEMA)
    new["required"] = new["required"] + ["brand_new"]
    assert additive_violations(SCHEMA, new)


DROPPED: dict[int, str] = {}


def versions(schema: dict) -> set[int]:
    prop = schema["properties"]["schema_version"]
    return set(prop["enum"]) if "enum" in prop else {prop["const"]}


def test_handoff_versions_never_dropped_silently():  # HT-08
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    old = versions(baseline)
    now = versions(SCHEMA)
    assert old - now <= set(DROPPED)


def test_artefact_and_manifest_versions_are_independent():  # HT-09
    for name in ("sso-spa", "full-dronefleet"):
        d = doc(name)
        assert d["schema_version"] == 1
        assert d["manifest"]["schema_version"] == 2
        assert ch.validate(d) == []
    d = doc("sso-spa")
    d["schema_version"] = 2
    assert ch.validate(d)


def test_closed_and_open_enumerations():  # HT-10
    d = doc("database-only")
    d["services"]["database"]["notes"] = [{"id": "not_a_note", "text": "x"}]
    assert ch.validate(d)
    with pytest.raises(ch.HandoffError):
        ch._note("not_a_note", "database")
    d = doc("workload-expose")
    d["services"]["expose"]["waiting_for"]["condition"] = "something_else"
    assert ch.validate(d)


def test_refresh_modes():  # HT-124
    d = doc("workload-expose")
    assert d["services"]["secrets"]["credential"]["refresh"]["mode"] == "command"
    d["services"]["secrets"]["credential"]["refresh"]["mode"] = "api"
    assert ch.validate(d)
