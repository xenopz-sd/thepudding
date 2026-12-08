"""Handoff writer tests (consumer-handoff-artifact S8): HT-94, HT-101, HT-103 to HT-107, HT-135.
The writer is the only code that writes ``consumer-handoff.yml``. Offline, in a temporary directory.
"""
from __future__ import annotations
import json
import logging
import os
import re
import stat
from pathlib import Path
import pytest
import yaml
import consumer_handoff as ch
REPO = Path(__file__).resolve().parents[2]
FACTS = Path(__file__).resolve().parent / "fixtures" / "consumer-facts"
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
NAMES = sorted(p.name[: -len(".facts.json")] for p in FACTS.glob("*.facts.json"))
T0 = "2026-01-01T00:00:00Z"


def doc(name: str, at: str = T0) -> dict:
    return ch.build(json.loads((FACTS / f"{name}.facts.json").read_text(encoding="utf-8")), at)


@pytest.fixture()
def target(tmp_path):
    return tmp_path / "infra" / "projects" / "example" / "consumer-handoff.yml"


def test_file_mode_is_0644_and_never_world_writable(target):  # HT-94
    old = os.umask(0)
    try:
        ch.write_atomic(target, doc("minimal"))
    finally:
        os.umask(old)
    mode = stat.S_IMODE(target.stat().st_mode)
    assert mode == 0o644 and not mode & 0o002
    old = os.umask(0o077)
    try:
        ch.write_atomic(target, doc("minimal"))
    finally:
        os.umask(old)
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_write_is_atomic_when_the_rename_fails(target, monkeypatch):  # HT-103
    ch.write_atomic(target, doc("minimal"))
    before = target.read_bytes()

    def boom(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ch.os, "replace", boom)
    with pytest.raises(ch.HandoffWriteError) as info:
        ch.write_atomic(target, doc("full-dronefleet"))
    assert info.value.reason == "io"
    assert target.read_bytes() == before
    assert sorted(p.name for p in target.parent.iterdir()) == ["consumer-handoff.yml"]


def test_a_failure_while_writing_leaves_no_temp_file(target, monkeypatch):  # HT-103
    ch.write_atomic(target, doc("minimal"))
    before = target.read_bytes()
    monkeypatch.setattr(ch.os, "fsync", lambda _fd: (_ for _ in ()).throw(OSError(5, "Input/output error")))
    with pytest.raises(ch.HandoffWriteError) as info:
        ch.write_atomic(target, doc("sso-spa"))
    assert info.value.reason == "io"
    assert target.read_bytes() == before
    assert [p.name for p in target.parent.iterdir()] == ["consumer-handoff.yml"]


def test_a_schema_violation_writes_nothing(target):  # HT-103
    bad = doc("minimal")
    bad["services"]["password"] = "x"
    with pytest.raises(ch.HandoffWriteError) as info:
        ch.write_atomic(target, bad)
    assert info.value.reason == "schema"
    assert not target.exists() and not target.parent.exists()
    ch.write_atomic(target, doc("minimal"))
    before = target.read_bytes()
    with pytest.raises(ch.HandoffWriteError):
        ch.write_atomic(target, bad)
    assert target.read_bytes() == before


def test_cli_exit_codes_for_schema_and_io(tmp_path, capsys):  # HT-103
    facts = tmp_path / "f.json"
    data = json.loads((FACTS / "minimal.facts.json").read_text(encoding="utf-8"))
    facts.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "out" / "consumer-handoff.yml"
    assert ch.main(["build", "--facts", str(facts), "--out", str(out), "--generated-at", T0]) == 0
    assert ch.main(["validate", str(out)]) == 0
    data["slug"] = "Bad Slug"
    facts.write_text(json.dumps(data), encoding="utf-8")
    assert ch.main(["build", "--facts", str(facts), "--out", str(out), "--generated-at", T0]) == 1
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    data["slug"] = "ok"
    facts.write_text(json.dumps(data), encoding="utf-8")
    assert ch.main(["build", "--facts", str(facts), "--out", str(blocker / "x" / "f.yml"), "--generated-at", T0]) == 2
    assert "handoff_write_failed" in capsys.readouterr().err


def test_a_reader_never_sees_a_partial_file(target, monkeypatch):  # HT-103
    ch.write_atomic(target, doc("minimal"))
    seen = []
    real = ch.os.replace

    def spy(src, dst):
        seen.append(yaml.safe_load(Path(dst).read_text(encoding="utf-8")))  # the old file is whole while the new one waits
        seen.append(Path(src).read_text(encoding="utf-8"))
        return real(src, dst)

    monkeypatch.setattr(ch.os, "replace", spy)
    ch.write_atomic(target, doc("full-dronefleet"))
    assert seen[0]["services"] == {}
    assert yaml.safe_load(seen[1])["services"]  # the temp file was complete before the rename
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["services"]


@pytest.mark.parametrize("name", NAMES)
def test_two_builds_differ_only_in_time_fields(name, target):  # HT-104
    a, b = doc(name, T0), doc(name, "2026-02-02T02:02:02Z")
    assert a["generated_at"] != b["generated_at"]
    a["generated_at"] = b["generated_at"]
    assert a == b
    assert json.dumps(a) == json.dumps(b)
    ch.write_atomic(target, doc(name, T0))
    first = target.read_text(encoding="utf-8")
    ch.write_atomic(target, doc(name, T0))
    assert target.read_text(encoding="utf-8") == first


def test_lists_are_sorted_by_their_stated_key():  # HT-104
    d = doc("full-dronefleet")
    names = [a["name"] for a in d["services"]["sso"]["applications"]]
    assert names == sorted(names)
    assert list(d) == ["schema_version", "generated_at", "slug", "vlan_id", "environment", "platform_domain", "manifest", "result", "services", "platform"]


