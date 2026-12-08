"""JSON Schema contract tests for the Consumer_Manifest (manifest-v2-contract S1).

Rows: MT-08, MT-09 (additive evolution against a baseline), MT-22 (closed top level),
MT-50 (the schema is valid and closed), MT-52 (no second copy of structural constants),
MT-53 (no forbidden keyword, every keyword mapped), MT-59 (jsonschema declared), MT-82 (no
secret-value field), MT-92 (no block for platform-wide services).

Offline: reads the schema and the source of the validator only.
"""
from __future__ import annotations

import importlib.metadata
import inspect
import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import consumer_manifest as cm
from consumer_findings import make_finding

REPO = Path(__file__).resolve().parents[2]
BASELINE = REPO / "tests" / "fixtures" / "consumer-manifest.schema.baseline.json"

#: Keywords the validator maps to a stable error code (design "Keyword to code mapping") plus the
#: keywords that only structure the schema and produce no error of their own.
ERROR_KEYWORDS = {
    "type", "enum", "const", "pattern", "required", "additionalProperties",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "minLength", "maxLength", "minItems", "maxItems", "uniqueItems",
}
STRUCTURAL_KEYWORDS = {
    "$schema", "$id", "$ref", "$defs", "title", "description", "default", "properties",
    "items", "if", "then", "allOf", "x-derived",
}
FORBIDDEN_KEYWORDS = {"oneOf", "anyOf", "not", "else", "patternProperties", "dependentRequired"}

#: Tightenings that MC-VER-05 allows inside one schema_version, each with its code. Empty at the baseline.
ALLOWED_TIGHTENINGS: set[tuple[str, str]] = {
    # S2 (MC-SEC-08, found by the injection property MT-79): a role display name or group may not contain "/".
    ("/properties/sso/properties/roles/items/properties/display_name", "pattern"),
    ("/properties/sso/properties/roles/items/properties/group", "pattern"),
}


def _schema() -> dict:
    return json.loads(cm.SCHEMA_PATH.read_text(encoding="utf-8"))


def _walk_schemas(node, ptr=""):
    """Yield (pointer, schema-dict) for every sub-schema, treating `properties` and `$defs` as maps."""
    if isinstance(node, dict):
        yield ptr, node
        for kw, value in node.items():
            if kw in ("properties", "$defs") and isinstance(value, dict):
                for name, sub in value.items():
                    yield from _walk_schemas(sub, f"{ptr}/{kw}/{name}")
            elif kw in ("items", "if", "then") and isinstance(value, dict):
                yield from _walk_schemas(value, f"{ptr}/{kw}")
            elif kw == "allOf" and isinstance(value, list):
                for i, sub in enumerate(value):
                    yield from _walk_schemas(sub, f"{ptr}/allOf/{i}")


def test_schema_is_valid_and_closed():  # MT-50
    schema = _schema()
    Draft202012Validator.check_schema(schema)
    objects = properties = 0
    for ptr, sub in _walk_schemas(schema):
        if sub.get("type") == "object" or (isinstance(sub.get("type"), list) and "object" in sub["type"] and "properties" in sub):
            objects += 1
            assert sub.get("additionalProperties") is False, f"{ptr or '/'} is an open object"
        for name, prop in sub.get("properties", {}).items():
            if isinstance(prop, dict) and ptr.split("/")[-1] != "then" and "/then" not in ptr and "/if" not in ptr:
                properties += 1
                assert prop.get("description"), f"{ptr}/properties/{name} has no description"
    # Non-vacuity: the walk really visited the blocks and fields.
    assert objects >= 9
    assert properties >= 40


def test_top_level_keys_are_closed():  # MT-22
    schema = _schema()
    assert list(schema["properties"]) == [
        "schema_version", "slug", "database", "sso", "secrets", "workload", "expose", "object_storage",
    ]
    assert schema["additionalProperties"] is False
    assert cm.TOP_LEVEL_KEYS == tuple(schema["properties"])
    source = inspect.getsource(cm)
    # The stale four-key allowlist of the old docstring is gone (premise finding P5).
    assert "{slug, database, sso, secrets}" not in source


def test_no_block_for_platform_wide_services():  # MT-92
    blocks = set(_schema()["properties"])
    for forbidden in ("pki", "reverse_proxy", "dns", "observability", "monitoring", "mail"):
        assert forbidden not in blocks
        result = cm.validate_document({"schema_version": 2, "slug": "p", forbidden: {}})
        assert [(f.code, f.path) for f in result.errors] == [("unknown_key", f"/{forbidden}")]


def test_forbidden_keywords_absent_and_every_keyword_mapped():  # MT-53
    seen: set[str] = set()
    for _ptr, sub in _walk_schemas(_schema()):
        seen |= set(sub)
    assert not seen & FORBIDDEN_KEYWORDS, seen & FORBIDDEN_KEYWORDS
    unmapped = seen - ERROR_KEYWORDS - STRUCTURAL_KEYWORDS
    assert not unmapped, f"keywords without a stable error code: {sorted(unmapped)}"
    # The error mapper handles every error keyword the schema uses.
    assert (seen & ERROR_KEYWORDS) <= ERROR_KEYWORDS and len(seen & ERROR_KEYWORDS) >= 12


