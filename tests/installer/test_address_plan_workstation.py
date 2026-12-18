"""Printed commands and the workstation for a platform with another index (spec: platform-address-plan, phase 5; R3, R5, R12).

* Owner decision: every ``ansible-playbook`` command printed for the operator (handoff banners, messages) carries
  ``-e platform_index=N`` or ``-e cluster_env_file=…`` for a platform with N != 0. With N = 0 the text is today's (R3).
* R12: a platform with N != 0 writes its own SSH identity block (the marker names its block and host) and its own route files, so
  two platforms on one workstation keep two blocks and two routes. With N = 0 the marker and the file names are today's (R3).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_ansible_snapshot as snap  # noqa: E402

ROLES = snap.ROLES
N1 = {"platform_index": 1, "platform_net_prefix": "10.1"}
#: What platform_address sets for index 0 (the roles have no fallback without it).
N0 = {"platform_index": 0, "platform_net_prefix": "10.0"}
#: Roles that print a command for the operator, and the inputs their messages need.
PRINTING = {
    "svc07_handoff": {}, "svc06_handoff": {}, "mailcatcher_handoff": {}, "svc03_handoff": {"cluster_env_file": "cluster.dev.env"},
    "zitadel_smtp_catcher": {},
}


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _printed_commands(role: str, extra: dict) -> list[str]:
    """Every printed ansible-playbook command of a role, its continuation lines (ending in a backslash) joined."""
    rendered = snap.render_role(role, {**PRINTING[role], **extra})
    commands = []
    for task_file in rendered["tasks"].values():
        for case in task_file:
            for task in case["tasks"]:
                args = task["args"]
                printed = {k: v for k, v in args.items() if k in ("ansible.builtin.debug", "ansible.builtin.set_fact", "ansible.builtin.assert",
                                                                 "ansible.builtin.fail")}
                for key, body in printed.items():
                    lines = [s for s in _strings(body)]
                    for i, line in enumerate(lines):
                        if "ansible-playbook" not in line:
                            continue
                        parts = [line]
                        while parts[-1].rstrip().endswith("\\") and i + len(parts) < len(lines):
                            parts.append(lines[i + len(parts)])
                        commands.append(" ".join(p.rstrip().rstrip("\\") for p in parts))
    return commands


def test_the_printing_roles_are_every_role_that_prints_a_command():
    found = set()

    def tasks_of(items):
        for task in items or []:
            if isinstance(task, dict):
                yield task
                for nested in ("block", "rescue", "always"):
                    yield from tasks_of(task.get(nested))

    for path in ROLES.glob("*/tasks/*.yml"):
        for task in tasks_of(yaml.safe_load(path.read_text(encoding="utf-8"))):
            for key in ("ansible.builtin.debug", "ansible.builtin.set_fact", "ansible.builtin.assert", "ansible.builtin.fail"):
                body = task.get(key)
                strings = list(_strings(body)) if body is not None else []
                if any("ansible-playbook" in s and not s.lstrip().startswith("{{ [") for s in strings):
                    found.add(path.parts[-3])
    assert found == set(PRINTING)


@pytest.mark.parametrize("role", sorted(PRINTING))
def test_every_printed_command_carries_the_index_or_the_env_file(role):
    commands = _printed_commands(role, N1)
    assert commands, role
    for command in commands:
        assert "platform_index=1" in command or "cluster_env_file=" in command, command


def test_with_index_0_the_printed_commands_are_today_s():
    assert {c.strip() for c in _printed_commands("svc07_handoff", N0)} == {
        "~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/svc-07-secrets-manager.generated.yml ansible/playbooks/openbao.yml "
        "--tags onboard -e project_slug=<project-slug> -e openbao_tls_self_signed=true"}
    assert _printed_commands("mailcatcher_handoff", {"platform_index": 0, "platform_net_prefix": "10.0"}) == [
        "  ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml      ansible/playbooks/zitadel-smtp.yml "
        "-e zitadel_smtp_dev_catcher=true"]


# --- R12 -------------------------------------------------------------------------------------------------------------------------------------

def _devmachine(extra: dict) -> dict:
    return snap.render_role("platform_devmachine", extra)


def _values(data, key):
    if isinstance(data, dict):
        for k, v in data.items():
            if k == key:
                yield v
            yield from _values(v, key)
    elif isinstance(data, list):
        for v in data:
            yield from _values(v, key)


MARKER = "# {mark} ANSIBLE MANAGED BLOCK — platform_devmachine SDN ssh identity pin"


def _module_markers(index: int, host: str = "192.168.0.50") -> set[str]:
    """The SSH block's markers, written by workstation_network since the role's APPLY mode is gone (workstation-networking)."""
    import workstation_network as wn
    begin, end = wn._markers(wn.Platform(index, "lab.example.test", host, "/k.pub"))
    return {begin.replace("# BEGIN ", "# {mark} "), end.replace("# END ", "# {mark} ")}


def test_index_0_keeps_today_s_marker_and_route_files():
    rendered = _devmachine(N0)
    assert _module_markers(0) == {MARKER}
    files = set(_values(rendered["tasks"], "persist_file"))
    assert files == {"/etc/network/interfaces.d/sdn-route-platform.cfg", "/etc/network/interfaces.d/sdn-route-20.cfg",
                     "/etc/network/interfaces.d/sdn-route-100.cfg"}


def test_another_index_gets_its_own_block_and_route_files():
    rendered = _devmachine(N1)
    assert _module_markers(1) == {f"{MARKER} (10.1.0.0/16 via 192.168.0.50)"}
    files = set(_values(rendered["tasks"], "persist_file"))
    assert files == {"/etc/network/interfaces.d/sdn-route-1-platform.cfg", "/etc/network/interfaces.d/sdn-route-1-20.cfg",
                     "/etc/network/interfaces.d/sdn-route-1-100.cfg"}
    assert _module_markers(2) != _module_markers(1), "two indexes, two blocks"
