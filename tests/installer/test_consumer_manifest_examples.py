"""Example-driven tests: the examples are the golden files (manifest-v2-contract S1).

Rows: MT-100 (valid examples validate), MT-108, MT-109, MT-117 (invalid examples), MT-118 (each
invalid example's findings equal its ``.errors.yml`` on code, severity, path and listed context),
MT-119 (placeholders only, every file indexed).

Examples are enabled per slice. ``INVALID_ENABLED`` and ``VALID_SKIPPED`` grow as the slice that
makes an example pass lands (implementation-plan.md). The golden effective manifests (MT-17) arrive
with slice S2. Offline.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

import consumer_manifest as cm
import consumer_policy as cp

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"

#: Invalid examples whose expected findings the current slice produces exactly.
PLATFORM_DOMAIN = "platform.example.test"
POLICY = cp.load_policy(cp.DEFAULT_POLICY_PATH)
#: The environment each valid example is meant for (the others are valid in prod, the strictest).
ENVIRONMENT = {"dev-flags": "dev"}

INVALID_ENABLED = {
    "duplicate-key",                  # S1
    "unknown-top-level-key",          # S1
    "bad-slug-and-identifiers",       # S1
    "expose-without-workload",        # S2
    "undefined-substitution-variable",  # S2
    "reserved-host",                  # S3
    "host-collision-with-other-project",  # S3
    "quota-exceeded",                 # S3
    "dev-flag-denied-in-prod-policy",  # S3
}
#: Valid examples that need a later slice to validate cleanly (none: all structurally valid in S1).
VALID_SKIPPED: set[str] = set()


def projects_dir(name: str, tmp_path: Path) -> Path:
    """The projects directory an invalid example's `.errors.yml` invocation names."""
    declared = yaml.safe_load((EXAMPLES / f"{name}.errors.yml").read_text(encoding="utf-8")).get("invocation", {}).get("projects_dir", "")
    if declared.startswith("projects-state/"):
        return EXAMPLES / declared
    empty = tmp_path / "empty"
    empty.mkdir(exist_ok=True)
    return empty


def expected_environment(name: str) -> str:
    return yaml.safe_load((EXAMPLES / f"{name}.errors.yml").read_text(encoding="utf-8")).get("invocation", {}).get("environment", "prod")


def expected_domain(name: str) -> str | None:
    invocation = yaml.safe_load((EXAMPLES / f"{name}.errors.yml").read_text(encoding="utf-8")).get("invocation", {})
    return invocation.get("platform_domain")


def valid_names() -> list[str]:
    names = {p.name.removesuffix(".yml") for p in EXAMPLES.glob("*.yml")}
    names = {n for n in names if not n.endswith((".invalid", ".errors", ".handoff"))}
    return sorted(names - VALID_SKIPPED)


@pytest.mark.parametrize("name", valid_names())
def test_valid_example(name, tmp_path):  # MT-100
    text = (EXAMPLES / f"{name}.yml").read_text(encoding="utf-8")
    result = cm.validate_text(
        text, environment=ENVIRONMENT.get(name, "prod"), platform_domain=PLATFORM_DOMAIN,
        policy=POLICY, projects_dir=tmp_path,
    )
    assert result.valid, [f.to_dict() for f in result.errors]
    assert result.warnings == ()
    assert result.exit_code == 0


GOLDEN = REPO / "tests" / "installer" / "fixtures" / "consumer-effective"


