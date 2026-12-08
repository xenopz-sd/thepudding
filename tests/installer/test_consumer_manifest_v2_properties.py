"""Property tests for the Consumer_Manifest validator (manifest-v2-contract S1).

Rows: MT-43 (a single-field mutation yields exactly the schema-keyword code at that pointer,
the strategies are hand-written, decision TM-3), MT-61 (findings are sorted and stable).

Offline. The derivation, substitution and injection properties (MT-11, MT-18, MT-34, MT-79)
arrive with slice S2.
"""
from __future__ import annotations

import copy

from hypothesis import given, settings
from hypothesis import strategies as st

import consumer_manifest as cm

BASES = [
    {"schema_version": 2, "slug": "example"},
    {"schema_version": 2, "slug": "a-b", "database": {"engine": "postgres", "tier": "small"},
     "workload": {"enabled": True, "tier": "medium", "count": 1},
     "expose": {"enabled": True, "host": "shop", "port": 8080, "tls": "terminate", "health_path": "/h"},
     "object_storage": {"buckets": ["data"], "website": ["data"]},
     "secrets": {"workload_token_ttl": 10, "workload_token_max_ttl": 20, "secret_id_ttl": 5, "secret_id_num_uses": 0}},
]

# (pointer tokens, wrong value, expected code). Each wrong value breaks exactly one keyword.
MUTATIONS = [
    (["schema_version"], "2", "type_mismatch"),
    (["slug"], 5, "type_mismatch"),
    (["slug"], "UPPER", "pattern_violation"),
    (["slug"], "a" * 21, "length_violation"),
    (["database", "engine"], "oracle", "enum_violation"),
    (["database", "tier"], "gigantic", "enum_violation"),
    (["database", "tier"], 3, "type_mismatch"),
    (["database", "extra"], 1, "unknown_key"),
    (["workload", "count"], 0, "range_violation"),
    (["workload", "count"], "1", "type_mismatch"),
    (["workload", "enabled"], "yes", "type_mismatch"),
    (["expose", "port"], 70000, "range_violation"),
    (["expose", "host"], "a.b", "pattern_violation"),
    (["expose", "health_path"], "x", "pattern_violation"),
    (["object_storage", "buckets"], [], "length_violation"),
    (["object_storage", "buckets"], ["a", "a"], "duplicate_value"),
    (["secrets", "secret_id_ttl"], 0, "range_violation"),
    (["secrets", "secret_id_num_uses"], -1, "range_violation"),
    (["secrets", "unknown"], 1, "unknown_key"),
]


def _applicable(base, tokens) -> bool:
    node = base
    for tok in tokens[:-1]:
        if not isinstance(node, dict) or tok not in node:
            return False
        node = node[tok]
    return isinstance(node, dict)


@settings(max_examples=200)
@given(base=st.sampled_from(BASES), mutation=st.sampled_from(MUTATIONS))
def test_single_field_mutation_yields_expected_code(base, mutation):  # MT-43
    tokens, value, code = mutation
    if not _applicable(base, tokens):
        return
    doc = copy.deepcopy(base)
    node = doc
    for tok in tokens[:-1]:
        node = node[tok]
    node[tokens[-1]] = value
    if code in ("length_violation", "duplicate_value") and tokens[0] == "object_storage" and "website" in doc.get("object_storage", {}):
        doc["object_storage"].pop("website")  # keep the subset rule out of a single-keyword mutation
    findings = [(f.code, f.path) for f in cm.validate_document(doc).errors]
    expected_path = "/" + "/".join(str(t) for t in tokens)
    if code == "duplicate_value":
        expected_path += "/1"
    assert findings == [(code, expected_path)], (tokens, value)


@settings(max_examples=200)
@given(
    mutations=st.lists(st.sampled_from(MUTATIONS), min_size=1, max_size=4),
    base=st.sampled_from(BASES),
)
def test_findings_are_sorted_and_stable(mutations, base):  # MT-61
    doc = copy.deepcopy(base)
    for tokens, value, _code in mutations:
        if _applicable(doc, tokens):
            node = doc
            for tok in tokens[:-1]:
                node = node[tok]
            node[tokens[-1]] = value
    first = cm.validate_document(doc)
    second = cm.validate_document(copy.deepcopy(doc))
    assert [f.to_dict() for f in first.errors] == [f.to_dict() for f in second.errors]
    positions = cm._dict_positions(doc)
    assert list(first.errors) == cm._sorted(list(first.errors), positions)
    assert first.exit_code == (0 if not first.errors else 1)


# --- S2: effective fixpoint, single-pass substitution, injection strings ------------

import yaml  # noqa: E402
from pathlib import Path  # noqa: E402

import consumer_substitution as sub  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
DOMAIN = "platform.example.test"


def _valid_examples() -> list[dict]:
    out = []
    for path in sorted(EXAMPLES.glob("*.yml")):
        if path.name.endswith((".invalid.yml", ".errors.yml", ".handoff.yml")):
            continue
        out.append(yaml.safe_load(path.read_text(encoding="utf-8")))
    return out


@settings(max_examples=60, deadline=None)
@given(example=st.sampled_from(_valid_examples()))
def test_effective_manifest_is_a_fixpoint(example):  # MT-18
    first = cm.validate_document(example, platform_domain=DOMAIN)
    assert first.valid
    second = cm.validate_document(first.effective, platform_domain=DOMAIN)
    assert second.valid and second.effective == first.effective  # nothing derived or substituted twice


_text = st.text(alphabet="abc${}.:/ -_", max_size=14)


@settings(max_examples=300)
@given(value=_text, slug=st.sampled_from(["p", "a-b"]), domain=st.sampled_from(["x.example.test", "y.test"]))
def test_substitution_is_single_pass(value, slug, domain):  # MT-34
    variables = {"slug": slug, "platform_domain": domain, "expose.host": None}
    resolved, problems = sub.resolve(value, variables)
    if not problems:
        # Equivalent to one left-to-right replace over the original string.
        expected = value.replace("$${", "\0").replace("${slug}", slug).replace("${platform_domain}", domain).replace("\0", "${")
        assert resolved == expected
    # A value that was substituted in is never scanned again.
    assert sub.resolve("${slug}", {"slug": "${platform_domain}", "platform_domain": domain}) == ("${platform_domain}", [])


INJECTIONS = ["{{ 7*7 }}", "$(id)", "../x", "`id`", "a b", "a'b", 'a"b', "a\\b", "x\n", "${slug}"]


def _string_leaves(node, ptr=()):
    if isinstance(node, str):
        yield ptr, node
    elif isinstance(node, dict):
        for k, v in node.items():
            if k != "schema_version":
                yield from _string_leaves(v, (*ptr, k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _string_leaves(v, (*ptr, i))


def _set(doc, ptr, value):
    node = doc
    for tok in ptr[:-1]:
        node = node[tok]
    node[ptr[-1]] = value


def test_injection_strings_are_rejected_in_every_string_field():  # MT-79
    import copy

    leaves = 0
    for example in _valid_examples():
        for ptr, original in list(_string_leaves(example)):
            leaves += 1
            for bad in INJECTIONS:
                doc = copy.deepcopy(example)
                _set(doc, ptr, bad)
                result = cm.validate_document(doc, platform_domain=DOMAIN)
                assert result.errors, f"{'/'.join(map(str, ptr))} accepted {bad!r} (was {original!r})"
    assert leaves >= 60  # the walk covers the real fields (non-vacuity)
