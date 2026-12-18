"""The completion marker of a platform service install (AC-11 of platform-address-plan: a failed install left the evidence of a
successful one, so a resume skipped the broken service).

Only the marker ``<service>.installed.json`` beside the generated inventory means "installed". Every service bootstrap writes it as its
last step, on the install path only; the clean-slate removes it with the inventory. Offline: parses the YAML, and runs the role on
localhost against a scratch directory.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
GRAPH = yaml.safe_load((REPO / "scripts/installer/consumer-dependency-graph.yaml").read_text(encoding="utf-8"))
FILE_NODES = [(node, spec) for node, spec in GRAPH["nodes"].items() if (spec.get("evidence") or {}).get("type") == "file"]


def test_every_file_evidence_is_a_generated_inventory():
    assert FILE_NODES
    for node, spec in FILE_NODES:
        assert spec["evidence"]["path"].endswith(".generated.yml"), node


@pytest.mark.parametrize("node, spec", FILE_NODES, ids=[n for n, _ in FILE_NODES])
def test_the_bootstrap_writes_the_marker_as_its_last_step(node, spec):
    plays = yaml.safe_load((REPO / "ansible/playbooks" / spec["install"]["playbook"]).read_text(encoding="utf-8"))
    last = plays[-1]["tasks"][-1]
    assert last["ansible.builtin.import_role"]["name"] == "install_marker", node
    assert last["vars"] == {"install_marker_service": node, "install_marker_inventory": spec["evidence"]["path"]}
    assert last["when"] == "not (clean_slate | default(false) | bool)", "the clean-slate path writes no marker"


def _run_role(tmp_path, *, inventory_exists):
    """Run the role for real on localhost against a scratch repository root."""
    root = tmp_path / "repo"
    (root / "ansible/inventory").mkdir(parents=True)
    if inventory_exists:
        (root / "ansible/inventory/svc-07-secrets-manager.generated.yml").write_text("all: {}\n")
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "vars": {"platform_index": 1}, "tasks": [
        {"ansible.builtin.import_role": {"name": "platform_address"}},
        {"ansible.builtin.import_role": {"name": "install_marker"},
         "vars": {"install_marker_service": "SVC-07", "install_marker_inventory": "ansible/inventory/svc-07-secrets-manager.generated.yml",
                  "install_marker_repo_root": str(root)}}]}]))
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(REPO / "ansible/roles"), "ANSIBLE_NOCOLOR": "1"}
    proc = subprocess.run([str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "-c", "local", str(play)],
                          capture_output=True, text=True, env=env, check=False)
    return proc, root / "ansible/inventory/svc-07-secrets-manager.installed.json"


def test_the_role_writes_the_marker_beside_the_inventory(tmp_path):
    proc, marker = _run_role(tmp_path, inventory_exists=True)
    assert proc.returncode == 0, proc.stdout[-2000:]
    doc = json.loads(marker.read_text(encoding="utf-8"))
    assert doc["service"] == "SVC-07" and doc["platform_index"] == 1 and doc["completed_at"].endswith("Z")
    assert doc["inventory"] == "ansible/inventory/svc-07-secrets-manager.generated.yml"


def test_the_role_writes_no_marker_without_the_inventory(tmp_path):
    proc, marker = _run_role(tmp_path, inventory_exists=False)
    assert proc.returncode != 0 and "install_marker_missing_inventory" in proc.stdout and not marker.exists()


def test_the_inventory_cleanup_removes_the_marker_too():
    tasks = yaml.safe_load((REPO / "ansible/roles/generated_inventory_cleanup/tasks/main.yml").read_text(encoding="utf-8"))
    removals = [t for t in tasks if (t.get("ansible.builtin.file") or {}).get("state") == "absent"]
    assert any(".installed.json" in str(t["loop"]) and ".install-started.json" in str(t["loop"]) for t in removals)


def test_the_marker_is_gitignored():
    assert "ansible/inventory/*.installed.json" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