@pytest.mark.parametrize("name", valid_names())
def test_effective_manifest_matches_golden(name):  # MT-17
    result = cm.validate_text((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"), platform_domain=PLATFORM_DOMAIN)
    golden = yaml.safe_load((GOLDEN / f"{name}.effective.yml").read_text(encoding="utf-8"))
    assert result.effective == golden
    assert "${" not in str(result.effective)  # MT-36: the effective manifest carries resolved strings


def test_every_valid_example_has_a_golden_file():
    assert {p.name.removesuffix(".effective.yml") for p in GOLDEN.glob("*.effective.yml")} == set(valid_names())


def test_effective_is_absent_when_invalid():
    result = cm.validate_text((EXAMPLES / "expose-without-workload.invalid.yml").read_text(encoding="utf-8"))
    assert result.effective is None and "effective" not in result.to_dict()


def test_minimal_manifest_is_exact():  # MT-16
    result = cm.validate_text((EXAMPLES / "minimal.yml").read_text(encoding="utf-8"))
    assert result.valid and result.warnings == ()
    assert result.effective == {"schema_version": 2, "slug": "example-minimal"}  # no block, no default
    for form in ("database: {}", "secrets: {}", "workload: {enabled: true}\nsecrets: {}", "object_storage: {buckets: [data]}"):
        assert cm.validate_text("schema_version: 2\nslug: example\n" + form + "\n").valid, form
    v1 = cm.validate_text("slug: example\n")
    assert v1.valid and [w.code for w in v1.warnings] == ["schema_version_missing"]


@pytest.mark.parametrize("name", sorted(INVALID_ENABLED))
def test_invalid_example(name, tmp_path):  # MT-108, MT-109, MT-117, MT-118
    expected = yaml.safe_load((EXAMPLES / f"{name}.errors.yml").read_text(encoding="utf-8"))["expected"]
    result = cm.validate_text(
        (EXAMPLES / f"{name}.invalid.yml").read_text(encoding="utf-8"),
        environment=expected_environment(name),
        platform_domain=expected_domain(name),
        policy=POLICY,
        projects_dir=projects_dir(name, tmp_path),
    )
    assert result.exit_code == expected["exit_code"]
    got = [(f.code, f.severity, f.path) for f in result.errors]
    want = [(e["code"], e["severity"], e["path"]) for e in expected["errors"]]
    assert got == want
    for finding, wanted in zip(result.errors, expected["errors"]):
        for key, value in (wanted.get("context") or {}).items():
            assert (finding.context or {}).get(key) == value, (name, finding.path, key)
    assert [(f.code, f.path) for f in result.warnings] == [(w["code"], w["path"]) for w in expected.get("warnings", [])]


def test_every_invalid_example_is_enabled():
    """Every invalid example is enabled (nothing waits for a later slice)."""
    on_disk = {p.name.removesuffix(".invalid.yml") for p in EXAMPLES.glob("*.invalid.yml")}
    assert on_disk == INVALID_ENABLED  # MT-55: all 18 examples are enabled from slice S3 on


def test_the_dev_flags_example_is_denied_in_prod_and_valid_in_dev(tmp_path):  # MT-107, MT-115
    text = (EXAMPLES / "dev-flags.yml").read_text(encoding="utf-8")
    kwargs = {"platform_domain": PLATFORM_DOMAIN, "policy": POLICY, "projects_dir": tmp_path}
    assert cm.validate_text(text, environment="dev", **kwargs).valid
    for env in ("ci", "acc", "prod"):
        denied = cm.validate_text(text, environment=env, **kwargs)
        assert [f.code for f in denied.errors] == ["dev_flag_denied", "dev_flag_denied"] and denied.exit_code == 3


def test_a_missing_platform_service_manifest_is_a_valid_manifest(tmp_path):  # MT-116
    text = (EXAMPLES / "missing-platform-service.yml").read_text(encoding="utf-8")
    result = cm.validate_text(text, platform_domain=PLATFORM_DOMAIN, policy=POLICY, projects_dir=tmp_path)
    assert result.valid and result.exit_code == 0


# --- MT-119: placeholders only, everything indexed -------------------------

HOST_RE = re.compile(r"https?://([^/\s\"'<>]+)")
TOKEN_RE = re.compile(r"hvs\.[A-Za-z0-9]{10,}|s\.[A-Za-z0-9]{24}|glpat-|ghp_|AKIA[0-9A-Z]{12}|-----BEGIN [A-Z ]*KEY-----")


def _example_files() -> list[Path]:
    return sorted(p for p in EXAMPLES.rglob("*") if p.is_file() and p.name != "README.md")


def test_examples_use_placeholders_and_are_indexed():  # MT-119
    readme = (EXAMPLES / "README.md").read_text(encoding="utf-8")
    for path in _example_files():
        text = path.read_text(encoding="utf-8")
        assert not TOKEN_RE.search(text), f"{path.name}: token-shaped string"
        for host in HOST_RE.findall(text):
            host = host.split(":")[0]
            ok = (
                host in ("localhost", "127.0.0.1", "[::1]")
                or "${" in host
                or host == "example.test"
                or host.endswith(".example.test")
                or "example-" in host                 # proj-example-<name>, example-<slug>
                or host.endswith(".")                 # "<label>.<platform-domain placeholder>"
                or host.endswith("example.org")
            )
            assert ok, f"{path.name}: real-looking host {host!r}"
        stem = re.sub(r"\.(invalid|errors|handoff)$", "", path.name.removesuffix(".yml"))
        if path.parent == EXAMPLES:
            assert stem in readme, f"{path.name} is not indexed in the README"
    for invalid in EXAMPLES.glob("*.invalid.yml"):
        assert invalid.with_name(invalid.name.replace(".invalid.yml", ".errors.yml")).exists()
