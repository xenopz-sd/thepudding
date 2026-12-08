"""Adding host-index rows to a registered slug (item 3, option a): a second gated merge request type.

Live E2E finding: the host-index rows are derived from the manifest AT REGISTRATION, and nothing could add them later, so a slug
registered with the two-line minimal manifest could never get a database or a workload guest (re-registering fails `slug_present`).
Now `register` on a registered slug whose manifest needs rows the ledger lacks opens a `ledger/<slug>` merge request that holds only
those rows and the manifest, and the gate checks it with its own rules. Offline.
"""
from __future__ import annotations
import datetime as dt
from pathlib import Path

import pytest
import yaml

import consumer_ledger
import consumer_policy
import consumer_register as creg
import consumer_registry_gate as gate
from test_consumer_register import ENV, FakeGitLab, effective

REPO = Path(__file__).resolve().parents[2]
TODAY = dt.date(2026, 12, 2)
POLICY = consumer_policy.load_policy(REPO / gate.POLICY)
LEAN = b"schema_version: 2\nslug: lean\n"
WITH_DB = b"schema_version: 2\nslug: lean\ndatabase: {}\n"
FULL = b"schema_version: 2\nslug: lean\ndatabase: {}\nsecrets: {}\nworkload:\n  enabled: true\n"

LEDGER_COL0 = "# header\n100:\n- svc_code: svc01\n  instance: 1\n  host_index: 0\n  anchor: true\n  status: allocated\n"
LEDGER_INDENTED = ("# header\n100:\n  - svc_code: svc01           # a comment\n    instance: 1\n    host_index: 0\n    anchor: true\n"
                   "    status: allocated\n  # a trailing comment of the block\n101:\n  - svc_code: svc01\n    instance: 1\n    host_index: 0\n"
                   "    anchor: true\n    status: allocated\n")
WORKLOAD_ROW = {"role_code": "workload", "instance": 1, "host_index": 1, "status": "allocated"}


# --- the text helper -----------------------------------------------------------------------------------------------------------

def test_a_vlan_without_rows_gets_a_block_appended_at_the_end():
    rows = consumer_ledger.required_ledger_rows({"database": {}}, 200)
    text = consumer_ledger.extend_ledger_text(LEDGER_COL0, 200, rows)
    assert text.startswith(LEDGER_COL0) and yaml.safe_load(text)[200] == rows


@pytest.mark.parametrize("base", [LEDGER_COL0, LEDGER_INDENTED], ids=["column-0 block", "indented block with comments"])
def test_rows_are_inserted_into_the_existing_block_and_nothing_else_changes(base):
    text = consumer_ledger.extend_ledger_text(base, 100, [WORKLOAD_ROW])
    before, after = yaml.safe_load(base), yaml.safe_load(text)
    assert after[100] == before[100] + [WORKLOAD_ROW]
    assert {k: v for k, v in after.items() if k != 100} == {k: v for k, v in before.items() if k != 100}
    assert gate.ledger_insert_only(base, text), "only lines are inserted, none changed or removed"
    assert "# a comment" in text if "# a comment" in base else True


def test_inserting_nothing_is_a_no_op():
    assert consumer_ledger.extend_ledger_text(LEDGER_INDENTED, 100, []) == LEDGER_INDENTED


# --- register ---------------------------------------------------------------------------------------------------------------------

def registered_lean(fake: FakeGitLab, manifest: bytes = LEAN, ledger_block: str = "") -> None:
    main = fake.branches["main"]
    main[gate.REGISTRY] = main[gate.REGISTRY].rstrip(b"\n") + (
        b'\n  - slug: lean\n    vlan_id: 200\n    onboarding_date: "2026-11-30"\n    status: active\n')
    main[gate.LEDGER] = main[gate.LEDGER] + ledger_block.encode()
    main["infra/projects/lean/consumer-manifest.yml"] = manifest
    for path in [p for p in main if p.startswith(gate.TEMPLATE)]:
        main["infra/projects/lean/" + path[len(gate.TEMPLATE):]] = main[path]


def run_register(fake, text):
    return creg.register(effective(text), text, POLICY, creg.GitLab(ENV, fake), today=TODAY)


def test_register_on_a_registered_slug_that_needs_rows_opens_a_ledger_merge_request():
    fake = FakeGitLab()
    registered_lean(fake)
    out = run_register(fake, WITH_DB)
    assert out["already_registered"] is True and out["ledger_rows_added"] == 1 and out["merged"] is False
    mr = fake.mrs[-1]
    assert mr["source_branch"] == "ledger/lean" and "ledger" in mr["title"]
    head, base = fake.branches["ledger/lean"], fake.branches["main"]
    changed = sorted(p for p in head if head.get(p) != base.get(p))
    assert changed == [gate.LEDGER, "infra/projects/lean/consumer-manifest.yml"]
    assert yaml.safe_load(head[gate.LEDGER])[200] == consumer_ledger.required_ledger_rows({"database": {}}, 200)


