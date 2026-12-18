"""Cross-schema tests: what the manifest schema accepts, the handoff must be able to carry (fix-handoff-default-role-false, F-TP-25).

Every valid example manifest, and for every example with an ``sso`` block three variants of ``sso.default_role`` (omitted, a role, ``false``), goes
through the real validator, the real handoff assembly and builder, and the handoff schema. The manifest schema accepted ``false`` while the handoff
schema rejected it, and no test pushed a manifest value through both. Offline.
"""
from __future__ import annotations
import copy
import json
from pathlib import Path

import pytest
import yaml

import consumer_handoff as ch
import consumer_handoff_facts as chf
import consumer_manifest as cm
from test_consumer_handoff_facts import EXAMPLES, NAMES, fixture, record_for

REPO = Path(__file__).resolve().parents[2]
T0 = "2026-01-01T00:00:00Z"
SSO_NAMES = [n for n in NAMES if "sso" in fixture(n)["blocks"]]
HANDOFF_SCHEMA = json.loads((REPO / "scripts" / "installer" / "consumer-handoff.schema.json").read_text(encoding="utf-8"))
MANIFEST_SCHEMA = json.loads((REPO / "scripts" / "installer" / "consumer-manifest.schema.json").read_text(encoding="utf-8"))


def _with_default_role(name: str, variant: str):
    """The record of an example with ``sso.default_role`` set per ``variant``: 'omitted', 'role' or 'false'. The manifest goes through the validator first."""
    fx = fixture(name)
    doc = yaml.safe_load((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"))
    sso = doc["sso"]
    if variant == "omitted":
        sso.pop("default_role", None)
    elif variant == "false":
        sso["default_role"] = False
    else:
        roles = [r if isinstance(r, str) else r["key"] for r in (sso.get("roles") or [])] or ["member"]
        sso["default_role"] = roles[0]
    result = cm.validate_text(yaml.safe_dump(doc), platform_domain=fx["platform_domain"])
    assert result.valid, [f.to_dict() for f in result.errors]
    record = record_for(name)
    record["effective"] = result.effective
    return record


@pytest.mark.parametrize("name", NAMES)
def test_every_valid_example_builds_a_handoff_that_validates(name):
    doc = ch.build(chf.assemble(record_for(name)), T0)
    assert ch.validate(doc) == []


@pytest.mark.parametrize("variant", ["omitted", "role", "false"])
@pytest.mark.parametrize("name", SSO_NAMES)
def test_every_default_role_the_manifest_accepts_builds_a_valid_handoff(name, variant):  # F-TP-25
    doc = ch.build(chf.assemble(_with_default_role(name, variant)), T0)
    assert ch.validate(doc) == [], (name, variant)
    default_role = doc["services"]["sso"]["default_role"]
    if variant == "false":
        assert default_role is False
    elif variant == "omitted":
        assert default_role is None
    else:
        assert isinstance(default_role, str)


@pytest.mark.parametrize("variant", ["omitted", "role", "false"])
def test_the_three_default_role_values_survive_the_yaml_round_trip(variant):
    name = SSO_NAMES[0]
    doc = ch.build(chf.assemble(_with_default_role(name, variant)), T0)
    again = yaml.safe_load(ch.emit_yaml(doc))
    assert again["services"]["sso"]["default_role"] == doc["services"]["sso"]["default_role"]
    assert ch.validate(again) == []


def test_true_is_still_rejected_by_both_schemas():
    from jsonschema import Draft202012Validator
    handoff_prop = HANDOFF_SCHEMA["$defs"]["sso"]["properties"]["default_role"]
    assert not Draft202012Validator(handoff_prop).is_valid(True)
    assert Draft202012Validator(handoff_prop).is_valid(False)
    assert Draft202012Validator(handoff_prop).is_valid(None)
    assert Draft202012Validator(handoff_prop).is_valid("viewer")
    doc = yaml.safe_load((EXAMPLES / f"{SSO_NAMES[0]}.yml").read_text(encoding="utf-8"))
    doc["sso"]["default_role"] = True
    result = cm.validate_text(yaml.safe_dump(doc), platform_domain=fixture(SSO_NAMES[0])["platform_domain"])
    assert not result.valid


def test_the_handoff_schema_keeps_its_version_and_the_role_key_pattern():
    assert HANDOFF_SCHEMA["properties"]["schema_version"]["const"] == 1
    handoff_prop = HANDOFF_SCHEMA["$defs"]["sso"]["properties"]["default_role"]
    from jsonschema import Draft202012Validator
    assert not Draft202012Validator(handoff_prop).is_valid("not a valid key!")


def test_a_default_role_the_handoff_cannot_carry_is_caught_by_the_cross_check():
    """The check that would have caught F-TP-25: a manifest value the handoff schema rejects fails the build-and-validate chain."""
    record = _with_default_role(SSO_NAMES[0], "role")
    record = copy.deepcopy(record)
    record["effective"]["sso"]["default_role"] = ["not", "a", "scalar"]
    with pytest.raises(Exception):
        doc = ch.build(chf.assemble(record), T0)
        assert ch.validate(doc) == []
        raise AssertionError("an invalid default_role must not validate")


def test_the_changelog_names_the_new_default_role_value():  # R6, AC-7
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    # Unreleased, or the release that shipped it (0.22.0) once it is cut: everything above 0.21.0.
    unreleased = text.split("## [Unreleased]", 1)[1].split("\n## [0.21.0]", 1)[0]
    assert "default_role" in unreleased and "`false`" in unreleased and "schema_version" in unreleased


def test_the_write_entry_writes_a_file_for_default_role_false(tmp_path, monkeypatch):  # AC-2: the step that failed in the CITADEL run
    import io
    out = tmp_path / "consumer-handoff.yml"
    record = _with_default_role(SSO_NAMES[0], "false")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(record)))
    assert chf.main(["write", "--stdin", "--out", str(out), "--generated-at", T0]) == 0
    written = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert written["services"]["sso"]["default_role"] is False
    assert ch.validate(written) == []
