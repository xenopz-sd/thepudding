"""Bug-condition test: a changed sidecar config is live before the ready check reads it (live E2E L1 finding).

THE BUG: openbao-agent notifies ``Recreate openbao-agent sidecar`` when agent.hcl changes. Handlers run at the end of the play, but
consumer_ready_guest checks the rendered file earlier in the same play. The check failed on the stale render, the play stopped, and
the queued recreate never ran. The drift recovery repaired it on the NEXT apply, so every sidecar config change cost one failed apply.
THE FIX: the role flushes its handlers after the stack is deployed, and the ready check waits for the sidecar to become healthy (up
to the render timeout the handoff states) instead of reading one snapshot right after a recreate.
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROLES = Path(__file__).resolve().parents[2] / "ansible" / "roles"


def _tasks(path):
    return [t for t in yaml.safe_load(path.read_text(encoding="utf-8")) if isinstance(t, dict)]


def test_openbao_agent_flushes_its_handlers_after_the_deploy():
    tasks = _tasks(ROLES / "openbao-agent" / "tasks" / "main.yml")
    names = [t.get("name", "") for t in tasks]
    deploy = next(i for i, n in enumerate(names) if n.startswith("4 — Deploy the Agent sidecar"))
    flush = [i for i, t in enumerate(tasks) if t.get("ansible.builtin.meta") == "flush_handlers" or t.get("meta") == "flush_handlers"]
    assert flush and flush[-1] > deploy, "the recreate handler must run inside the role, before a later role checks the render"


def test_the_ready_check_waits_for_a_healthy_sidecar():
    tasks = _tasks(ROLES / "consumer_ready_guest" / "tasks" / "main.yml")
    inspect = next(t for t in tasks if str(t.get("name", "")).startswith("Ready | Check agent_rendered"))
    assert "healthy" in str(inspect.get("until", ""))
    assert int(inspect["retries"]) * int(inspect["delay"]) >= 120
