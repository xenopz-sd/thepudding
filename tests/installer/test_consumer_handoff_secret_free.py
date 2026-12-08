"""Handoff secret-freedom tests (consumer-handoff-artifact S7): HT-90, HT-91, HT-92, HT-96, HT-128.
The builder takes facts of names, paths, ids, endpoints, booleans and timestamps. A secret that reaches
a facts field by mistake must not reach the file: the closed schema rejects the key, the pattern rejects
the value. Offline; Hypothesis generates the hostile strings.
"""
from __future__ import annotations
import copy
import json
import re
from pathlib import Path
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
import consumer_handoff as ch
FACTS = Path(__file__).resolve().parent / "fixtures" / "consumer-facts"
NAMES = sorted(p.name[: -len(".facts.json")] for p in FACTS.glob("*.facts.json"))
T0 = "2026-01-01T00:00:00Z"
SENTINEL = "SENTINEL-s3cr3t-9f2a7c41"
SOFT = settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


def facts(name: str) -> dict:
    return json.loads((FACTS / f"{name}.facts.json").read_text(encoding="utf-8"))


def containers(node, path=()):
    """Every dict in the facts, with its path, so a test can add a key anywhere."""
    if isinstance(node, dict):
        yield path, node
        for k, v in node.items():
            yield from containers(v, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from containers(v, path + (i,))


@pytest.mark.parametrize("name", NAMES)
def test_sentinel_secrets_never_reach_the_output(name):  # HT-90
    base = facts(name)
    sites = [p for p, _ in containers(base)]
    assert sites
    for site in sites:
        f = copy.deepcopy(base)
        node = f
        for part in site:
            node = node[part]
        node["secret_id"] = SENTINEL
        try:
            doc = ch.build(f, T0)
        except ch.HandoffError:
            continue
        problems = ch.validate(doc)
        assert problems or SENTINEL not in json.dumps(doc), site


@given(value=st.text(min_size=1, max_size=300))
@SOFT
def test_warning_message_is_length_bounded(value):  # HT-91
    """Only the length of a warning message is checked by the schema; the roles write fixed texts."""
    f = facts("workload-expose")
    f["blocks"]["workload"]["warnings"] = [{"code": "fact_unavailable", "path": "/access/ssh/user", "message": value}]
    assert bool(ch.validate(ch.build(f, T0))) == (len(value) > 200)


@given(value=st.text(max_size=400))
@SOFT
def test_free_text_is_bounded_and_templated(value):  # HT-91
    f = facts("workload-expose")
    err = {"code": "provision_failed", "message": value, "retryable": True, "remedy": {"kind": "none", "command": None, "description": value}, "context": {"step": value}}
    f["blocks"]["workload"]["error"] = err
    f["blocks"]["workload"]["changes"] = []
    problems = ch.validate(ch.build(f, T0))
    if len(value) > 200:
        assert problems
    if "$" in value or "`" in value:
        assert problems, repr(value)


def test_known_hostile_context_values_are_rejected():  # HT-91
    for hostile in ("${SECRET}", "`id`", 'a"b', "x\ny", "a" * 201):
        f = facts("workload-expose")
        f["blocks"]["workload"]["error"] = {"code": "provision_failed", "message": "m", "retryable": True,
                                            "remedy": {"kind": "none", "command": None, "description": "d"}, "context": {"step": hostile}}
        f["blocks"]["workload"]["changes"] = []
        assert ch.validate(ch.build(f, T0)), hostile


def test_remedy_command_cannot_carry_a_shell_expansion():  # HT-91
    for hostile in ("echo $(id)", "run `id`", "a; b", "a | b", "a && b", "tok=$TOKEN"):
        f = facts("workload-expose")
        f["blocks"]["workload"]["error"] = {"code": "provision_failed", "message": "m", "retryable": True,
                                            "remedy": {"kind": "retry", "command": hostile, "description": "d"}, "context": {}}
        f["blocks"]["workload"]["changes"] = []
        assert ch.validate(ch.build(f, T0)), hostile


def test_role_id_value_is_never_written():  # HT-92
    f = facts("full-dronefleet")
    cred = f["blocks"]["secrets"]["data"]["credential"]
    assert "role_id" not in cred and cred["role_id_file"].startswith("/etc/openbao-workload/")
    uuid = "6a1f0c52-8d3e-4b7a-9c10-2f4e5d6a7b8c"
    cred["role_id"] = uuid
    doc = ch.build(f, T0)
    assert ch.validate(doc)
    cred.pop("role_id")
    cred["consumer"] = uuid
    assert uuid not in json.dumps(ch.build(f, T0)) or ch.validate(ch.build(f, T0))


FORBIDDEN_FACT_KEYS = re.compile(r"(password|secret_id|secret_id_value|token_value|token|client_secret|private_key|access_key|secret_access_key|role_id)", re.I)


@pytest.mark.parametrize("name", NAMES)
def test_builder_receives_no_secret_input(name):  # HT-96
    """No facts key can hold a secret value: key names are names, paths or ids, and values are scalars."""
    for path, node in containers(facts(name)):
        for key, value in node.items():
            # `token` and `secret_id` are objects of TTLs; a string under such a key would be a value.
            assert not (FORBIDDEN_FACT_KEYS.fullmatch(key) and isinstance(value, str)), (name, path, key)
            if isinstance(value, str):
                assert len(value) <= 300, (name, path, key)
                assert "BEGIN " not in value and "eyJ" not in value[:3], (name, path, key)


def test_builder_holds_no_literal_platform_address():  # HT-128
    source = (Path(__file__).resolve().parents[2] / "scripts" / "installer" / "consumer_handoff.py").read_text(encoding="utf-8")
    assert not re.search(r"\b10\.\d+\.\d+\.\d+\b", source)
    assert "platform.example.test" not in source
