"""Handoff example tests (consumer-handoff-artifact S8): HT-109 and the reference coverage check.
Every example uses placeholders only: no real host, no address outside the documented platform ranges,
nothing shaped like a token or key.
"""
from __future__ import annotations
import ipaddress
import re
from pathlib import Path
import pytest
import yaml
import consumer_handoff as ch
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
DESIGN = REPO / ".kiro" / "specs" / "consumer-handoff-artifact" / "design.md"
REFERENCE = REPO / "docs" / "CONSUMER-HANDOFF-REFERENCE.md"
GOLDENS = sorted(EXAMPLES.glob("*.handoff.yml"))


def design_example() -> dict:
    blocks = re.findall(r"```yaml\n(.*?)```", DESIGN.read_text(encoding="utf-8"), flags=re.S)
    docs = [yaml.safe_load(b) for b in blocks]
    full = [d for d in docs if isinstance(d, dict) and "schema_version" in d]
    assert len(full) == 1
    return full[0]


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield str(k)
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)


URLISH = re.compile(r"https?://([^/\s:]+)")
IPV4 = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
PUBLIC_NAME = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|dev|cloud|de|nl|eu|app|local|lan|internal)\b")
TOKEN = re.compile(r"eyJ[A-Za-z0-9_-]{10,}|hvs\.[A-Za-z0-9]{10,}|\bs\.[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{12,}|-----BEGIN|[A-Za-z0-9+_=-]{40,}")
PLATFORM_NET = ipaddress.ip_network("10.0.0.0/16")
ALLOWED_SUFFIXES = (".example.test", ".test")


def scan(document: dict) -> list[str]:
    """What looks real: an address outside the platform range, a host outside example.test, a token."""
    problems = []
    for text in strings(document):
        for ip in IPV4.findall(text):
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if addr not in PLATFORM_NET:
                problems.append(f"address {ip}")
        for host in URLISH.findall(text):
            if not host.endswith(ALLOWED_SUFFIXES) and host != "localhost" and not IPV4.fullmatch(host):
                problems.append(f"host {host}")
        for name in PUBLIC_NAME.findall(text):
            if not name.endswith(ALLOWED_SUFFIXES):
                problems.append(f"name {name}")
        if TOKEN.search(text) and not re.fullmatch(r"0{40,}", text):
            problems.append(f"token-like {text[:30]}")
    return problems


@pytest.mark.parametrize("path", GOLDENS, ids=lambda p: p.name)
def test_examples_validate_and_use_placeholders(path):  # HT-109
    d = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert ch.validate(d) == []
    assert scan(d) == []
    assert d["platform_domain"].endswith("example.test")


def test_the_design_example_validates_and_uses_placeholders():  # HT-109
    d = design_example()
    assert ch.validate(d) == []
    assert scan(d) == []


def test_the_scan_catches_what_it_is_meant_to_catch():  # HT-109
    assert scan({"a": "https://real.company.com/x"})
    assert scan({"a": "192.168.1.5"})
    assert scan({"a": "eyJhbGciOiJIUzI1NiJ9.abcdefghijk"})
    assert scan({"a": "hvs.CAESIJabcdefghijklmnop"})
    assert scan({"a": "A" * 44})
    assert scan({"a": "10.0.100.11", "b": "https://auth.platform.example.test"}) == []


def test_installer_runbook_copies_are_placeholders_only():  # HT-109
    for runbook in REPO.rglob("INSTALL-RUNBOOK*.md"):
        text = runbook.read_text(encoding="utf-8")
        if "consumer-handoff" not in text:
            continue
        for block in re.findall(r"```yaml\n(.*?)```", text, flags=re.S):
            try:
                d = yaml.safe_load(block)
            except yaml.YAMLError:
                continue
            if isinstance(d, dict) and "schema_version" in d and "services" in d:
                assert ch.validate(d) == [] and scan(d) == [], runbook


def schema_property_names() -> set[str]:
    names: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.get("properties", {}).items():
                names.add(key)
                walk(value)
            for key, value in node.items():
                if key != "properties":
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(ch.load_schema())
    return names


def test_the_reference_names_every_schema_property():  # HT-109 (reference coverage)
    text = REFERENCE.read_text(encoding="utf-8")
    missing = sorted(n for n in schema_property_names() if f"`{n}`" not in text and f".{n}`" not in text and f"{n}`" not in text and f"`{n}" not in text)
    assert missing == []


def test_the_reference_check_points_at_the_real_schema():  # HT-109
    text = REFERENCE.read_text(encoding="utf-8")
    assert 'SCHEMA = "scripts/installer/consumer-handoff.schema.json"' in text
    assert "schema.draft" not in text
    assert "to be created" not in text.split("## ", 2)[0]
