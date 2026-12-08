"""Version, duplicate-key, derivation and cross-field rule tests (manifest-v2-contract, S1 and S2).

Rows: MT-01 to MT-04 (schema_version), MT-12, MT-14, MT-20, MT-25 (derived fields and the documented
contradictions), MT-24 (duplicate keys at every depth), MT-40 (every XF rule is implemented),
MT-41 (one negative and one positive case per XF rule, MC-XF-02), MT-42 (no cascade).
Offline.
"""
from __future__ import annotations

import textwrap

import pytest

import consumer_manifest as cm


DOMAIN = "platform.example.test"


def run(manifest: dict) -> list[tuple[str, str]]:
    """(code, path) of every error finding for an in-memory manifest."""
    return [(f.code, f.path) for f in cm.validate_document(manifest, platform_domain=DOMAIN).errors]


def v2(**blocks) -> dict:
    return {"schema_version": 2, "slug": "example", **blocks}


# --- MT-01 .. MT-04: schema_version ---------------------------------------


@pytest.mark.parametrize("bad", ["2", True, 2.0, None, [2]])
def test_schema_version_must_be_integer(bad):  # MT-01
    assert ("type_mismatch", "/schema_version") in run({"schema_version": bad, "slug": "example"})


@pytest.mark.parametrize("good", [1, 2])
def test_supported_integers_pass(good):  # MT-01
    assert run({"schema_version": good, "slug": "example"}) == []


@pytest.mark.parametrize("bad", [0, 3, -1, 99])
def test_unsupported_versions_name_the_supported_set(bad):  # MT-02
    result = cm.validate_document({"schema_version": bad, "slug": "example"})
    (finding,) = result.errors
    assert finding.code == "schema_version_unsupported"
    assert finding.path == "/schema_version"
    assert finding.context["supported"] == [1, 2] == list(cm.SUPPORTED_SCHEMA_VERSIONS)
    assert result.exit_code == 1


def test_missing_schema_version_is_v1_with_one_warning():  # MT-03
    result = cm.validate_document({"slug": "example"})
    assert result.valid and result.exit_code == 0
    (warning,) = result.warnings
    assert warning.code == "schema_version_missing"
    assert warning.severity == "warning"
    assert warning.hint == 'add "schema_version: 2"'
    assert cm.validate_document({"schema_version": 2, "slug": "example"}).warnings == ()


def test_v1_requires_the_fields_v2_makes_optional():  # MT-04
    manifest = {"slug": "example", "database": {}}
    codes = run(manifest)
    assert ("required_missing", "/database/db_name") in codes
    assert ("required_missing", "/database/db_role") in codes
    assert run({"schema_version": 2, "slug": "example", "database": {}}) == []
    assert run({"schema_version": 1, "slug": "example", "database": {}}) == codes
    # sso: org_name and auth_method are v1-required.
    sso = {"app_registrations": [{"name": "app", "app_type": "api"}]}
    v1 = run({"slug": "example", "sso": sso})
    assert ("required_missing", "/sso/org_name") in v1
    assert ("required_missing", "/sso/app_registrations/0/auth_method") in v1
    assert run({"schema_version": 2, "slug": "example", "sso": sso}) == []
    # secrets: every field is v1-required; `secrets: {}` is valid in v2.
    assert len([c for c in run({"slug": "example", "secrets": {}}) if c[0] == "required_missing"]) == 6
    assert run({"schema_version": 2, "slug": "example", "secrets": {}}) == []
    # expose.host is v1-required when enabled.
    assert ("required_missing", "/expose/host") in run({"slug": "example", "expose": {"enabled": True}})


# --- MT-24: duplicate keys at every depth ----------------------------------


def test_duplicate_keys_at_every_depth():
    text = textwrap.dedent(
        """\
        schema_version: 2
        slug: example
        database:
          tier: small
          tier: medium
        database:
          engine: postgres
        sso:
          app_registrations:
            - name: app
              app_type: api
              name: other
        """
    )
    result = cm.validate_text(text)
    pairs = [(f.code, f.path) for f in result.errors]
    assert pairs == [
        ("duplicate_key", "/database/tier"),
        ("duplicate_key", "/database"),
        ("duplicate_key", "/sso/app_registrations/0/name"),
    ]
    assert result.errors[0].context == {"first": "/database/tier"}
    assert result.exit_code == 1


