"""CLI, output, exit-code and determinism tests for the Consumer_Manifest validator (S1).

Rows: MT-51 (schema and rules in one result), MT-57 (result validates against its schema),
MT-58 (yaml-language-server comment), MT-60 to MT-62, MT-64 to MT-68, MT-69a (determinism),
MT-96 (offline, writes nothing).

Exit code 3 (policy) arrives with slice S3. Offline.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import consumer_manifest as cm
from consumer_findings import RESULT_SCHEMA_PATH

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
CLI = REPO / "scripts" / "installer" / "consumer_manifest.py"
RESULT_SCHEMA = json.loads(RESULT_SCHEMA_PATH.read_text(encoding="utf-8"))


def cli(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = {**os.environ, **(env or {})}
    return subprocess.run(
        [sys.executable, str(CLI), *args], capture_output=True, text=True, env=full_env, cwd=REPO, check=False
    )


def write(tmp_path: Path, text: str, name: str = "m.yml") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


THREE_MISTAKES = (
    "schema_version: 2\n"
    "slug: Bad_Slug\n"
    "database:\n"
    "  tier: gigantic\n"
    "workload:\n"
    "  count: 0\n"
)


def test_structure_and_rules_in_one_result():  # MT-51
    manifest = {
        "schema_version": 2,
        "slug": "example",
        "workload": {"count": "two"},  # structure: type error
        "secrets": {"workload_token_ttl": 20, "workload_token_max_ttl": 10},  # rule: XF-19
    }
    result = cm.validate_document(manifest)
    assert [(f.code, f.path) for f in result.errors] == [
        ("type_mismatch", "/workload/count"),
        ("token_ttl_order", "/secrets/workload_token_ttl"),
    ]


def test_all_errors_reported_in_document_order(tmp_path):  # MT-60
    result = cm.validate_text(THREE_MISTAKES)
    assert [(f.code, f.path) for f in result.errors] == [
        ("pattern_violation", "/slug"),
        ("enum_violation", "/database/tier"),
        ("range_violation", "/workload/count"),
    ]


def test_bad_slug_example_errors_come_in_file_order():  # MT-60
    text = (EXAMPLES / "bad-slug-and-identifiers.invalid.yml").read_text(encoding="utf-8")
    paths = [f.path for f in cm.validate_text(text).errors]
    assert paths == [
        "/slug", "/sso/app_registrations/0/name", "/sso/roles/0", "/object_storage/buckets/0", "/expose/host",
    ]


def test_error_object_shape():  # MT-62
    result = cm.validate_text("schema_version: 2\nslug: example\n'a/b~c': 1\n")
    (finding,) = result.errors
    body = finding.to_dict()
    assert set(body) >= {"code", "severity", "path", "message"}
    assert body["path"] == "/a~1b~0c"  # RFC 6901 escaping of "/" and "~"
    assert body["code"] == "unknown_key" and body["context"]["allowed"][0] == "schema_version"
    assert body["hint"].startswith('remove "a/b~c"')


def test_text_format(tmp_path):  # MT-64
    good = cli("--check", write(tmp_path, "schema_version: 2\nslug: example\n"))
    assert good.returncode == 0
    assert good.stdout.startswith("VALID:") and good.stdout.strip().splitlines()[-1].startswith("VALID:")
    bad = cli("--check", write(tmp_path, THREE_MISTAKES, "bad.yml"))
    assert bad.returncode == 1 and bad.stdout == ""
    lines = bad.stderr.strip().splitlines()
    assert lines[0].startswith("ERROR pattern_violation /slug: ")
    assert lines[-1].startswith("INVALID:")


def test_json_format_is_one_document_and_nothing_else(tmp_path):  # MT-64, MT-65
    for text, rc in (("schema_version: 2\nslug: example\n", 0), (THREE_MISTAKES, 1)):
        proc = cli("--check", write(tmp_path, text), "--format", "json")
        assert proc.returncode == rc
        document = json.loads(proc.stdout)  # the whole of stdout parses as one document
        assert proc.stderr == ""
        assert set(document) >= {"result_schema_version", "valid", "manifest_schema_version", "environment", "errors", "warnings"}
        assert ("effective" in document) == (rc == 0)
        assert not any("time" in k or "date" in k for k in document)


def test_json_result_keys_and_effective_only_when_valid():  # MT-65
    ok = cm.validate_text("schema_version: 2\nslug: example\n").to_dict()
    assert sorted(ok) == ["effective", "environment", "errors", "manifest_schema_version", "result_schema_version", "valid", "warnings"]
    assert ok["effective"] == {"schema_version": 2, "slug": "example"}
    bad = cm.validate_text("schema_version: 2\nslug: A\n").to_dict()
    assert "effective" not in bad and bad["valid"] is False


def test_exit_codes(tmp_path):  # MT-66
    assert cli("--check", write(tmp_path, "slug: example\n")).returncode == 0  # warning only
    assert cli("--check", write(tmp_path, "slug: A\n", "bad.yml")).returncode == 1
    missing = cli("--check", str(tmp_path / "absent.yml"), "--format", "json")
    assert missing.returncode == 2
    assert json.loads(missing.stdout)["errors"][0]["code"] == "file_unreadable"
    usage = cli("--bogus", "--format", "json")
    assert usage.returncode == 2
    assert json.loads(usage.stdout)["errors"][0]["code"] == "usage_error"
    assert cli("--check", write(tmp_path, "slug: example\n"), "--environment", "moon").returncode == 2
    assert cli().returncode == 2


def test_yaml_syntax_error_has_line_and_column():  # MT-67
    result = cm.validate_text("slug: [unclosed\nother: 1\n")
    (finding,) = result.errors
    assert finding.code == "yaml_syntax"
    assert finding.context["line"] >= 1 and finding.context["column"] >= 1
    assert result.exit_code == 1
    (root,) = cm.validate_text("- a\n- b\n").errors
    assert root.code == "not_a_mapping"


def test_empty_document_reports_the_missing_slug():
    assert [(f.code, f.path) for f in cm.validate_text("").errors] == [("required_missing", "/slug")]


def test_no_environment_or_file_content_in_output(tmp_path, monkeypatch):  # MT-68
    monkeypatch.setenv("SENTINEL_SECRET", "env-sentinel-value")
    (tmp_path / "neighbour.txt").write_text("file-sentinel-value")
    long_value = "x" * 5000
    proc = cli("--check", write(tmp_path, f"schema_version: 2\nslug: {long_value}\n"), "--format", "json",
               env={"SENTINEL_SECRET": "env-sentinel-value"})
    assert "env-sentinel-value" not in proc.stdout and "file-sentinel-value" not in proc.stdout
    document = json.loads(proc.stdout)
    for finding in document["errors"]:
        for key in ("message", "hint"):
            assert len(finding.get(key, "")) <= 200
        for value in (finding.get("context") or {}).values():
            if isinstance(value, str):
                assert len(value) <= 200


def test_result_validates_against_result_schema(tmp_path):  # MT-57
    validator = Draft202012Validator(RESULT_SCHEMA)
    Draft202012Validator.check_schema(RESULT_SCHEMA)
    results = [
        cm.validate_text("schema_version: 2\nslug: example\n"),
        cm.validate_text(THREE_MISTAKES),
        cm.validate_text("slug: [bad"),
        cm.validate_text("slug: example\n"),
    ]
    for name in ("duplicate-key.invalid.yml", "unknown-top-level-key.invalid.yml", "minimal.yml"):
        results.append(cm.validate_text((EXAMPLES / name).read_text(encoding="utf-8")))
    for result in results:
        validator.validate(json.loads(json.dumps(result.to_dict(), default=str)))
    extra = json.loads(json.dumps(results[0].to_dict()))
    extra["password"] = "x"
    assert list(validator.iter_errors(extra)), "a value-bearing extra key must be rejected"


def test_every_example_carries_the_schema_comment_and_it_resolves():  # MT-58
    files = sorted(EXAMPLES.glob("*.yml"))
    commented = [f for f in files if f.read_text(encoding="utf-8").startswith("# yaml-language-server: $schema=")]
    assert commented, "the examples must carry the schema comment"
    for path in commented:
        first = path.read_text(encoding="utf-8").splitlines()[0]
        target = (path.parent / first.split("$schema=", 1)[1].strip()).resolve()
        assert target == cm.SCHEMA_PATH.resolve(), f"{path.name} points at {target}"
    # The validator ignores the comment: a commented example validates.
    assert cm.validate_text((EXAMPLES / "minimal.yml").read_text(encoding="utf-8")).valid


@pytest.mark.parametrize("name", ["minimal.yml", "duplicate-key.invalid.yml", "bad-slug-and-identifiers.invalid.yml"])
def test_output_is_byte_identical_across_hash_seeds(name):  # MT-69a
    outputs = {
        cli("--check", str(EXAMPLES / name), "--format", "json", env={"PYTHONHASHSEED": seed}).stdout
        for seed in ("0", "1", "random")
    }
    assert len(outputs) == 1


def test_validation_is_offline_and_writes_nothing(tmp_path, monkeypatch):  # MT-96
    import socket

    def refuse(*_a, **_k):
        raise AssertionError("the validator must not open a network socket")

    monkeypatch.setattr(socket, "socket", refuse)
    work = tmp_path / "work"
    work.mkdir()
    manifest = work / "m.yml"
    manifest.write_text((EXAMPLES / "full-dronefleet.yml").read_text(encoding="utf-8"), encoding="utf-8")
    before = sorted(p.name for p in work.rglob("*"))
    work.chmod(0o555)
    try:
        assert cm.main(["--check", str(manifest), "--format", "json"]) == 0
    finally:
        work.chmod(0o755)
    assert sorted(p.name for p in work.rglob("*")) == before


def test_validation_time_guard():  # MT-98 (the sibling-scan variant arrives with the policy slice)
    import time

    text = (EXAMPLES / "full-dronefleet.yml").read_text(encoding="utf-8")
    start = time.monotonic()
    for _ in range(20):
        assert cm.validate_text(text).valid
    assert (time.monotonic() - start) / 20 < 10  # hang guard at five times the 2 s target (TM-2)
