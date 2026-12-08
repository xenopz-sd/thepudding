"""Bug-condition test: the handoff's expose ingress host comes from a fact, not from another role's default (live E2E L1 finding).

THE BUG: consumer_handoff read ``consumer_expose_ingress_host``, a DEFAULT of consumer_expose. consumer_expose is pulled in with
``include_role``, whose defaults are private to it, so the later handoff saw it undefined, wrote ``ingress.host: null``, failed its
schema, and a finished apply ended with ``handoff_write_failed``.
THE FIX: consumer_expose publishes ``ingress_host`` in ``consumer_expose_result`` (a fact, visible to later roles); the handoff
reads it from there.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytest.importorskip("ansible")
from ansible.parsing.dataloader import DataLoader  # noqa: E402
from ansible.template import Templar, trust_as_template  # noqa: E402

ROLES = Path(__file__).resolve().parents[2] / "ansible" / "roles"


def _tasks(path):
    return [t for t in yaml.safe_load(path.read_text(encoding="utf-8")) if isinstance(t, dict)]


def _render(expr, variables):
    return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(expr))


def test_expose_publishes_the_ingress_host_in_its_result_fact():
    publish = next(t for t in _tasks(ROLES / "consumer_expose" / "tasks" / "main.yml")
                   if "consumer_expose_result" in (t.get("ansible.builtin.set_fact") or {}))
    result = publish["ansible.builtin.set_fact"]["consumer_expose_result"]
    assert "consumer_expose_ingress_host" in str(result.get("ingress_host", ""))


def test_the_handoff_reads_the_ingress_host_from_the_expose_result_not_a_role_default():
    build = next(t for t in _tasks(ROLES / "consumer_handoff" / "tasks" / "write.yml")
                 if "captured" in str((t.get("ansible.builtin.set_fact") or {})))
    expr = next(v for v in build["ansible.builtin.set_fact"].values() if isinstance(v, dict) and "captured" in v)["captured"]["ingress_host"]
    # The role default is NOT visible here (include_role keeps it private); only the published fact is.
    assert _render(expr, {"consumer_expose_result": {"ingress_host": "10.0.20.12"}}) == "10.0.20.12"
    assert _render(expr, {}) is None