def test_file_is_replaced_as_a_whole(target):  # HT-105
    ch.write_atomic(target, doc("full-dronefleet"))
    assert "workload:" in target.read_text(encoding="utf-8")
    ch.write_atomic(target, doc("database-only"))
    text = target.read_text(encoding="utf-8")
    assert "workload:" not in text and "sso:" not in text
    assert set(yaml.safe_load(text)["services"]) == {"database"}


def test_header_comment(target):  # HT-106
    ch.write_atomic(target, doc("minimal"))
    lines = target.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("# GENERATED") and "Edits are lost" in lines[0]
    assert lines[1] == "# artefact schema_version: 1"
    match = re.fullmatch(r"# yaml-language-server: \$schema=(.+)", lines[2])
    assert match
    assert (target.parent / match.group(1)).resolve() == ch.SCHEMA_PATH
    assert not lines[3].startswith("#")


def test_the_repo_relative_header_matches_the_examples():  # HT-106
    text = ch.emit_yaml(doc("minimal"))
    example = (EXAMPLES / "minimal.handoff.yml").read_text(encoding="utf-8")
    expected = [line for line in example.splitlines() if line.startswith(("# GENERATED", "# artefact schema_version", "# yaml-language-server"))][:3]
    assert text.splitlines()[1:3] == expected[1:3]
    assert text.splitlines()[0].startswith("# GENERATED") and expected[0].startswith("# GENERATED")


@pytest.mark.parametrize("name", NAMES)
def test_plain_yaml_round_trip(name):  # HT-107
    d = doc(name)
    text = ch.emit_yaml(d)
    assert yaml.safe_load(text) == d
    kinds = {type(e).__name__ for e in yaml.parse(text)}
    assert "AliasEvent" not in kinds
    assert sum(1 for e in yaml.parse(text) if isinstance(e, yaml.DocumentStartEvent)) == 1
    for event in yaml.parse(text):
        if isinstance(event, (yaml.ScalarEvent, yaml.MappingStartEvent, yaml.SequenceStartEvent)):
            assert event.anchor is None
            assert event.tag is None
    assert "&id" not in text and "!!" not in text


def test_strings_that_look_like_other_types_stay_strings():  # HT-107
    d = yaml.safe_load(ch.emit_yaml(doc("workload-expose")))
    cred = d["services"]["secrets"]["credential"]
    assert cred["file_mode"] == "0600"
    assert isinstance(d["generated_at"], str)
    sso = yaml.safe_load(ch.emit_yaml(doc("sso-spa")))["services"]["sso"]
    assert isinstance(sso["org"]["id"], str) and sso["org"]["id"].isdigit()


def test_shared_objects_are_not_turned_into_aliases():  # HT-107
    d = doc("minimal")
    shared = {"host": "10.0.20.12", "port": 443}
    d["platform"]["reverse_proxy"]["ingress"] = shared
    d["platform"]["observability"]["prometheus"] = {"host": "10.0.20.18", "port": 9090, "scope": "internal", "protocol": "http"}
    d["platform"]["observability"]["loki"] = d["platform"]["observability"]["prometheus"]
    text = ch.emit_yaml(d)
    assert "*id" not in text and "&id" not in text


def test_one_info_line_and_no_content(target, caplog):  # HT-135
    with caplog.at_level(logging.INFO, logger="consumer_handoff"):
        ch.write_atomic(target, doc("full-dronefleet"))
    records = [r for r in caplog.records if r.name == "consumer_handoff"]
    assert len(records) == 1 and records[0].levelno == logging.INFO
    message = records[0].getMessage()
    assert str(target) in message and "status=succeeded" in message and "pending=1" in message
    for needle in ("dronefleet-api", "10.0.100", "secret/data", "issuer"):
        assert needle not in message.replace(str(target), "")


def test_no_info_line_when_nothing_is_written(target, caplog):  # HT-135
    bad = doc("minimal")
    bad["extra"] = 1
    with caplog.at_level(logging.INFO, logger="consumer_handoff"), pytest.raises(ch.HandoffWriteError):
        ch.write_atomic(target, bad)
    assert not caplog.records


def test_single_writer():  # HT-101
    """Only consumer_handoff.py writes the file: no other module names the file in a write call."""
    offenders = []
    for path in list((REPO / "scripts").rglob("*.py")) + list((REPO / "ansible").rglob("*.yml")):
        if path.name == "consumer_handoff.py":
            continue
        if "consumer_clean_slate" in path.parts:
            continue  # it REMOVES the file (AP-CS-03); it never writes it
        if path.name == "consumer_apply.py":
            # the launcher writes the file only for exit 4 and 8, through consumer_handoff.write_atomic (the one writer)
            assert "ch.write_atomic(" in path.read_text(encoding="utf-8") and "open(" not in path.read_text(encoding="utf-8").split("_write_preflight_handoff", 1)[1].split("def ", 1)[0]
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "consumer-handoff.yml" in text and re.search(r"(dest|path)\s*[:=].*consumer-handoff\.yml|open\([^)]*consumer-handoff\.yml[^)]*['\"][wa]", text):
            offenders.append(str(path.relative_to(REPO)))
    assert offenders == []
    source = (REPO / "scripts" / "installer" / "consumer_handoff.py").read_text(encoding="utf-8")
    assert source.count("os.replace(") == 1
    for reader in ("consumer_manifest.py", "consumer_closure.py", "consumer_findings.py", "consumer_policy.py"):
        assert "consumer_handoff" not in (REPO / "scripts" / "installer" / reader).read_text(encoding="utf-8")