def test_no_false_positive_duplicates_in_valid_manifest():
    text = "schema_version: 2\nslug: example\ndatabase:\n  tier: small\nsso:\n  app_registrations:\n    - {name: a, app_type: api}\n    - {name: b, app_type: api}\n"
    assert cm.validate_text(text).valid


# --- MT-41: structural XF rules, one negative and one positive each ---------

FULL = v2(
    database={"engine": "postgres", "tier": "small"},
    sso={
        "app_registrations": [
            {"name": "web", "app_type": "public-spa", "redirect_uris": ["https://x.example.test/cb"]},
            {"name": "api", "app_type": "api"},
        ],
        "roles": ["admin", {"key": "viewer", "display_name": "Viewer"}],
        "default_role": "viewer",
        "login_policy": {"allow_register": False},
    },
    secrets={"workload_token_ttl": 10, "workload_token_max_ttl": 20},
    workload={"enabled": True, "tier": "small", "count": 1},
    expose={"enabled": True, "host": "shop", "port": 8080, "tls": "terminate", "health_path": "/healthz"},
    object_storage={"buckets": ["data", "docs"], "website": ["docs"]},
)


def mutate(base: dict, tokens: list, value) -> dict:
    import copy

    out = copy.deepcopy(base)
    node = out
    for tok in tokens[:-1]:
        node = node[tok]
    if value is _DELETE:
        del node[tokens[-1]]
    else:
        node[tokens[-1]] = value
    return out


_DELETE = object()

