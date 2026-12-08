"""Reader contract tests (consumer-handoff-artifact S8): HT-131.
The reader snippet in docs/AI-MANIFEST-AUTHORING.md is extracted and run against the goldens and
mutated copies. A reader that follows the stated rules must keep working when the producer adds keys.
"""
from __future__ import annotations
import copy
import re
from pathlib import Path
import pytest
import yaml
REPO = Path(__file__).resolve().parents[2]
GUIDE = REPO / "docs" / "AI-MANIFEST-AUTHORING.md"
REFERENCE = REPO / "docs" / "CONSUMER-HANDOFF-REFERENCE.md"
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
GOLDENS = sorted(EXAMPLES.glob("*.handoff.yml"))


def reader_module() -> dict:
    text = GUIDE.read_text(encoding="utf-8")
    after = text.split("A reader that follows these rules", 1)[1]
    match = re.search(r"<!-- doctest: (\w[\w-]*) -->\n```python\n(.*?)```", after, flags=re.S)
    assert match, "the reader snippet is missing"
    assert match.group(1) == "offline", "the reader snippet must be an offline doctest (it is run here)"
    namespace: dict = {}
    exec(compile(match.group(2), "AI-MANIFEST-AUTHORING.md:reader", "exec"), namespace)
    return namespace


@pytest.fixture(scope="module")
def reader():
    return reader_module()


def write(tmp_path, document) -> str:
    path = tmp_path / "consumer-handoff.yml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return str(path)


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", GOLDENS, ids=lambda p: p.name)
def test_the_reader_reads_every_golden(reader, path, tmp_path):
    d = reader["load_handoff"](str(path))
    assert d["schema_version"] == 1
    reader["problems"](d)
    reader["app_environment"](d)


def test_a_newer_schema_version_stops_the_reader(reader, tmp_path):  # HO-STB-06
    d = load(EXAMPLES / "minimal.handoff.yml")
    d["schema_version"] = 2
    with pytest.raises(reader["HandoffError"], match="newer"):
        reader["load_handoff"](write(tmp_path, d))


@pytest.mark.parametrize("bad", [None, "1", True, 1.5])
def test_a_missing_or_wrong_typed_version_stops_the_reader(reader, tmp_path, bad):  # HO-STB-06
    d = load(EXAMPLES / "minimal.handoff.yml")
    d["schema_version"] = bad
    with pytest.raises(reader["HandoffError"]):
        reader["load_handoff"](write(tmp_path, d))


def test_unknown_keys_are_ignored(reader, tmp_path):  # HO-STB-02
    d = load(EXAMPLES / "full-dronefleet.handoff.yml")
    d["added_later"] = {"x": 1}
    d["services"]["database"]["added_later"] = [1, 2]
    d["services"]["secrets"]["credential"]["added_later"] = "y"
    loaded = reader["load_handoff"](write(tmp_path, d))
    assert reader["problems"](loaded) == []
    refs, public = reader["app_environment"](loaded)
    assert refs and public


def test_key_order_does_not_matter(reader, tmp_path):  # HO-STB-05
    d = load(EXAMPLES / "full-dronefleet.handoff.yml")
    reordered = {k: d[k] for k in reversed(list(d))}
    reordered["services"] = {k: reordered["services"][k] for k in reversed(list(reordered["services"]))}
    a = reader["app_environment"](reader["load_handoff"](write(tmp_path, d)))
    b = reader["app_environment"](reader["load_handoff"](write(tmp_path, reordered)))
    assert a == b


def test_message_text_is_not_relied_on(reader, tmp_path):  # HO-STB-05
    d = load(EXAMPLES / "full-dronefleet.handoff.yml")
    d["services"]["database"]["notes"] = [{"id": "db_credential_not_rotated", "text": "reworded"}]
    assert reader["problems"](reader["load_handoff"](write(tmp_path, d))) == []
    err = {"code": "brand_new_code", "message": "whatever", "retryable": True, "remedy": {"kind": "retry", "command": "<apply-command> apply"}}
    assert reader["next_step"](err) == ("retry", "<apply-command> apply")
    err["message"] = "completely different"
    assert reader["next_step"](err) == ("retry", "<apply-command> apply")


def test_an_unknown_error_code_is_decided_by_retryable_and_remedy(reader):  # HO-STB-04
    def err(kind, retryable, command="c"):
        return {"code": "future_code", "message": "m", "retryable": retryable, "remedy": {"kind": kind, "command": command}}

    assert reader["next_step"](err("install", False)) == ("report_to_operator", "c")
    assert reader["next_step"](err("operator", True, None)) == ("report_to_operator", None)
    assert reader["next_step"](err("retry", True)) == ("retry", "c")
    assert reader["next_step"](err("retry", False))[0] == "stop_and_report"
    assert reader["next_step"](err("none", False, None))[0] == "stop_and_report"


def test_problems_lists_failed_sections_in_canonical_order(reader, tmp_path):  # HO-STB-04
    d = load(EXAMPLES / "full-dronefleet.handoff.yml")
    failure = {"status": "failed", "error": {"code": "provision_failed", "message": "m", "retryable": True, "remedy": {"kind": "retry", "command": "c"}}}
    d = copy.deepcopy(d)
    d["services"]["workload"] = copy.deepcopy(failure)
    d["services"]["database"] = copy.deepcopy(failure)
    d["result"]["errors"] = [{"code": "handoff_write_failed", "message": "m", "retryable": True, "remedy": {"kind": "none", "command": None}}]
    found = reader["problems"](reader["load_handoff"](write(tmp_path, d)))
    assert [name for name, _ in found] == ["result", "database", "workload"]


def test_staleness_uses_the_manifest_hash(reader, tmp_path):
    manifest = tmp_path / "consumer-manifest.yml"
    manifest.write_text("schema_version: 2\n", encoding="utf-8")
    import hashlib

    d = load(EXAMPLES / "minimal.handoff.yml")
    d["manifest"]["sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    assert reader["is_stale"](d, str(manifest)) is False
    manifest.write_text("schema_version: 2\n# changed\n", encoding="utf-8")
    assert reader["is_stale"](d, str(manifest)) is True


def test_the_reference_lists_what_a_consumer_may_and_may_not_rely_on():  # HO-STB-04, HO-STB-05
    text = REFERENCE.read_text(encoding="utf-8")
    assert "rely" in text.lower()
    for needle in ("key order", "comments", "time-derived"):
        assert needle in text.lower() or needle.replace(" ", "-") in text.lower(), needle
