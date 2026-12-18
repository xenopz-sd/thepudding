"""The platform index survives ``--tags`` (platform-address-plan R5; AC-11 defect: the unsealer bound 10.0.20.11 on an N = 1 platform).

``ansible-playbook --tags X`` skips every task without tag X, the ``platform_address`` import included, so ``platform_net_prefix``
stayed unset and the N = 0 addresses were rendered. Every tagged playbook call the installer makes, or prints for the operator, must
still run the platform-index task in every play. The calls are discovered from the roles and playbooks, so a new tagged call is
checked too. Offline: ``ansible-playbook --list-tasks`` only.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ANSIBLE = REPO / "ansible"
INDEX_TASK = "Platform address | Set platform_index and platform_net_prefix"
_PRINTED = re.compile(r"ansible/playbooks/([\w.-]+\.yml)\s+--tags\s+(\S+)")


def _argv_lists(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _argv_lists(value)
    elif isinstance(node, list):
        if node and all(isinstance(x, str) for x in node):
            yield node
        for value in node:
            yield from _argv_lists(value)


def tagged_calls() -> list[tuple[str, str, str]]:
    """(source file, playbook, tags) for every tagged playbook call in the roles and playbooks."""
    calls = set()
    for path in sorted([*ANSIBLE.glob("roles/*/tasks/*.yml"), *ANSIBLE.glob("playbooks/*.yml")]):
        text = path.read_text(encoding="utf-8")
        if "--tags" not in text:
            continue
        rel = path.relative_to(REPO).as_posix()
        for argv in _argv_lists(yaml.safe_load(text)):
            if "--tags" in argv:
                playbook = next((a.split("/")[-1] for a in argv if a.startswith("ansible/playbooks/") and a.endswith(".yml")), None)
                if playbook:
                    calls.add((rel, playbook, argv[argv.index("--tags") + 1]))
        for playbook, tags in _PRINTED.findall(" ".join(text.split())):
            calls.add((rel, playbook, tags.strip("\"'")))
    return sorted(calls)


CALLS = tagged_calls()


def test_the_known_tagged_calls_are_found():
    found = {(p, t) for _, p, t in CALLS}
    assert {("openbao.yml", "install,init"), ("openbao.yml", "onboard")} <= found, found


def _inventory(tmp_path: Path, playbook: str) -> Path:
    groups = {str(play.get("hosts")) for play in yaml.safe_load((ANSIBLE / "playbooks" / playbook).read_text(encoding="utf-8"))}
    inv = {"all": {"children": {g: {"hosts": {f"{g}-host": {"ansible_connection": "local"}}} for g in groups if g not in ("localhost", "all")},
                   "hosts": {"localhost": {"ansible_connection": "local"}}}}
    path = tmp_path / "inventory.yml"
    path.write_text(yaml.safe_dump(inv), encoding="utf-8")
    return path


@pytest.mark.parametrize("source, playbook, tags", CALLS, ids=[f"{p}:{t}" for _, p, t in CALLS])
def test_every_play_resolves_the_index_under_the_tags(tmp_path, source, playbook, tags):
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(ANSIBLE / "roles"), "ANSIBLE_NOCOLOR": "1"}
    proc = subprocess.run([str(Path(sys.executable).with_name("ansible-playbook")), "-i", str(_inventory(tmp_path, playbook)),
                           str(ANSIBLE / "playbooks" / playbook), "--tags", tags, "--list-tasks"],
                          capture_output=True, text=True, cwd=REPO, env=env, check=False)
    assert proc.returncode == 0, proc.stderr[-2000:]
    plays = re.split(r"\n\s*play #\d+", proc.stdout)[1:]
    assert plays, proc.stdout
    for play in plays:
        assert INDEX_TASK in play, f"{source}: {playbook} --tags {tags}: a play skips the platform index:\n{play[:400]}"