def test_register_on_a_registered_slug_with_every_row_present_changes_nothing():
    fake = FakeGitLab()
    registered_lean(fake, WITH_DB, consumer_ledger._render_rows_yaml(200, consumer_ledger.required_ledger_rows({"database": {}}, 200)))
    out = run_register(fake, WITH_DB)
    assert out["already_registered"] is True and out.get("ledger_rows_added", 0) == 0 and fake.mrs == []


def test_the_ledger_merge_request_passes_the_gate():
    fake = FakeGitLab()
    registered_lean(fake, WITH_DB, consumer_ledger._render_rows_yaml(200, consumer_ledger.required_ledger_rows({"database": {}}, 200)))
    run_register(fake, FULL)
    base, head = fake.branches["main"], fake.branches["ledger/lean"]
    changed = sorted(p for p in set(head) | set(base) if head.get(p) != base.get(p))
    assert gate.evaluate(gate.Tree(base), gate.Tree(head), changed, today=TODAY, policy=POLICY) == []


# --- the gate ---------------------------------------------------------------------------------------------------------------------

def ledger_mr(manifest: bytes = WITH_DB, ledger_block: str = ""):
    fake = FakeGitLab()
    registered_lean(fake, LEAN, ledger_block)
    run_register(fake, manifest)
    base, head = dict(fake.branches["main"]), dict(fake.branches["ledger/lean"])
    return base, head


def changed_of(base, head):
    return sorted(p for p in set(head) | set(base) if head.get(p) != base.get(p))


def codes(base, head, changed=None):
    return {v["code"] for v in gate.evaluate(gate.Tree(base), gate.Tree(head), changed or changed_of(base, head), today=TODAY, policy=POLICY)}


def test_the_gate_refuses_a_changed_row_of_another_vlan():
    base, head = ledger_mr()
    head[gate.LEDGER] = head[gate.LEDGER].replace(b"host_index: 1", b"host_index: 9", 1)
    assert {"not_insert_only", "ledger_existing_vlan"} & codes(base, head)


def test_the_gate_refuses_a_row_the_manifest_does_not_need():
    base, head = ledger_mr()
    head[gate.LEDGER] = head[gate.LEDGER] + consumer_ledger._render_rows_yaml(250, [WORKLOAD_ROW]).encode()
    assert "ledger_rows" in codes(base, head) or "ledger_existing_vlan" in codes(base, head)
    base, head = ledger_mr()
    tree = yaml.safe_load(head[gate.LEDGER])
    head[gate.LEDGER] = consumer_ledger.extend_ledger_text(head[gate.LEDGER].decode(), 200, [WORKLOAD_ROW]).encode()
    assert tree[200] != yaml.safe_load(head[gate.LEDGER])[200]
    assert "ledger_rows" in codes(base, head), "the manifest has no workload, so the workload row is not derived"


def test_the_gate_refuses_any_other_path_and_an_unregistered_slug():
    base, head = ledger_mr()
    head["infra/projects/lean/main.tf"] = b"changed"
    assert {"path_not_allowed", "template_changed"} & codes(base, head)
    base, head = ledger_mr()
    head["README.md"] = b"x"
    assert "path_not_allowed" in codes(base, head)
    base, head = ledger_mr()
    base[gate.REGISTRY] = base[gate.REGISTRY].replace(b"slug: lean", b"slug: other")
    head[gate.REGISTRY] = base[gate.REGISTRY]
    assert "slug_not_registered" in codes(base, head)


def test_the_gate_still_forbids_the_policy_and_the_gate_itself():
    base, head = ledger_mr()
    head[gate.POLICY] = b"changed"
    assert "forbidden_path" in codes(base, head)


def test_the_gate_validates_the_new_manifest():
    base, head = ledger_mr()
    head["infra/projects/lean/consumer-manifest.yml"] = WITH_DB + b"unknown_key: 1\n"
    assert "manifest_invalid" in codes(base, head)


def test_the_launcher_result_reports_ledger_rows_added(tmp_path, monkeypatch):
    import json
    import test_consumer_register as tcr
    root = tmp_path / "repo"
    (root / "infra" / "platform-foundation").mkdir(parents=True)
    (root / "infra" / "projects" / "lean").mkdir(parents=True)
    import shutil
    shutil.copy(REPO / gate.POLICY, root / gate.POLICY)
    (root / "cluster.dev.env").write_text(tcr.ENV_TEXT, encoding="utf-8")
    (root / "infra" / "projects" / "lean" / "consumer-manifest.yml").write_bytes(WITH_DB)
    monkeypatch.chdir(root)
    fake = FakeGitLab()
    registered_lean(fake)
    import io
    import consumer_apply as ca
    import consumer_apply_result as res
    out = io.StringIO()
    code = ca.run_register("infra/projects/lean/consumer-manifest.yml", "cluster.dev.env", "json", 0, 2, out=out,
                           gitlab=creg.GitLab(ENV, fake), state_dir=root / ".apply-state", repo_root=root, environ=ENV, today=TODAY)
    doc = json.loads(out.getvalue())
    assert code == 10 and doc["registration"]["already_registered"] is True and doc["registration"]["ledger_rows_added"] == 1
    assert res.validate_result(doc) == []
