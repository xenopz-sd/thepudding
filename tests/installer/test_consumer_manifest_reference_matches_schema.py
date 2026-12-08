"""The field reference agrees with the JSON Schema (manifest-v2-contract S2): MT-21 and the doc check.

``docs/CONSUMER-MANIFEST-REFERENCE.md`` Part B lists every field. This test fails when a schema field
is missing from the page, when the page documents a field the schema does not have, or when a
fenced block shows ``secret/<slug>`` as a manifest value (MC-CAN-01). Offline.
"""
from __future__ import annotations

import re
from pathlib import Path

import consumer_manifest as cm

REPO = Path(__file__).resolve().parents[2]
REFERENCE = REPO / "docs" / "CONSUMER-MANIFEST-REFERENCE.md"

#: Containers whose members are documented in one row, not one row per member.
ROW_PER_BLOCK = {"sso.roles"}


def _leaf_paths(schema: dict, prefix: str = "") -> set[str]:
    out: set[str] = set()
    for name, prop in schema.get("properties", {}).items():
        path = f"{prefix}{name}"
        items = prop.get("items")
        if path in ROW_PER_BLOCK:
            out.add(path)
        elif "properties" in prop:
            out |= _leaf_paths(prop, path + ".")
        elif isinstance(items, dict) and "properties" in items:
            out.add(path)
            out |= _leaf_paths(items, path + "[].")
        else:
            out.add(path)
    return out


def _part_b() -> str:
    text = REFERENCE.read_text(encoding="utf-8")
    return text.split("## Part B", 1)[1].split("### Derived defaults", 1)[0]


def _documented() -> set[str]:
    return set(re.findall(r"^\| `([a-z_.\[\]]+)` \|", _part_b(), re.M))


def test_every_schema_field_is_documented_and_nothing_else():
    schema_paths = _leaf_paths(cm.SCHEMA)
    documented = _documented()
    assert schema_paths - documented == set(), f"undocumented schema fields: {sorted(schema_paths - documented)}"
    assert documented - schema_paths == set(), f"documented but not in the schema: {sorted(documented - schema_paths)}"
    assert len(schema_paths) >= 30  # non-vacuity


def test_role_sub_fields_are_described_in_their_row():
    row = next(l for l in _part_b().splitlines() if l.startswith("| `sso.roles` |"))
    for field in ("key", "display_name", "group"):
        assert field in row


def test_reference_explains_kv_forms_once_and_never_shows_the_cli_form_as_a_value():  # MT-21
    text = REFERENCE.read_text(encoding="utf-8")
    assert "secret/data/<slug>" in text
    explanations = [l for l in text.splitlines() if "bao kv" in l and "data/" in l and ("drop" in l or "omit" in l or "without" in l)]
    assert explanations, "the page must explain once that `bao kv` commands drop the `data/` segment"
    in_fence = False
    for line in text.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
        if in_fence and re.search(r"path:\s*secret/<slug>", line):
            raise AssertionError(f"a fenced block shows the CLI form as a manifest value: {line}")