XF_CASES = [
    # id, tokens, bad value, expected code, expected pointer
    ("XF-01", ["monitoring"], {"x": 1}, "unknown_key", "/monitoring"),
    ("XF-02a", ["sso", "org_nam"], "x", "unknown_key", "/sso/org_nam"),
    ("XF-02b", ["sso", "app_registrations", 0, "extra"], 1, "unknown_key", "/sso/app_registrations/0/extra"),
    ("XF-02c", ["sso", "login_policy", "foo"], True, "unknown_key", "/sso/login_policy/foo"),
    ("XF-02d", ["object_storage", "acl"], "public", "unknown_key", "/object_storage/acl"),
    ("XF-04a", ["slug"], _DELETE, "required_missing", "/slug"),
    ("XF-04b", ["slug"], "Bad--Slug", "pattern_violation", "/slug"),
    ("XF-04c", ["slug"], "a" * 21, "length_violation", "/slug"),
    ("XF-05a", ["database", "engine"], "oracle", "enum_violation", "/database/engine"),
    ("XF-05b", ["database", "tier"], "xlarge", "enum_violation", "/database/tier"),
    ("XF-05c", ["workload", "tier"], "huge", "enum_violation", "/workload/tier"),
    ("XF-05d", ["sso", "app_registrations", 0, "app_type"], "native", "enum_violation", "/sso/app_registrations/0/app_type"),
    ("XF-05e", ["sso", "app_registrations", 0, "auth_method"], "mtls", "enum_violation", "/sso/app_registrations/0/auth_method"),
    ("XF-05f", ["expose", "tls"], "plain", "enum_violation", "/expose/tls"),
    ("XF-07a", ["expose", "host"], "app.example.test", "pattern_violation", "/expose/host"),
    ("XF-07b", ["expose", "host"], "-x", "pattern_violation", "/expose/host"),
    ("XF-10a", ["sso", "roles", 0], "bad role", "pattern_violation", "/sso/roles/0"),
    ("XF-10b", ["sso", "roles", 1], "admin", "duplicate_value", "/sso/roles/1", [(["sso", "default_role"], False)]),
    ("XF-16a", ["sso", "app_registrations"], [], "length_violation", "/sso/app_registrations"),
    ("XF-16b", ["sso", "app_registrations"], _DELETE, "required_missing", "/sso/app_registrations"),
    ("XF-17a", ["sso", "login_policy", "allow_register"], "yes", "type_mismatch", "/sso/login_policy/allow_register"),
    ("XF-20a", ["secrets", "workload_token_ttl"], 0, "range_violation", "/secrets/workload_token_ttl"),
    ("XF-20b", ["secrets", "workload_token_ttl"], -1, "range_violation", "/secrets/workload_token_ttl"),
    ("XF-20c", ["secrets", "workload_token_ttl"], "3600", "type_mismatch", "/secrets/workload_token_ttl"),
    ("XF-20d", ["secrets", "secret_id_num_uses"], -1, "range_violation", "/secrets/secret_id_num_uses"),
    ("XF-20e", ["secrets", "workload_token_ttl"], True, "type_mismatch", "/secrets/workload_token_ttl"),
    ("XF-22a", ["workload", "count"], 0, "range_violation", "/workload/count"),
    ("XF-22b", ["workload", "count"], 1.5, "type_mismatch", "/workload/count"),
    ("XF-23a", ["expose", "port"], 0, "range_violation", "/expose/port"),
    ("XF-23b", ["expose", "port"], 65536, "range_violation", "/expose/port"),
    ("XF-23c", ["expose", "health_path"], "healthz", "pattern_violation", "/expose/health_path"),
    ("XF-23d", ["expose", "health_path"], "/" + "a" * 256, "length_violation", "/expose/health_path"),
    ("XF-23e", ["expose", "health_path"], "/{{ 7*7 }}", "pattern_violation", "/expose/health_path"),
    ("XF-24a", ["object_storage", "buckets", 0], "my-data", "pattern_violation", "/object_storage/buckets/0"),
    ("XF-24b", ["object_storage", "buckets"], [], "length_violation", "/object_storage/buckets"),
    ("XF-24c", ["object_storage", "buckets", 1], "data", "duplicate_value", "/object_storage/buckets/1"),
    ("XF-24d", ["object_storage", "buckets"], _DELETE, "required_missing", "/object_storage/buckets"),
    ("XF-25a", ["object_storage", "website"], ["ghost"], "website_not_in_buckets", "/object_storage/website/0"),
    ("XF-25b", ["object_storage", "website"], ["docs", "docs"], "duplicate_value", "/object_storage/website/1"),
    ("XF-09", ["sso", "default_role"], "ghost", "default_role_not_in_roles", "/sso/default_role"),
    ("XF-09b", ["sso", "default_role"], True, "enum_violation", "/sso/default_role"),
    ("XF-19", ["secrets", "workload_token_ttl"], 30, "token_ttl_order", "/secrets/workload_token_ttl"),
    ("XF-15", ["sso", "app_registrations", 0, "name"], "../x", "pattern_violation", "/sso/app_registrations/0/name"),
]


def test_the_full_base_manifest_is_valid():
    assert run(FULL) == []


@pytest.mark.parametrize("case", XF_CASES, ids=[c[0] for c in XF_CASES])
def test_xf_rule_negative_case(case):  # MT-41
    _id, tokens, value, code, ptr, *pre = case
    base = FULL
    for pre_tokens, pre_value in (pre[0] if pre else []):
        base = mutate(base, pre_tokens, pre_value)
    assert run(mutate(base, tokens, value)) == [(code, ptr)]


def test_xf_positive_counterparts():  # MT-41
    assert run(mutate(FULL, ["sso", "default_role"], False)) == []  # false is allowed
    # Without sso.roles the default vocabulary applies, and `viewer` is in it.
    assert run(mutate(FULL, ["sso", "roles"], _DELETE)) == []
    assert run(mutate(FULL, ["slug"], "a" * 20)) == []
    assert run(mutate(FULL, ["slug"], "a")) == []
    assert run(mutate(FULL, ["expose", "port"], 65535)) == []
    assert run(mutate(FULL, ["object_storage", "website"], [])) == []


