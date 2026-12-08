"""Bug-condition test: a task delegated to another guest names its connection (live E2E L1 finding).

THE BUG: consumer_expose runs in the localhost play (``connection: local``). Its delegated traefik_route tasks set ``ansible_user`` but
no ``ansible_connection``, so a delegation to the Traefik guest (10.0.20.12, not in the inventory) inherited ``local`` and ran ON THE
CONTROL NODE: apply failed with ``Permission denied: /etc/traefik``, and run as root it would have written the route locally. The
old writer ran from the workload play over SSH, so the gap never showed. The offline expose test delegated to ``localhost`` and
passed by the same inheritance.
THE FIX: each delegated task names its connection through a variable that defaults to ``ssh``; the offline test sets ``local``.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[2] / "ansible" / "roles"
# The roles whose delegated tasks run from the localhost play of project-consumer-bootstrap.yml.
FILES = sorted([*(ROLES / "traefik_route" / "tasks").glob("*.yml"), *(ROLES / "consumer_expose" / "tasks").glob("*.yml")])


def _walk(tasks):
    for t in tasks or []:
        if isinstance(t, dict):
            yield t
            for key in ("block", "rescue", "always"):
                yield from _walk(t.get(key))


def _delegated():
    for path in FILES:
        for task in _walk(yaml.safe_load(path.read_text(encoding="utf-8"))):
            target = str(task.get("delegate_to", ""))
            if target and "localhost" not in target:
                yield path, task


def test_there_are_delegated_tasks_to_check():
    assert len(list(_delegated())) >= 4


@pytest.mark.parametrize("path, task", list(_delegated()), ids=lambda v: v.get("name", "")[:60] if isinstance(v, dict) else v.name)
def test_each_delegated_task_names_its_connection(path, task):
    connection = str((task.get("vars") or {}).get("ansible_connection", ""))
    assert connection, f"{path.parent.parent.name}: '{task.get('name')}' inherits the play's connection (local on the control node)"


def test_the_connection_defaults_to_ssh():
    route = yaml.safe_load((ROLES / "traefik_route" / "defaults" / "main.yml").read_text(encoding="utf-8"))
    expose = yaml.safe_load((ROLES / "consumer_expose" / "defaults" / "main.yml").read_text(encoding="utf-8"))
    assert route["traefik_guest_connection"] == "ssh"
    assert expose["consumer_expose_traefik_connection"] == "ssh"


# The roles that include traefik_route from the localhost play of project-consumer-bootstrap.yml must pass the connection on.
LOCALHOST_PLAY_CALLERS = ("consumer_expose", "consumer_clean_slate")


@pytest.mark.parametrize("role", LOCALHOST_PLAY_CALLERS)
def test_localhost_play_callers_pass_the_connection_to_traefik_route(role):
    includes = [t for path in sorted((ROLES / role / "tasks").glob("*.yml")) for t in _walk(yaml.safe_load(path.read_text(encoding="utf-8")))
                if (t.get("ansible.builtin.include_role") or {}).get("name") == "traefik_route"]
    assert includes, role
    for task in includes:
        assert "traefik_guest_connection" in (task.get("vars") or {}), f"{role}: '{task.get('name')}' would run on the control node"
