"""consumer-local-mode L6: `plan` in local mode lists what `apply --install-missing` would register and install, read-only
(LM-PLAN-01). Offline: a fake cluster and fake readers."""
from __future__ import annotations
import io
import json

import consumer_apply as ca
import consumer_plan as cp
from test_consumer_plan_contract import Readers
from test_local_mode_install import EXPOSE, FIRST_RUN_ENV, TODAY, manifest_with
from test_local_mode_registration import FakeCluster, registry, repo, snapshot  # noqa: F401


def plan(root, manifest, cluster, readers=None):
    out = io.StringIO()
    readers = readers or Readers({"vlan_id": 0})
    code = ca.run_read("plan", manifest, "cluster.dev.env", "json", False, 2, out=out, runner=readers, state_dir=root / ".apply-state",
                       repo_root=root, proxmox=cluster, today=TODAY)
    doc = json.loads(out.getvalue())
    assert cp.validate_plan(doc) == [], cp.validate_plan(doc)
    return code, doc, readers


def test_a_bare_platform_plans_the_prerequisites_and_the_registration_and_writes_nothing(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    manifest = manifest_with(repo)
    before = snapshot(repo)
    code, doc, readers = plan(repo, manifest, FakeCluster(vnets=[]))
    assert code == 0 and doc["applied"] is False and readers.argv is None, "the readers cannot run yet and are not started"
    assert doc["local"]["registration"] == {"would_register": True, "vlan_id": None, "ledger_rows": None}
    assert [i["service"] for i in doc["local"]["installs"]] == ["platform-foundation", "SVC-07"]
    assert "bootstrap_pve_identity=true" in doc["local"]["installs"][0]["command"]
    assert all(c["action"] == "create" for c in doc["changes"]) and doc["changes"]
    assert snapshot(repo) == before and "SENTINEL" not in json.dumps(doc)


def test_the_vlan_and_the_installs_in_order_with_the_commands_apply_would_run(repo):
    code, doc, _ = plan(repo, manifest_with(repo, EXPOSE), FakeCluster(vnets=["p20", "p140"]))
    reg = doc["local"]["registration"]
    assert code == 0 and reg == {"would_register": True, "vlan_id": 141, "ledger_rows": 2}
    services = [i["service"] for i in doc["local"]["installs"]]
    assert services == ["SVC-07", "SVC-10", "SVC-08", "SVC-09"]
    assert "traefik_tls_self_signed" not in doc["local"]["installs"][-1]["command"], "after SVC-08 the root CA is present"


def test_a_registered_converged_project_runs_the_readers_and_lists_nothing(repo):
    manifest = manifest_with(repo)
    slug = manifest.split("/")[2]
    path = repo / "infra/platform-foundation/projects.yaml"
    path.write_text(path.read_text() + f'  - slug: {slug}\n    vlan_id: 140\n    onboarding_date: "2026-12-01"\n    status: active\n')
    ledger = repo / "infra/platform-foundation/host-indices.yaml"
    ledger.write_text(ledger.read_text() + "140:\n- svc_code: svc01\n  instance: 1\n  host_index: 0\n  anchor: true\n  status: allocated\n"
                      "- role_code: workload\n  instance: 1\n  host_index: 1\n  status: allocated\n")
    (repo / "ansible/inventory").mkdir(parents=True)
    (repo / "ansible/inventory/svc-07-secrets-manager.generated.yml").write_text("all: {}\n")
    (repo / "ansible/inventory/svc-07-secrets-manager.installed.json").write_text("{}\n")
    readers = Readers({"vlan_id": 140, "database": {"guest": True}, "secrets": {"policy": True, "approle": True}, "workload": {"guest": True}})
    code, doc, readers = plan(repo, manifest, FakeCluster(vnets=["p20", "p140"]), readers)
    assert code == 0 and readers.argv is not None and "consumer_action=plan" in readers.argv
    assert doc["local"] == {"registration": {"would_register": False, "vlan_id": 140, "ledger_rows": 0}, "installs": []}


def test_a_vlan_in_use_is_reported_by_plan_too(repo):
    manifest = manifest_with(repo)
    slug = manifest.split("/")[2]
    path = repo / "infra/platform-foundation/projects.yaml"
    path.write_text(path.read_text() + f'  - slug: {slug}\n    vlan_id: 140\n    onboarding_date: "2026-12-01"\n    status: active\n')
    code, doc, _ = plan(repo, manifest, FakeCluster(vnets=["p20", "p140"], guests=[(140001, ["proj-other-workload"])]))
    assert code == 2 and doc["errors"][0]["code"] == "vlan_in_use"