def test_default_role_without_roles_uses_the_default_vocabulary():  # XF-09
    base = v2(sso={"app_registrations": [{"name": "app", "app_type": "api"}], "default_role": "member"})
    assert run(base) == []
    base["sso"]["default_role"] = "owner"
    assert run(base) == [("default_role_not_in_roles", "/sso/default_role")]


def test_token_ttl_order_uses_the_defaults():  # XF-19: a lone ttl above the default max is an error
    assert run(v2(secrets={"workload_token_ttl": 90000})) == [("token_ttl_order", "/secrets/workload_token_ttl")]
    assert run(v2(secrets={"workload_token_max_ttl": 100})) == [("token_ttl_order", "/secrets/workload_token_max_ttl")]
    assert run(v2(secrets={"workload_token_ttl": 20, "workload_token_max_ttl": 20})) == []


def test_bucket_name_length_rule(monkeypatch):  # XF-24; unreachable with a 20-char slug and 32-char purpose
    monkeypatch.setattr(cm, "_BUCKET_NAME_MAX", 20)
    result = run(v2(object_storage={"buckets": ["abcdefghijkl"]}))
    assert result == [("bucket_name_too_long", "/object_storage/buckets/0")]


def test_trailing_newline_cannot_pass_a_pattern():  # MC-SEC-08: `$` in Python matches before a newline
    assert run(v2(object_storage={"buckets": ["data\n"]})) == [("pattern_violation", "/object_storage/buckets/0")]
    assert run({"schema_version": 2, "slug": "example\n"}) == [("pattern_violation", "/slug")]
    assert not cm.SLUG_RE.match("example\n")


def test_dependent_rules_are_skipped_after_a_type_error():  # MC-XF-03 (the full cascade row is MT-42 in S2)
    base = v2(sso={"app_registrations": [{"name": "app", "app_type": "api"}], "roles": "x", "default_role": "owner"})
    assert run(base) == [("type_mismatch", "/sso/roles")]


# --- S2: derived fields, the remaining XF rules, no cascade -----------------------

SPA = {"name": "web", "app_type": "public-spa", "redirect_uris": ["https://x.example.test/cb"]}
API = {"name": "api", "app_type": "api"}


def test_derived_fields_are_optional_and_must_equal_when_written():  # MT-12, XF-21, XF-26
    full = v2(
        database={"db_name": "example", "db_role": "example_app"},
        sso={"org_name": "proj-example", "app_registrations": [API]},
        secrets={"policy": "policy-example", "path": "secret/data/example"},
    )
    assert run(full) == []
    for tokens, value, ptr in [
        (["database", "db_name"], "other", "/database/db_name"),
        (["database", "db_role"], "example", "/database/db_role"),
        (["sso", "org_name"], "proj-other", "/sso/org_name"),
        (["secrets", "policy"], "policy-other", "/secrets/policy"),
        (["secrets", "path"], "secret/data/other", "/secrets/path"),
    ]:
        assert run(mutate(full, tokens, value)) == [("derived_value_mismatch", ptr)]
    result = cm.validate_document(mutate(full, ["database", "db_name"], "other"))
    assert result.errors[0].context == {"expected": "example", "actual": "other"}
    assert result.errors[0].hint == "remove the field or set it to example"
    # The same equality holds in version 1, where the fields are required.
    v1 = {"slug": "example", "database": {"db_name": "other", "db_role": "example_app"}}
    assert run(v1) == [("derived_value_mismatch", "/database/db_name")]


def test_secrets_path_has_one_canonical_form():  # MT-20, MC-CAN-01
    manifest = v2(secrets={"path": "secret/example"})
    (finding,) = cm.validate_document(manifest).errors
    assert finding.code == "derived_value_mismatch"
    assert finding.hint == "use the KV v2 API form secret/data/<slug>"
    assert run(v2(secrets={"path": "secret/data/example"})) == []
    assert run(v2(secrets={"path": "secret/data/other"})) == [("derived_value_mismatch", "/secrets/path")]


