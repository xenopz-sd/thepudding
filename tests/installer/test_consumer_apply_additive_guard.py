"""The apply path has no delete operation (manifest-v2-contract S9): MT-83, MC-LIFE-01.
A scan of the orchestrator playbook and every `consumer_*` role except `consumer_clean_slate` finds no removal of a platform
resource. The allowlist holds the sanctioned reconciliations only, each with the requirement that allows it. Offline.
"""
from __future__ import annotations
import os
import re
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
APPLY_FILES = sorted(
    [REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml"]
    + [p for role in sorted(ROLES.glob("consumer_*")) if role.name != "consumer_clean_slate" for p in role.rglob("*.yml")]
)
FORBIDDEN = re.compile(
    r"state:\s*absent|terraform\s+destroy|\bdestroy\b(?!ed)|kv[\s,'\"]+delete|metadata[\s,'\"]+delete|bucket[\s,'\"]+delete|"
    r"pct\s+destroy|qm\s+destroy|\brm\s+-rf\b|-var=.*workload_enabled=false|\bpolicy\s+delete\b|delete_bucket|delete_key"
)
#: (file name, text that must be on the matching line or the task around it, requirement that sanctions it).
ALLOWED = [
    ("main.yml", "Remove the route fragment (explicit expose.enabled: false)", "AP-EXP-06: the one sanctioned route removal, only for an explicit `expose.enabled: false`"),
    ("main.yml", "local_backend_override.tf", "removes a generated Terraform backend override file, not a platform resource (MC-LIFE-01 is about resources)"),
    ("main.yml", "Remove the result file", "removes the temporary check-result file the ready-guest child wrote (ids and booleans), not a platform resource"),
    ("main.yml", "changed_when: \"'0 added, 0 changed, 0 destroyed'", "reads the terraform summary line, performs no destroy"),
]


def violations(files) -> list[str]:
    found = []
    for path in files:
        lines = path.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, 1):
            if line.lstrip().startswith("#") or not FORBIDDEN.search(line):
                continue
            context = "\n".join(lines[max(0, number - 8) : number + 1])
            if any(name == path.name and needle in context for name, needle, _reason in ALLOWED):
                continue
            found.append(f"{os.path.relpath(path, REPO)}:{number}: {line.strip()}")
    return found


def test_apply_path_has_no_delete_operation():  # MT-83
    assert violations(APPLY_FILES) == []


def test_the_scan_is_not_vacuous():  # MT-83
    assert len(APPLY_FILES) >= 8
    assert sum(len(p.read_text(encoding="utf-8").splitlines()) for p in APPLY_FILES) > 1500
    assert not any("consumer_clean_slate" in str(p) for p in APPLY_FILES)
    assert any("consumer_bootstrap/tasks/bridge.yml" in str(p) for p in APPLY_FILES)


def test_a_planted_delete_is_caught(tmp_path):  # MT-83
    for text in ("        state: absent", "  command: terraform destroy -auto-approve", "  argv: [bao, kv, delete, x]", "  - pct destroy 100"):
        planted = tmp_path / "tasks.yml"
        planted.write_text(f"- name: x\n  ansible.builtin.file:\n{text}\n", encoding="utf-8")
        assert len(violations([planted])) == 1, text
    planted.write_text("- name: x\n  ansible.builtin.file:\n    path: /tmp/x\n    state: absent\n", encoding="utf-8")
    assert len(violations([planted])) == 1


def test_every_allowlist_entry_still_matches_something():  # MT-83
    for name, needle, reason in ALLOWED:
        assert reason
        assert any(needle in p.read_text(encoding="utf-8") for p in APPLY_FILES if p.name == name), needle


def test_the_clean_slate_role_is_where_removals_live():  # MC-LIFE-01
    removals = (ROLES / "consumer_clean_slate" / "tasks" / "main.yml").read_text(encoding="utf-8")
    assert "metadata', 'delete'" in removals and "state: absent" in removals
