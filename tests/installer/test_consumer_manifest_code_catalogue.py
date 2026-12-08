"""The error-code catalogue is complete, produced and never shrinks (manifest-v2-contract S1 to S3).

Rows: MT-54 (every code has a producer, every produced code is catalogued), MT-63 (codes are
never removed), and the requirements table equals the schema enum (MT-57's second half).

``PENDING`` names the codes whose producer lands in a later slice. Slice S2 and S3 empty it;
the test asserts that it is empty once S3 has landed (``POLICY_SLICE_LANDED``). Offline.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import consumer_manifest as cm
from consumer_findings import CODES

REPO = Path(__file__).resolve().parents[2]
REQUIREMENTS = REPO / ".kiro" / "specs" / "manifest-v2-contract" / "requirements.md"
BASELINE = REPO / "tests" / "fixtures" / "consumer-error-codes.baseline.json"

#: Codes that Phase 3 (the apply spec) produces. This validator never does.
RESERVED_FOR_APPLY = {"slug_not_registered", "missing_platform_service"}

#: Producer still to come, with the slice that adds it (implementation-plan.md).
PENDING: dict[str, str] = {}  # S2 and S3 have landed: every catalogue code has a producer
POLICY_SLICE_LANDED = True


def _codes(result) -> set[str]:
    return {f.code for f in (*result.errors, *result.warnings)}


def _cli_codes(args: list[str]) -> set[str]:
    proc = subprocess.run([sys.executable, str(REPO / "scripts/installer/consumer_manifest.py"), *args, "--format", "json"],
                          capture_output=True, text=True, check=False, cwd=REPO)
    doc = json.loads(proc.stdout)
    return {f["code"] for f in (*doc["errors"], *doc["warnings"])}


def _policy():
    import consumer_policy

    return consumer_policy.load_policy(consumer_policy.DEFAULT_POLICY_PATH)


def _valid_file(tmp_path):
    path = tmp_path / "valid.yml"
    path.write_text("schema_version: 2\nslug: example\n")
    return path


def _collision(tmp_path, redirect=False):
    other = tmp_path / "other"
    other.mkdir(exist_ok=True)
    (other / "consumer-manifest.yml").write_text(
        "schema_version: 2\nslug: other\nsecrets: {}\nworkload: {enabled: true}\nexpose: {enabled: true, host: shop}\n"
    )
    if redirect:
        doc = _v2(sso={"app_registrations": [{"name": "a", "app_type": "public-spa", "redirect_uris": ["https://shop.platform.example.test/cb"]}]})
    else:
        doc = _v2(secrets={}, workload={"enabled": True}, expose={"enabled": True, "host": "shop"})
    return cm.validate_document(doc, platform_domain="platform.example.test", policy=_policy(), projects_dir=tmp_path)


def _v2(**blocks):
    return {"schema_version": 2, "slug": "example", **blocks}


def _fixtures(tmp_path, monkeypatch) -> dict[str, set[str]]:
    monkeypatch.setattr(cm, "_BUCKET_NAME_MAX", 20)
    app = [{"name": "a", "app_type": "api"}]
    return {
        "file_unreadable": _cli_codes(["--check", str(tmp_path / "absent.yml")]),
        "usage_error": _cli_codes(["--bogus"]),
        "yaml_syntax": _codes(cm.validate_text("slug: [x")),
        "not_a_mapping": _codes(cm.validate_text("- a\n")),
        "duplicate_key": _codes(cm.validate_text("slug: a\nslug: b\n")),
        "schema_version_missing": _codes(cm.validate_document({"slug": "a"})),
        "schema_version_unsupported": _codes(cm.validate_document({"schema_version": 9, "slug": "a"})),
        "unknown_key": _codes(cm.validate_document(_v2(x=1))),
        "required_missing": _codes(cm.validate_document({"schema_version": 2})),
        "type_mismatch": _codes(cm.validate_document(_v2(database="x"))),
        "enum_violation": _codes(cm.validate_document(_v2(database={"engine": "x"}))),
        "pattern_violation": _codes(cm.validate_document({"schema_version": 2, "slug": "A"})),
        "range_violation": _codes(cm.validate_document(_v2(workload={"count": 0}))),
        "length_violation": _codes(cm.validate_document({"schema_version": 2, "slug": "a" * 21})),
        "duplicate_value": _codes(cm.validate_document(_v2(object_storage={"buckets": ["a", "a"]}))),
        "default_role_not_in_roles": _codes(cm.validate_document(_v2(sso={"app_registrations": app, "default_role": "zz"}))),
        "token_ttl_order": _codes(cm.validate_document(_v2(secrets={"workload_token_ttl": 9, "workload_token_max_ttl": 1}))),
        "website_not_in_buckets": _codes(cm.validate_document(_v2(object_storage={"buckets": ["a"], "website": ["b"]}))),
        "bucket_name_too_long": _codes(cm.validate_document(_v2(object_storage={"buckets": ["abcdefghijkl"]}))),
        # S2
        "derived_value_mismatch": _codes(cm.validate_document(_v2(database={"db_name": "x"}))),
        "undefined_variable": _codes(cm.validate_document(_v2(sso={"app_registrations": [
            {"name": "a", "app_type": "public-spa", "redirect_uris": ["https://${platform_domain}/cb"]}]}))),
        "substitution_not_allowed": _codes(cm.validate_document(_v2(expose={"health_path": "/${slug}"}))),
        "expose_requires_workload": _codes(cm.validate_document(_v2(expose={"enabled": True}))),
        "workload_requires_secrets": _codes(cm.validate_document(_v2(workload={"enabled": True}))),
        "redirect_uris_required": _codes(cm.validate_document(_v2(sso={"app_registrations": [{"name": "a", "app_type": "public-spa"}]}))),
        "redirect_uris_not_applicable": _codes(cm.validate_document(_v2(sso={"app_registrations": [
            {"name": "a", "app_type": "api", "redirect_uris": ["https://x.example.test/cb"]}]}))),
        "redirect_uri_invalid": _codes(cm.validate_document(_v2(sso={"app_registrations": [
            {"name": "a", "app_type": "public-spa", "redirect_uris": ["/relative"]}]}))),
        "redirect_uri_insecure_scheme": _codes(cm.validate_document(_v2(sso={"app_registrations": [
            {"name": "a", "app_type": "public-spa", "redirect_uris": ["http://x.example.test/cb"]}]}))),
        "auth_method_mismatch": _codes(cm.validate_document(_v2(sso={"app_registrations": [
            {"name": "a", "app_type": "api", "auth_method": "none"}]}))),
        "roles_not_asserted": _codes(cm.validate_document(_v2(sso={"app_registrations": app, "roles": ["a"], "project_role_assertion": False}))),
        # S3
        "reserved_name": _codes(cm.validate_document({"schema_version": 2, "slug": "grafana"}, policy=_policy())),
        "host_collision": _codes(_collision(tmp_path)),
        "redirect_host_collision": _codes(_collision(tmp_path, redirect=True)),
        "quota_exceeded": _codes(cm.validate_document(_v2(workload={"count": 9}, secrets={}), policy=_policy())),
        "dev_flag_denied": _codes(cm.validate_document(_v2(sso={"app_registrations": [
            {"name": "a", "app_type": "api", "dev_mode": True}]}), policy=_policy())),
        "policy_unavailable": _cli_codes(["--check", str(_valid_file(tmp_path)), "--policy", str(tmp_path / "absent.yaml")]),
    }


def test_every_code_has_a_producer_and_every_produced_code_is_catalogued(tmp_path, monkeypatch):  # MT-54
    produced = _fixtures(tmp_path, monkeypatch)
    for code, codes in produced.items():
        assert code in CODES, f"{code} is produced but not in the catalogue"
        assert code in codes, f"the fixture for {code} did not produce it: {sorted(codes)}"
        assert codes <= set(CODES)
    missing = set(CODES) - set(produced) - RESERVED_FOR_APPLY - set(PENDING)
    assert not missing, f"codes with neither a producer nor a PENDING entry: {sorted(missing)}"
    assert set(PENDING) <= set(CODES) and not set(PENDING) & set(produced)
    if POLICY_SLICE_LANDED:
        assert not PENDING, "S3 has landed: every code needs a producer"


def test_codes_are_never_removed():  # MT-63
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))["codes"]
    assert set(baseline) <= set(CODES), f"removed or renamed: {sorted(set(baseline) - set(CODES))}"


def test_catalogue_equals_the_requirements_table():
    text = REQUIREMENTS.read_text(encoding="utf-8")
    table = text.split("**Error code catalogue", 1)[1].split("### 8.", 1)[0]
    listed = [c for row in table.splitlines() if row.startswith("| ") for c in re.findall(r"`([a-z_]+)`", row)]
    assert sorted(set(listed)) == sorted(CODES)


def test_severity_follows_the_code():
    assert {f.severity for f in cm.validate_document({"slug": "a"}).warnings} == {"warning"}
