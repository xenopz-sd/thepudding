"""Parity tests between the places that hold a rule (manifest-v2-contract S1).

Row MT-23: the slug rule is identical in ``consumer_manifest.SLUG_RE``,
``consumer_derivation._SLUG_RE`` and ``onboard_project._SLUG_PATTERN`` (with the 20-character cap).
The derivation and TTL parity rows (MT-13, MT-15) arrive with slice S2. Offline.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import consumer_derivation as cd
import consumer_manifest as cm

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"


def _onboard_project():
    path = REPO / "infra" / "platform-foundation" / "scripts" / "onboard_project.py"
    spec = importlib.util.spec_from_file_location("onboard_project_parity", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


OP = _onboard_project()


def onboard_accepts(slug: str) -> bool:
    return bool(OP._SLUG_PATTERN.match(slug)) and 0 < len(slug) <= OP._SLUG_MAX_LEN


def manifest_accepts(slug: str) -> bool:
    return bool(cm.SLUG_RE.match(slug))


def derivation_accepts(slug: str) -> bool:
    try:
        cd.consumer_db_state_name(slug)
    except ValueError:
        return False
    return True


BOUNDARIES = ["a", "a" * 20, "a" * 21, "a--b", "-a", "a-", "A", "a_b", "123", "a-b-c", "", "a b", "ab\n", "é", "a-1"]


@pytest.mark.parametrize("slug", BOUNDARIES)
def test_slug_rule_identical_in_three_places(slug):  # MT-23
    verdicts = {manifest_accepts(slug), derivation_accepts(slug), onboard_accepts(slug)}
    assert len(verdicts) == 1, (slug, manifest_accepts(slug), derivation_accepts(slug), onboard_accepts(slug))


@settings(max_examples=300)
@given(st.text(alphabet="abcxyz019-_A \n", min_size=0, max_size=24))
def test_slug_rule_identical_on_generated_strings(slug):  # MT-23
    assert manifest_accepts(slug) == derivation_accepts(slug) == onboard_accepts(slug)


def test_doubled_hyphen_slug_is_a_pattern_violation_in_the_validator():
    result = cm.validate_document({"schema_version": 2, "slug": "a--b"})
    assert [(f.code, f.path) for f in result.errors] == [("pattern_violation", "/slug")]


# --- MT-13, MT-15: each derivation equals the role default it mirrors --------

import re  # noqa: E402

import yaml  # noqa: E402

ROLES = REPO / "ansible" / "roles"


def _defaults(role: str) -> dict:
    return yaml.safe_load((ROLES / role / "defaults" / "main.yml").read_text(encoding="utf-8"))


def _render(template: str, **context) -> str:
    import jinja2

    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["regex_replace"] = lambda value, pattern, repl="": re.sub(pattern, repl, value)
    return env.from_string(template).render(**context)


@pytest.mark.parametrize("slug", ["example-spa", "a", "a-b-c"])
def test_derivations_equal_role_defaults(slug):  # MT-13
    policy = _defaults("openbao_workload_approle")["openbao_project_policy_name"]
    assert cd.derive_policy_name(slug) == _render(policy, project_slug=slug)
    org = _defaults("zitadel-org-provision")["zop_org_name"]
    assert cd.derive_org_name(slug) == _render(org, zop_project_slug=slug)
    pg = _defaults("postgres-server")
    assert cd.derive_db_name(slug) == _render(pg["postgres_db_name"], postgres_project_slug=slug)
    assert cd.derive_db_role(slug) == _render(pg["postgres_app_role"], postgres_project_slug=slug)
    prefix = _defaults("garage_bucket_provision")["garage_bp_bucket_prefix"]
    assert cd.derive_bucket_name(slug, "data") == _render(prefix, project_slug=slug) + "data"


def test_kv_path_equals_the_policy_sub_paths_the_docs_state():  # MT-13
    # The policy grants secret/{data,metadata,...}/<slug>/*; the manifest path is the API form of the root.
    text = (REPO / "docs" / "CONSUMER-MANIFEST-REFERENCE.md").read_text(encoding="utf-8")
    assert "secret/data/<slug>" in text
    assert cd.derive_kv_path("p") == "secret/data/p"


def test_auth_method_pairs_are_the_apply_time_pairs():  # MT-13
    import zitadel_provision as zp

    short_type = {"public-spa": "spa", "confidential-web": "web", "api": "api"}
    short_method = {"none": "none", "basic": "basic", "jwt-profile": "jwt"}
    assert set(cm.APP_TYPES) == set(short_type)
    for app_type in cm.APP_TYPES:
        method = cd.derive_auth_method(app_type)
        assert (short_type[app_type], short_method[method]) in zp.VALID_COMBINATIONS
    assert len(zp.VALID_COMBINATIONS) == len(cm.APP_TYPES)


def test_schema_ttl_defaults_equal_role_defaults():  # MT-15
    role = _defaults("openbao_workload_approle")
    props = cm.SCHEMA["properties"]["secrets"]["properties"]
    assert props["workload_token_ttl"]["default"] == role["openbao_workload_token_ttl"]
    assert props["workload_token_max_ttl"]["default"] == role["openbao_workload_token_max_ttl"]
    assert props["secret_id_ttl"]["default"] == role["openbao_workload_secret_id_ttl"]
    assert props["secret_id_num_uses"]["default"] == role["openbao_workload_secret_id_num_uses"]
    # An explicit value overrides the default: the real project's 14400 stays valid.
    assert cm.validate_document({"schema_version": 2, "slug": "p", "secrets": {"workload_token_max_ttl": 14400}}).valid