def test_v2_optionality_table():  # MT-14
    props = cm.SCHEMA["properties"]
    assert cm.SCHEMA["required"] == ["slug"]
    assert props["sso"]["required"] == ["app_registrations"]
    assert props["object_storage"]["required"] == ["buckets"]
    assert not any("required" in props[b] for b in ("database", "secrets", "workload", "expose"))
    assert run(v2(database={})) == [] and run(v2(secrets={})) == []
    assert run(v2(workload={"enabled": True}, secrets={})) == []
    assert run(v2(workload={"enabled": True})) == [("workload_requires_secrets", "/workload/enabled")]
    assert run(v2(object_storage={"buckets": ["data"]})) == []
    assert run(v2(sso={"app_registrations": [SPA]})) == []


def test_documented_contradictions_are_enforced():  # MT-25, MC-CAN-05
    assert run(v2(database={"db_name": "custom"})) == [("derived_value_mismatch", "/database/db_name")]
    assert run(v2(workload={"count": 2}, secrets={})) == []  # the quota (S3) limits it, the structure allows it
    assert run(v2(sso={"app_registrations": [{**SPA, "auth_method": "basic"}]})) == [
        ("auth_method_mismatch", "/sso/app_registrations/0/auth_method")]
    assert run(v2(sso={"app_registrations": [{"name": "web", "app_type": "public-spa"}]})) == [
        ("redirect_uris_required", "/sso/app_registrations/0/redirect_uris")]
    # An unregistered slug is accepted: slug_not_registered belongs to apply, not to the validator.
    assert run(v2()) == []


def test_xf_rules_added_in_s2():  # MT-41
    cases = {
        "XF-06": (v2(expose={"enabled": True}), [("expose_requires_workload", "/expose/enabled")]),
        "XF-08": (v2(workload={"enabled": True}), [("workload_requires_secrets", "/workload/enabled")]),
        "XF-11": (v2(sso={"app_registrations": [{"name": "w", "app_type": "confidential-web"}]}),
                  [("redirect_uris_required", "/sso/app_registrations/0/redirect_uris")]),
        "XF-11b": (v2(sso={"app_registrations": [{**SPA, "redirect_uris": []}]}),
                   [("redirect_uris_required", "/sso/app_registrations/0/redirect_uris")]),
        "XF-12": (v2(sso={"app_registrations": [{**API, "redirect_uris": ["https://x.example.test/cb"]}]}),
                  [("redirect_uris_not_applicable", "/sso/app_registrations/0/redirect_uris")]),
        "XF-13a": (v2(sso={"app_registrations": [{**SPA, "redirect_uris": ["https://x.example.test/cb#frag"]}]}),
                   [("redirect_uri_invalid", "/sso/app_registrations/0/redirect_uris/0")]),
        "XF-13b": (v2(sso={"app_registrations": [{**SPA, "redirect_uris": ["https://user@x.example.test/cb"]}]}),
                   [("redirect_uri_invalid", "/sso/app_registrations/0/redirect_uris/0")]),
        "XF-13c": (v2(sso={"app_registrations": [{**SPA, "redirect_uris": ["https://*.example.test/cb"]}]}),
                   [("redirect_uri_invalid", "/sso/app_registrations/0/redirect_uris/0")]),
        "XF-13d": (v2(sso={"app_registrations": [{**SPA, "redirect_uris": ["/relative"]}]}),
                   [("redirect_uri_invalid", "/sso/app_registrations/0/redirect_uris/0")]),
        "XF-13e": (v2(sso={"app_registrations": [{**SPA, "redirect_uris": ["http://localhost:5173/cb"]}]}),
                   [("redirect_uri_insecure_scheme", "/sso/app_registrations/0/redirect_uris/0")]),
        "XF-14": (v2(sso={"app_registrations": [{**SPA, "auth_method": "jwt-profile"}]}),
                  [("auth_method_mismatch", "/sso/app_registrations/0/auth_method")]),
        "XF-15": (v2(sso={"app_registrations": [API, {**API}]}),
                  [("duplicate_value", "/sso/app_registrations/1/name")]),
        "XF-19": (v2(secrets={"workload_token_ttl": 90000}), [("token_ttl_order", "/secrets/workload_token_ttl")]),
    }
    for name, (manifest, expected) in cases.items():
        assert run(manifest) == expected, name
    positives = [
        v2(sso={"app_registrations": [{**SPA, "dev_mode": True, "redirect_uris": ["http://localhost:5173/cb"]}]}),
        v2(sso={"app_registrations": [{**SPA, "auth_method": "none"}, {**API, "auth_method": "jwt-profile"}]}),
        v2(secrets={"workload_token_ttl": 1800, "workload_token_max_ttl": 14400}),
        v2(workload={"enabled": True}, secrets={}, expose={"enabled": True}),
        v2(expose={"enabled": False}),
    ]
    for manifest in positives:
        assert run(manifest) == []


