"""The secrets section is `created` on a first apply and `reused` on a re-run (AC-12 run 4 observation: it said `reused` on the first).

The three steps behind it (openbao_isolation, workload_approle, credential_staging) record `changed` from the onboarders' own
check-then-write tasks: a write that ran is a change, a skipped one registers ``changed: false``.
"""
from __future__ import annotations
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_ansible_snapshot as snap  # noqa: E402

pytest.importorskip("ansible")
REPO = Path(__file__).resolve().parents[2]
MAIN = REPO / "ansible" / "roles" / "consumer_bootstrap" / "tasks" / "main.yml"
WRITES = {
    "openbao_isolation": ("openbao_policy_write", "openbao_jwt_role_write", "openbao_kv_metadata_put"),
    "workload_approle": ("openbao_approle_enable", "openbao_workload_role_write", "openbao_workload_secret_id_mint"),
    "credential_staging": ("openbao_workload_secret_id_mint",),
}
RAN = {"changed": True, "rc": 0}
SKIPPED = {"changed": False, "skipped": True}


def _record(step: str) -> dict:
    return next(t for t in yaml.safe_load(MAIN.read_text(encoding="utf-8")) if isinstance(t, dict)
                and (t.get("vars") or {}).get("consumer_step_id") == step)


def _render(expr: str, variables: dict) -> bool:
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar
    value = Templar(loader=DataLoader(), variables=snap._trust(variables)).template(snap._trust(expr))
    return str(value).strip().lower() == "true"


@pytest.mark.parametrize("step", sorted(WRITES))
def test_each_secrets_step_records_whether_it_changed_something(step):
    expr = str(_record(step)["vars"].get("consumer_step_changed", ""))
    for name in WRITES[step]:
        assert name in expr, (step, name)
    assert not _render(expr, {n: SKIPPED for n in WRITES[step]}), "a re-run that skips every write changed nothing"
    assert not _render(expr, {}), "a write that did not run at all changed nothing"
    for name in WRITES[step]:
        assert _render(expr, {**{n: SKIPPED for n in WRITES[step]}, name: RAN}), (step, name)


@pytest.mark.parametrize("role,register", [(r, n) for r, names in (
        ("openbao_project_onboard", WRITES["openbao_isolation"]),
        ("openbao_workload_approle", WRITES["workload_approle"])) for n in names])
def test_every_counted_write_is_gated_on_a_check(role, register):
    tasks = yaml.safe_load((REPO / "ansible" / "roles" / role / "tasks" / "main.yml").read_text(encoding="utf-8"))
    task = next(t for t in tasks if isinstance(t, dict) and t.get("register") == register)
    assert task.get("when"), f"{register} must run only when its check says so, or every re-run would count as a change"
