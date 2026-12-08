"""Substitution tests (manifest-v2-contract S2): MT-30 to MT-35, MT-36 (static part).

The resolver is pure; the pipeline decides where a reference is allowed and which variables exist.
Offline.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import consumer_manifest as cm
import consumer_substitution as sub

REPO = Path(__file__).resolve().parents[2]
CLI = REPO / "scripts" / "installer" / "consumer_manifest.py"
DOMAIN = "platform.example.test"


def spa(uri: str, **extra) -> dict:
    block = {"app_registrations": [{"name": "app", "app_type": "public-spa", "redirect_uris": [uri]}]}
    return {"schema_version": 2, "slug": "example", "sso": block, **extra}


def run(manifest: dict, domain: str | None = DOMAIN):
    return cm.validate_document(manifest, platform_domain=domain)


def pairs(result) -> list[tuple[str, str]]:
    return [(f.code, f.path) for f in result.errors]


# --- MT-30: the syntax -----------------------------------------------------


def test_reference_syntax():
    assert sub.resolve("https://${slug}.x/cb", {"slug": "p"}) == ("https://p.x/cb", [])
    assert sub.resolve("a$${b", {}) == ("a${b", [])
    assert sub.resolve("plain", {}) == ("plain", [])


@pytest.mark.parametrize("bad", ["${slug:-x}", "${a|b}", "${ slug }", "${Slug}", "${", "x${slug", "${}"])
def test_malformed_references_are_errors_never_left_literal(bad):
    _value, problems = sub.resolve(bad, {"slug": "p"})
    assert problems and all(p.kind == "malformed" for p in problems)
    assert pairs(run(spa(f"https://{bad}.example.test/cb"))) == [
        ("pattern_violation", "/sso/app_registrations/0/redirect_uris/0")
    ]


def test_undefined_names_are_not_malformed():
    assert sub.resolve("${tenant}", {"slug": "p"})[1] == [sub.Problem("undefined", "tenant")]
    assert sub.resolve("${slug}", {"slug": None})[1] == [sub.Problem("undefined", "slug")]


# --- MT-31: only redirect_uris -----------------------------------------------


def test_substitution_only_in_redirect_uris():
    base = {
        "schema_version": 2, "slug": "example",
        "sso": {"app_registrations": [{"name": "app", "app_type": "api"}], "roles": ["${slug}"]},
        "workload": {"enabled": True}, "secrets": {},
        "expose": {"enabled": True, "health_path": "/${slug}"},
        "object_storage": {"buckets": ["${slug}"]},
    }
    base["sso"]["app_registrations"][0]["name"] = "${slug}"
    found = {f.path for f in run(base).errors if f.code == "substitution_not_allowed"}
    assert found == {
        "/sso/roles/0", "/sso/app_registrations/0/name", "/expose/health_path", "/object_storage/buckets/0",
    }
    # One clear error per field, not also a pattern error.
    assert not [f for f in run(base).errors if f.code == "pattern_violation" and f.path in found]


def test_v1_rejects_any_reference_and_says_how_to_fix():
    manifest = {"slug": "example", "sso": {"org_name": "proj-example", "app_registrations": [
        {"name": "app", "app_type": "public-spa", "auth_method": "none", "redirect_uris": ["https://${slug}.x/cb"]}]}}
    (finding,) = [f for f in cm.validate_document(manifest, platform_domain=DOMAIN).errors]
    assert finding.code == "substitution_not_allowed" and finding.hint == "set schema_version: 2"


# --- MT-32: variable sources ---------------------------------------------------


def test_variable_sources(tmp_path):
    result = run(spa("https://${slug}.${platform_domain}/cb"))
    assert result.valid
    assert result.effective["sso"]["app_registrations"][0]["redirect_uris"] == [f"https://example.{DOMAIN}/cb"]
    env = tmp_path / "cluster.env"
    env.write_text("PLATFORM_DOMAIN=lab.example.test\nSECRET_TOKEN=do-not-print\n")
    manifest = tmp_path / "m.yml"
    manifest.write_text("schema_version: 2\nslug: example\nsso:\n  app_registrations:\n    - {name: app, app_type: public-spa, redirect_uris: ['https://${slug}.${platform_domain}/cb']}\n")

    def cli(*args):
        return subprocess.run([sys.executable, str(CLI), "--check", str(manifest), "--format", "json", *args],
                              capture_output=True, text=True, check=False)

    from_env = cli("--cluster-env-file", str(env))
    assert from_env.returncode == 0 and "https://example.lab.example.test/cb" in from_env.stdout
    assert "do-not-print" not in from_env.stdout
    flag_wins = cli("--cluster-env-file", str(env), "--platform-domain", "flag.example.test")
    assert "https://example.flag.example.test/cb" in flag_wins.stdout


def test_expose_host_variable_includes_the_derived_default():
    manifest = {
        "schema_version": 2, "slug": "example", "secrets": {}, "workload": {"enabled": True},
        "expose": {"enabled": True},
        "sso": {"app_registrations": [{"name": "app", "app_type": "public-spa", "redirect_uris": ["https://${expose.host}.${platform_domain}/cb"]}]},
    }
    result = run(manifest)
    assert result.effective["sso"]["app_registrations"][0]["redirect_uris"] == [f"https://example.{DOMAIN}/cb"]
    manifest["expose"]["host"] = "shop"
    assert run(manifest).effective["sso"]["app_registrations"][0]["redirect_uris"] == [f"https://shop.{DOMAIN}/cb"]
    manifest["expose"]["enabled"] = False
    manifest["workload"]["enabled"] = False
    result = run(manifest)
    assert [(f.code, f.context["variable"]) for f in result.errors if f.code == "undefined_variable"] == [
        ("undefined_variable", "expose.host")
    ]


# --- MT-33: an undefined variable is an error ---------------------------------


def test_undefined_variable_is_an_error_and_never_a_placeholder():
    result = run(spa("https://${tenant}.${platform_domain}/cb"), domain=None)
    got = [(f.code, f.path, f.context["variable"]) for f in result.errors]
    assert got == [("undefined_variable", "/sso/app_registrations/0/redirect_uris/0", "tenant"),
                   ("undefined_variable", "/sso/app_registrations/0/redirect_uris/0", "platform_domain")][:len(got)]
    assert {g[2] for g in got} == {"tenant", "platform_domain"}
    assert "platform.example.test" not in str([f.to_dict() for f in result.errors])
    hint = next(f.hint for f in result.errors if f.context["variable"] == "platform_domain")
    assert hint == "pass --platform-domain or set PLATFORM_DOMAIN in the cluster env file"


# --- MT-34, MT-35: single pass, and the resolved value is validated ---------------


def test_a_substituted_value_is_never_rescanned():
    assert sub.resolve("${slug}", {"slug": "${platform_domain}", "platform_domain": "x"}) == ("${platform_domain}", [])


def test_a_bad_platform_domain_is_rejected_before_use(tmp_path):
    manifest = tmp_path / "m.yml"
    manifest.write_text("schema_version: 2\nslug: example\n")
    for bad in ("${slug}.x", "a/b.example.test", "not a domain"):
        proc = subprocess.run([sys.executable, str(CLI), "--check", str(manifest), "--platform-domain", bad, "--format", "json"],
                              capture_output=True, text=True, check=False)
        assert proc.returncode == 2 and '"usage_error"' in proc.stdout


def test_the_resolved_value_is_validated():  # MT-35
    insecure = run(spa("http://${slug}.${platform_domain}/cb"))
    assert pairs(insecure) == [("redirect_uri_insecure_scheme", "/sso/app_registrations/0/redirect_uris/0")]
    assert insecure.errors[0].context["resolved"] == f"http://example.{DOMAIN}/cb"
    escaped = run(spa("https://a.example.test/$${x}"))
    assert pairs(escaped) == [("pattern_violation", "/sso/app_registrations/0/redirect_uris/0")]


# --- MT-36: no second substitution in the roles -------------------------------


def test_no_role_implements_a_second_substitution():
    """No consumer_* role parses ``${...}`` itself: only the validator resolves references (MC-SUB-07)."""
    scanned = 0
    for tasks in sorted((REPO / "ansible" / "roles").glob("consumer_*/tasks/*.yml")):
        scanned += 1
        text = tasks.read_text(encoding="utf-8")
        for needle in ("regex_replace('\\$\\{", 'regex_replace("\\$\\{', "regex_search('\\$\\{", "replace('${"):
            assert needle not in text, f"{tasks.name} parses a ${{...}} reference itself"
    assert scanned >= 5  # non-vacuity