def test_roles_not_asserted_is_a_warning_only():  # XF-18
    base = v2(sso={"app_registrations": [API], "roles": ["owner"], "project_role_assertion": False})
    result = cm.validate_document(base)
    assert result.valid and result.exit_code == 0
    assert [(w.code, w.path) for w in result.warnings] == [("roles_not_asserted", "/sso/project_role_assertion")]
    quiet = v2(sso={"app_registrations": [API], "project_role_assertion": False})
    assert cm.validate_document(quiet).warnings == ()


def test_no_cascade_and_all_independent_errors_reported():  # MT-42, AC-3
    cascade = v2(sso={"app_registrations": [API], "roles": "x", "default_role": "owner"})
    assert run(cascade) == [("type_mismatch", "/sso/roles")]
    three = v2(expose={"enabled": True}, database={"db_name": "other"}, secrets={"workload_token_ttl": 90000})
    assert sorted(run(three)) == sorted([
        ("expose_requires_workload", "/expose/enabled"),
        ("derived_value_mismatch", "/database/db_name"),
        ("token_ttl_order", "/secrets/workload_token_ttl"),
    ])


# --- MT-40: every XF rule of the requirements table has a test here -------------

#: XF id -> the test (or parametrized case id prefix) in this module that proves it.
XF_PROOF = {
    "XF-01": "XF-01", "XF-02": "XF-02a", "XF-03": "test_duplicate_keys_at_every_depth", "XF-04": "XF-04a",
    "XF-05": "XF-05a", "XF-06": "test_xf_rules_added_in_s2", "XF-07": "XF-07a", "XF-08": "test_xf_rules_added_in_s2",
    "XF-09": "XF-09", "XF-10": "XF-10a", "XF-11": "test_xf_rules_added_in_s2", "XF-12": "test_xf_rules_added_in_s2",
    "XF-13": "test_xf_rules_added_in_s2", "XF-14": "test_xf_rules_added_in_s2", "XF-15": "test_xf_rules_added_in_s2",
    "XF-16": "XF-16a", "XF-17": "XF-17a", "XF-18": "test_roles_not_asserted_is_a_warning_only",
    "XF-19": "test_xf_rules_added_in_s2", "XF-20": "XF-20a", "XF-21": "test_derived_fields_are_optional_and_must_equal_when_written",
    "XF-22": "XF-22a", "XF-23": "XF-23a", "XF-24": "XF-24a", "XF-25": "XF-25a",
    "XF-26": "test_derived_fields_are_optional_and_must_equal_when_written",
}


def test_every_xf_rule_is_implemented():  # MT-40
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / ".kiro/specs/manifest-v2-contract/requirements.md").read_text(encoding="utf-8")
    ids = sorted(set(__import__("re").findall(r"^\| (XF-\d\d) \|", text, __import__("re").M)))
    assert ids[0] == "XF-01" and len(ids) == 29
    outside_validator = {"XF-27", "XF-28", "XF-29"}  # apply and construction, not the validator
    for xf in ids:
        if xf in outside_validator:
            assert xf not in XF_PROOF
            continue
        proof = XF_PROOF[xf]
        assert proof.startswith("test_") and callable(globals().get(proof)) or proof in {c[0] for c in XF_CASES}, xf
