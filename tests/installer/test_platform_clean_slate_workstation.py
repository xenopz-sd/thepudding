"""The platform's clean-slate undoes this platform's workstation part as its last step (spec workstation-networking R17, phase 3): the
route by the path it was added with, the SSH pin and the DNS files, on the control node, never another platform's. A failure there
is a warning, not a failed teardown (the host is already clean). Offline: the role's tasks are read as YAML.
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[2] / "ansible" / "roles" / "platform_clean_slate" / "tasks" / "main.yml"
TASKS = yaml.safe_load(ROLE.read_text(encoding="utf-8"))
NAMES = [t.get("name", "") for t in TASKS]
UNDO = next(t for t in TASKS if "Undo this platform's workstation" in t.get("name", ""))
REPORT = next(t for t in TASKS if "Report the workstation undo" in t.get("name", ""))


def test_the_undo_runs_the_module_for_this_platform_on_the_control_node_without_become():
    argv = UNDO["ansible.builtin.command"]["argv"]
    assert argv == ["{{ platform_venv_python }}", "scripts/installer/workstation_network.py", "undo", "--cluster-env",
                    "{{ cluster_env_file }}", "--format", "json"]
    assert UNDO["args"]["chdir"] == "{{ platform_repo_root }}"
    assert UNDO["delegate_to"] == "localhost" and UNDO["become"] is False


def test_a_failed_undo_is_a_warning_not_a_failed_teardown():
    assert UNDO["failed_when"] is False
    msg = REPORT["ansible.builtin.debug"]["msg"]
    assert "WARNING" in msg and "workstation_network.py undo --cluster-env" in msg, "the by-hand command when it failed"
    assert "removed" in msg and "left" in msg


def test_the_undo_is_the_last_change_before_the_final_report():
    assert NAMES[-1] == "Clean-Slate | Report the platform prerequisites baseline is empty"
    assert NAMES.index(UNDO["name"]) == len(NAMES) - 3 and NAMES.index(REPORT["name"]) == len(NAMES) - 2
    assert NAMES.index(UNDO["name"]) > NAMES.index("Clean-Slate | Remove this platform's known_hosts file on the control node")


def test_the_undo_never_runs_sudo_itself():
    text = yaml.safe_dump(UNDO) + yaml.safe_dump(REPORT)
    assert "sudo" not in text, "the module uses NetworkManager or the helper; the role never elevates on the workstation"
