"""Handoff parity tests (consumer-handoff-artifact S7): HT-52, HT-93, HT-121, HT-127.
The handoff documents things other components own (the deployer defaults, the ready-check catalogue).
These tests fail when the two sides drift. Offline.
"""
from __future__ import annotations
import re
from pathlib import Path
import yaml
import consumer_handoff as ch
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
REFERENCE = REPO / "docs" / "CONSUMER-HANDOFF-REFERENCE.md"
DEPLOYER_DEFAULTS = REPO / "ansible" / "roles" / "hello_workload_deploy" / "defaults" / "main.yml"
GOLDENS = sorted(EXAMPLES.glob("*.handoff.yml"))


def doc(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def reference_check_ids() -> set[str]:
    text = REFERENCE.read_text(encoding="utf-8")
    block = text.split("### Ready checks", 1)[1].split("###", 1)[0]
    return set(re.findall(r"^\| `([a-z_]+)` \|", block, flags=re.M))


def test_ready_check_ids_match_the_apply_catalogue():  # HT-52
    catalogue = reference_check_ids()
    assert {"ssh_reachable", "container_runtime", "ca_trust", "credential_staged", "openbao_reachable_from_guest", "agent_rendered", "route_registered"} == catalogue
    used = set()
    for path in GOLDENS:
        for section in doc(path)["services"].values():
            for check in section.get("ready_checks", []):
                used.add(check["id"])
    assert used and used <= catalogue


def test_credential_paths_equal_deployer_defaults():  # HT-121
    defaults = yaml.safe_load(DEPLOYER_DEFAULTS.read_text(encoding="utf-8"))
    role_tpl = defaults["hello_workload_role_id_dest_path"]
    secret_tpl = defaults["hello_workload_secret_id_dest_path"]
    for name in ("workload-expose", "api-and-secrets", "full-dronefleet"):
        d = doc(EXAMPLES / f"{name}.handoff.yml")
        cred = d["services"]["secrets"]["credential"]
        if not cred.get("staged"):
            continue
        slug = d["slug"]
        assert cred["role_id_file"] == role_tpl.replace("{{ project_slug }}", slug).replace("-workload-role-id", "-workload-role-id")
        assert cred["secret_id_file"] == secret_tpl.replace("{{ project_slug }}", slug)


def test_platform_entries_always_present():  # HT-127
    for path in GOLDENS:
        d = doc(path)
        assert list(d["platform"]) == list(ch.PLATFORM_ORDER), path.name
        for entry in d["platform"].values():
            assert entry["availability"] in ("available", "unavailable", "not_applicable")


def test_reference_classifies_the_file_as_internal():  # HT-93
    text = REFERENCE.read_text(encoding="utf-8")
    assert "Internal" in text
    assert re.search(r"do not publish|not (be )?publish", text, flags=re.I)
