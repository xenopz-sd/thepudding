"""Bug-condition test: writing the ready-check report is not a change to the guest (live E2E L1 finding, P10).

THE BUG: consumer_ready_guest writes its check results into a fresh temp file on the control node, so that copy reported
``changed`` on every run. consumer_bootstrap marks the ready_guest step changed when the child run reports any change, so a
second apply on a converged project reported ``workload: created`` instead of ``reused`` (criterion P10, AP-IDEM-01).
THE FIX: the report write is ``changed_when: false``; a real change on the guest still marks the step.
"""
from __future__ import annotations

from pathlib import Path

import yaml

TASKS = Path(__file__).resolve().parents[2] / "ansible" / "roles" / "consumer_ready_guest" / "tasks" / "main.yml"


def test_the_report_write_never_counts_as_a_change():
    tasks = [t for t in yaml.safe_load(TASKS.read_text(encoding="utf-8")) if isinstance(t, dict)]
    report = next(t for t in tasks if str(t.get("name", "")).startswith("Ready | Write the check results on the control node"))
    assert report.get("delegate_to") == "localhost"
    assert report.get("changed_when") is False
