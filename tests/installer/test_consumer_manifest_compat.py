"""Compatibility tests for the Consumer_Manifest validator (manifest-v2-contract S1).

Rows: MT-06 (dronefleet stays valid as v1 and v2), MT-69 (preflight still calls `--check` and
asserts rc 0; since S4 it asks for `--format json`), MT-97 (importable without Ansible, wrapper signature and exception).

Rows MT-05 (every "all versions" rule applies without schema_version) and MT-07 (every new
rejection is in CHANGELOG.md) land with slice S3, when the last rejecting rule exists. Offline.
"""
from __future__ import annotations

import inspect
import subprocess
import sys
from pathlib import Path

import yaml

import consumer_manifest as cm

REPO = Path(__file__).resolve().parents[2]
DRONEFLEET = REPO / "infra" / "projects" / "dronefleet" / "consumer-manifest.yml"
PREFLIGHT = REPO / "ansible" / "roles" / "consumer_preflight" / "tasks" / "main.yml"


def test_dronefleet_valid_as_v1_and_v2(tmp_path):  # MT-06
    text = DRONEFLEET.read_text(encoding="utf-8")
    before = text
    v1 = cm.validate_text(text)
    assert v1.valid
    assert [w.code for w in v1.warnings] == ["schema_version_missing"]
    v2_path = tmp_path / "dronefleet-v2.yml"
    v2_path.write_text("schema_version: 2\n" + text, encoding="utf-8")
    v2 = cm.validate_text(v2_path.read_text(encoding="utf-8"))
    assert v2.valid and v2.warnings == ()
    assert DRONEFLEET.read_text(encoding="utf-8") == before  # the real file is read-only in the test


def test_preflight_still_calls_check_and_asserts_rc_zero():  # MT-69
    tasks = yaml.safe_load(PREFLIGHT.read_text(encoding="utf-8"))
    validate = next(t for t in tasks if "consumer_manifest_helper" in str(t) and "--check" in str(t))
    argv = validate["ansible.builtin.command"]["argv"]
    # manifest-v2-contract S4 (AP-IN-02): preflight now asks for the JSON result, which carries the
    # effective manifest, and still asserts rc == 0 (was: the default text format).
    assert "--check" in argv and argv[argv.index("--format") + 1] == "json"
    asserts = [t for t in tasks if "consumer_manifest_check.rc == 0" in str(t.get("ansible.builtin.assert", ""))]
    assert asserts, "preflight must still assert rc == 0"
    # Preflight calls the CLI through `command`, not the in-process wrapper.
    assert "validate_manifest" not in PREFLIGHT.read_text(encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "installer" / "consumer_manifest.py"), "--check", str(DRONEFLEET)],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0 and proc.stdout.startswith("VALID:")


def test_importable_without_ansible_and_wrapper_signature():  # MT-97
    code = (
        "import sys; sys.modules['ansible'] = None; "
        f"sys.path.insert(0, {str(REPO / 'scripts' / 'installer')!r}); "
        "import consumer_manifest as m; "
        "print(m.validate_manifest({'slug': 'a'})['slug'])"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "a"
    assert str(inspect.signature(cm.validate_manifest)) == "(manifest: 'object') -> 'dict[str, Any]'"
    assert issubclass(cm.ManifestValidationError, ValueError)
    manifest = {"slug": "Bad"}
    try:
        cm.validate_manifest(manifest)
    except cm.ManifestValidationError as exc:
        assert "slug" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ManifestValidationError")


# --- S3: MT-05 and MT-07 -------------------------------------------------------------

import re  # noqa: E402

import consumer_policy as cp  # noqa: E402

EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
CHANGELOG = REPO / "CHANGELOG.md"
REQUIREMENTS = REPO / ".kiro" / "specs" / "manifest-v2-contract" / "requirements.md"


def test_all_version_rules_apply_without_schema_version(tmp_path):  # MT-05
    policy = cp.load_policy(cp.DEFAULT_POLICY_PATH)
    cases = {
        "expose-without-workload": "expose_requires_workload",
        "reserved-host": "reserved_name",
        "quota-exceeded": "quota_exceeded",
        "dev-flag-denied-in-prod-policy": "dev_flag_denied",
    }
    for name, code in cases.items():
        text = (EXAMPLES / f"{name}.invalid.yml").read_text(encoding="utf-8")
        stripped = "\n".join(l for l in text.splitlines() if not l.startswith("schema_version:"))
        with_line = cm.validate_text(text, platform_domain="platform.example.test", policy=policy, projects_dir=tmp_path)
        without = cm.validate_text(stripped, platform_domain="platform.example.test", policy=policy, projects_dir=tmp_path)
        assert code in {f.code for f in with_line.errors}, name
        assert code in {f.code for f in without.errors}, f"{name}: omitting schema_version must not skip {code}"


def test_changelog_lists_each_new_rejection():  # MT-07
    text = REQUIREMENTS.read_text(encoding="utf-8")
    table = text.split("### 5. Cross-field rules", 1)[1].split("### 6.", 1)[0]
    codes: set[str] = set()
    for row in table.splitlines():
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        if len(cells) != 5 or not cells[0].startswith("XF-"):
            continue
        status, code_cell, applies = cells[2].lower(), cells[3], cells[4].lower()
        if applies == "all versions" and re.search(r"missing|\bnew\b|documented only", status):
            codes |= set(re.findall(r"`([a-z_]+)`", code_cell))
    codes |= {"reserved_name", "host_collision", "redirect_host_collision", "quota_exceeded", "dev_flag_denied", "policy_unavailable"}
    # The release that introduced the rules (0.19.0), or Unreleased while it is not cut.
    section = CHANGELOG.read_text(encoding="utf-8").split("## [Unreleased]", 1)[1].split("\n## [0.18.0]", 1)[0]
    missing = sorted(c for c in codes if f"`{c}`" not in section)
    assert not missing, f"CHANGELOG.md (Unreleased or 0.19.0) does not list: {missing}"
    assert len(codes) >= 12  # non-vacuity