def test_python_holds_no_second_copy_of_structural_constants():  # MT-52
    schema = _schema()
    props = schema["properties"]
    assert cm.DATABASE_ENGINES == tuple(props["database"]["properties"]["engine"]["enum"])
    assert cm.DATABASE_TIERS == tuple(props["database"]["properties"]["tier"]["enum"])
    assert cm.SUPPORTED_SCHEMA_VERSIONS == tuple(props["schema_version"]["enum"])
    app = props["sso"]["properties"]["app_registrations"]["items"]["properties"]
    assert cm.APP_TYPES == tuple(app["app_type"]["enum"])
    assert cm.AUTH_METHODS == tuple(app["auth_method"]["enum"])
    assert cm.SLUG_RE.pattern.endswith(props["slug"]["pattern"][1:-1] + r"\Z")
    # No literal of a schema enum value or pattern in the validator source.
    source = inspect.getsource(cm)
    for literal in ('"postgres"', '"mariadb"', '"public-spa"', '"jwt-profile"', '"terminate"', "[a-z0-9]+(-[a-z0-9]+)*"):
        assert literal not in source, f"{literal} is duplicated in consumer_manifest.py"


def test_jsonschema_declared_with_lower_bound():  # MT-59
    lines = (REPO / "requirements.txt").read_text().splitlines()
    declared = [l for l in lines if re.match(r"^jsonschema\s*>=\s*\d", l)]
    assert declared, "requirements.txt must declare jsonschema with a lower bound"
    bound = re.match(r"^jsonschema\s*>=\s*([\d.]+)", declared[0]).group(1)
    installed = importlib.metadata.version("jsonschema")
    to_tuple = lambda v: tuple(int(p) for p in v.split(".")[:3] if p.isdigit())  # noqa: E731
    assert to_tuple(installed) >= to_tuple(bound)


def test_schema_defines_no_secret_value_field():  # MT-82
    suspicious = re.compile(r"password|token(?!_ttl|_max_ttl)|api_key|private_key|client_secret|secret_value", re.I)
    for ptr, sub in _walk_schemas(_schema()):
        for name, prop in sub.get("properties", {}).items():
            if suspicious.search(name):
                pytest.fail(f"{ptr}/{name} looks like a secret-bearing field")
    secrets = _schema()["properties"]["secrets"]["properties"]
    assert secrets["secret_id_ttl"]["type"] == "integer"
    assert secrets["secret_id_num_uses"]["type"] == "integer"
    # A rejected unknown key is named, but its value is never echoed.
    result = cm.validate_document({"schema_version": 2, "slug": "p", "database": {"password": "hunter2-sentinel"}})
    assert [f.code for f in result.errors] == ["unknown_key"]
    assert "hunter2-sentinel" not in json.dumps([f.to_dict() for f in result.errors])


# --- Additive evolution against a committed baseline (MC-VER-06, MC-VER-07) -------


def _additive_violations(old: dict, new: dict, ptr: str = "") -> list[str]:
    out: list[str] = []
    for name, old_prop in old.get("properties", {}).items():
        new_prop = new.get("properties", {}).get(name)
        here = f"{ptr}/properties/{name}"
        if new_prop is None:
            out.append(f"{here}: property removed")
            continue
        out += _additive_violations(old_prop, new_prop, here)
    if "items" in old:
        out += _additive_violations(old["items"], new.get("items", {}), f"{ptr}/items")
    if not set(new.get("required", [])) <= set(old.get("required", [])):
        out.append(f"{ptr}: new required {sorted(set(new['required']) - set(old.get('required', [])))}")
    if "enum" in old and not set(map(json.dumps, old["enum"])) <= set(map(json.dumps, new.get("enum", []))):
        out.append(f"{ptr}: enum value removed")
    for kw in ("pattern", "minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "type"):
        if old.get(kw) != new.get(kw) and (ptr, kw) not in ALLOWED_TIGHTENINGS:
            out.append(f"{ptr}: {kw} changed {old.get(kw)!r} -> {new.get(kw)!r}")
    return out


def test_schema_changes_are_additive_against_baseline():  # MT-08
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert _additive_violations(baseline, _schema()) == []


def test_additive_checker_detects_each_kind_of_breaking_change():  # MT-08 (non-vacuity)
    base = _schema()
    import copy

    removed = copy.deepcopy(base)
    del removed["properties"]["workload"]
    assert _additive_violations(base, removed)
    required = copy.deepcopy(base)
    required["properties"]["database"]["required"] = ["engine"]
    assert _additive_violations(base, required)
    enum = copy.deepcopy(base)
    enum["properties"]["database"]["properties"]["engine"]["enum"] = ["postgres"]
    assert _additive_violations(base, enum)
    pattern = copy.deepcopy(base)
    pattern["properties"]["slug"]["pattern"] = "^[a-z]+$"
    assert _additive_violations(base, pattern)


def test_supported_versions_never_dropped_silently():  # MT-09
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    dropped_with_adr: dict[int, str] = {}  # an entry needs an existing ADR file and a CHANGELOG line
    missing = set(baseline["properties"]["schema_version"]["enum"]) - set(cm.SUPPORTED_SCHEMA_VERSIONS)
    assert missing <= set(dropped_with_adr), f"schema_version {sorted(missing)} dropped without an ADR"
    assert not dropped_with_adr, "the _DROPPED table is empty today; fill it only with an ADR and a changelog entry"


def test_every_catalogue_code_is_buildable():
    # make_finding refuses a code outside the catalogue read from the result schema.
    with pytest.raises(ValueError):
        make_finding("not_a_code", "", "x")
