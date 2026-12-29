"""consumer-local-mode L3: apply and register record the slug in the working tree (LM-REG-01 to 06) and refuse a VLAN that holds
another project's guests (LM-VLAN-01, 02). Offline: a fake playbook runner and a fake Proxmox reader; the real registry, ledger,
policy and _TEMPLATE/ are copied into a temporary repository.
"""
from __future__ import annotations
import datetime as dt
import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

import consumer_apply as ca
import consumer_ledger
import consumer_local as cl
import proxmox_read as pr
from test_consumer_apply_launcher import ENV_TEXT as GITLAB_ENV_TEXT, FakeRunner, facts_doc, put_manifest, result_of

REPO = Path(__file__).resolve().parents[2]
ENV_TEXT = GITLAB_ENV_TEXT.replace("REGISTRATION_MODE=gitlab\n", "")
TODAY = dt.date(2026, 12, 8)


class FakeCluster:
    """Stands in for proxmox_read.ProxmoxRead: the VNets and guests of a cluster, and a record of every read."""

    def __init__(self, vnets=("p20",), guests=(), fail=False):
        self._vnets, self._guests, self.fail, self.reads = list(vnets), list(guests), fail, 0

    def __call__(self, env):
        assert "PROXMOX_API_TOKEN" in env, "the reader gets the parsed env file"
        return self

    def vnets(self):
        self.reads += 1
        if self.fail:
            raise pr.ProxmoxReadError("GET /cluster/sdn/vnets answered 401")
        return self._vnets

    def guests(self):
        return [pr.Guest(v, "g", tuple(t)) for v, t in self._guests]


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    tracked = subprocess.run(["git", "ls-files", "--", cl.TEMPLATE], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    for rel in tracked + [cl.REGISTRY, cl.LEDGER, "infra/platform-foundation/consumer-policy.yaml"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, root / rel)
    (root / "cluster.dev.env").write_text(ENV_TEXT, encoding="utf-8")
    monkeypatch.chdir(root)
    return root


def registry(root):
    return {r["slug"]: r for r in yaml.safe_load((root / cl.REGISTRY).read_text())["projects"]}


def apply(root, manifest, cluster, runner=None):
    out = io.StringIO()
    runner = runner or FakeRunner(facts=facts_doc())
    code = ca.run_apply(manifest, "cluster.dev.env", "json", 2, out=out, runner=runner, state_dir=root / ".apply-state", repo_root=root,
                        probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY, route_probe=lambda _env, _vlan: (True, "ok"),
                        installer=no_install)
    return code, result_of(out.getvalue()), runner


def no_install(*_a, **_k):
    raise AssertionError("no install without --install-missing")


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".apply-state" not in p.parts}


def test_apply_registers_a_new_slug_in_the_working_tree(repo):  # LM-REG-01, LM-REG-05
    manifest = put_manifest(repo, "database-only")
    slug = manifest.split("/")[2]
    highest = max(r["vlan_id"] for r in registry(repo).values())
    code, doc, runner = apply(repo, manifest, FakeCluster())
    row = registry(repo)[slug]
    assert code == 0 and len(runner.calls) == 1, "the playbook runs after the registration"
    assert row["vlan_id"] == highest + 1 and row["status"] == "active" and row["onboarding_date"] == TODAY.isoformat()
    ledger = yaml.safe_load((repo / cl.LEDGER).read_text())
    assert ledger[highest + 1] == consumer_ledger.required_ledger_rows({"database": {}}, highest + 1)
    for rel in subprocess.run(["git", "ls-files", "--", cl.TEMPLATE], cwd=REPO, capture_output=True, text=True).stdout.split():
        assert (repo / "infra/projects" / slug / rel[len(cl.TEMPLATE):]).read_bytes() == (REPO / rel).read_bytes()
    reg = doc["registration"]
    assert reg["registered_locally"] is True and reg["vlan_id"] == highest + 1 and reg["ledger_rows_added"] == 1
    assert cl.REGISTRY in reg["paths"] and doc["registration_mode"] == "local"


def test_the_vlan_is_allocated_above_the_cluster_vnets(repo):  # LM-REG-02
    manifest = put_manifest(repo, "database-only")
    code, doc, _ = apply(repo, manifest, FakeCluster(vnets=["p20", "p150", "p103"]))
    assert code == 0 and doc["registration"]["vlan_id"] == 151


def test_a_registered_slug_gets_only_its_missing_rows(repo):  # LM-REG-03
    manifest = put_manifest(repo, "database-only")
    apply(repo, manifest, FakeCluster())
    slug = manifest.split("/")[2]
    path = repo / manifest
    path.write_text(path.read_text() + "secrets: {}\nworkload:\n  enabled: true\n")
    before = (repo / cl.REGISTRY).read_bytes()
    code, doc, _ = apply(repo, manifest, FakeCluster())
    vlan = registry(repo)[slug]["vlan_id"]
    assert code == 0 and (repo / cl.REGISTRY).read_bytes() == before
    assert doc["registration"] == {"slug": slug, "vlan_id": vlan, "merge_request": None, "merged": False, "registered_locally": False,
                                   "ledger_rows_added": 1, "paths": [cl.LEDGER]}
    assert [r.get("role_code") for r in yaml.safe_load((repo / cl.LEDGER).read_text())[vlan]] == [None, "workload"]


def test_a_second_apply_writes_nothing(repo):  # idempotent
    manifest = put_manifest(repo, "database-only")
    apply(repo, manifest, FakeCluster())
    before = snapshot(repo)
    code, doc, _ = apply(repo, manifest, FakeCluster())
    assert code == 0 and snapshot(repo) == before and doc["registration"]["paths"] == []


def test_a_vlan_with_another_projects_guests_stops_before_anything(repo):  # LM-VLAN-01
    manifest = put_manifest(repo, "database-only")
    apply(repo, manifest, FakeCluster())
    slug = manifest.split("/")[2]
    vlan = registry(repo)[slug]["vlan_id"]
    path = repo / manifest
    path.write_text(path.read_text() + "secrets: {}\nworkload:\n  enabled: true\n")
    before = snapshot(repo)
    runner = FakeRunner(facts=facts_doc())
    code, doc, _ = apply(repo, manifest, FakeCluster(vnets=["p20", f"p{vlan}"], guests=[(vlan * 1000 + 1, ["proj-someone-else-workload"]),
                                                                                       (vlan * 1000, [f"proj-{slug}-svc01"])]), runner)
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "vlan_in_use" and err["context"]["guests"] == str(vlan * 1000 + 1)
    assert runner.calls == [] and snapshot(repo) == before, "nothing is written and the playbook does not start"


def test_the_own_guests_are_not_a_collision(repo):
    manifest = put_manifest(repo, "database-only")
    apply(repo, manifest, FakeCluster())
    slug = manifest.split("/")[2]
    vlan = registry(repo)[slug]["vlan_id"]
    code, _, _ = apply(repo, manifest, FakeCluster(vnets=["p20", f"p{vlan}"], guests=[(vlan * 1000, [f"proj-{slug}-svc01"])]))
    assert code == 0


def test_an_unreadable_cluster_stops_with_exit_8_and_writes_nothing(repo):  # LM-VLAN-02
    manifest = put_manifest(repo, "database-only")
    before = snapshot(repo)
    runner = FakeRunner(facts=facts_doc())
    code, doc, _ = apply(repo, manifest, FakeCluster(fail=True), runner)
    assert code == 8 and doc["errors"][0]["code"] == "platform_service_unreachable" and doc["errors"][0]["retryable"] is True
    assert runner.calls == [] and snapshot(repo) == before and "SENTINEL" not in json.dumps(doc)


def test_a_decommissioned_slug_is_refused(repo):  # LM-REG-04
    manifest = put_manifest(repo, "database-only")
    slug = manifest.split("/")[2]
    path = repo / cl.REGISTRY
    path.write_text(path.read_text() + f'  - slug: {slug}\n    vlan_id: 250\n    onboarding_date: "2026-01-01"\n    status: decommissioned\n')
    runner = FakeRunner(facts=facts_doc())
    code, doc, _ = apply(repo, manifest, FakeCluster(), runner)
    assert code == 7 and doc["errors"][0]["context"]["reason"] == "decommissioned" and runner.calls == []


def test_an_exhausted_space_is_exit_3(repo):  # LM-REG-04
    manifest = put_manifest(repo, "database-only")
    code, doc, _ = apply(repo, manifest, FakeCluster(vnets=["p20", "p254"]))
    assert code == 3 and doc["errors"][0]["code"] == "registry_exhausted"


def test_register_in_local_mode_changes_nothing_and_needs_no_gitlab(repo):  # LM-REG-06 (fix-register-local-noop)
    manifest = put_manifest(repo, "database-only")
    out = io.StringIO()
    code = ca.run_register(manifest, "cluster.dev.env", "json", 0, 2, out=out, state_dir=repo / ".apply-state", repo_root=repo,
                           environ={}, today=TODAY)
    doc = result_of(out.getvalue())
    assert code == 0 and doc["registration"]["registered_locally"] is False and doc["action"] == "register"
    assert doc["mutated"] is False and manifest.split("/")[2] not in registry(repo)  # apply registers it (test_register_local_mode.py)


def test_gitlab_mode_never_reads_the_cluster_or_writes(repo):  # LM-MODE-02
    (repo / "cluster.dev.env").write_text(GITLAB_ENV_TEXT, encoding="utf-8")
    manifest = put_manifest(repo, "database-only")
    before = snapshot(repo)
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest, cluster, FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="slug_not_registered")))
    assert code == 7 and cluster.reads == 0 and snapshot(repo) == before and doc["registration"] is None


# --- The export's empty registry and an unreadable one (fix-release-empty-registry; AC-11 defect) ---
def _export_form(root):
    """The registry as the public release ships it: the header comments, then ``projects: []``."""
    lines = (root / cl.REGISTRY).read_text(encoding="utf-8").splitlines(keepends=True)
    header = "".join(line for line in lines[:next(i for i, line in enumerate(lines) if line.startswith("projects:"))])
    return header + "projects: []\n"


def test_the_first_project_registers_against_the_exported_empty_registry(repo):
    (repo / cl.REGISTRY).write_text(_export_form(repo), encoding="utf-8")
    manifest = put_manifest(repo, "database-only")
    slug = manifest.split("/")[2]
    code, doc, _ = apply(repo, manifest, FakeCluster())
    text = (repo / cl.REGISTRY).read_text(encoding="utf-8")
    rows = yaml.safe_load(text)["projects"]
    assert code == 0 and [(r["slug"], r["vlan_id"], r["status"]) for r in rows] == [(slug, 100, "active")]
    assert text.startswith(_export_form(repo).rsplit("projects:", 1)[0]), "the header comments are kept"
    code, doc, _ = apply(repo, manifest, FakeCluster())
    assert code == 0 and doc["registration"]["registered_locally"] is False, "the second apply reads the file it wrote"


@pytest.mark.parametrize("text", ["projects: [\n  - slug: x\n", "- not a mapping\n", "projects: 5\n"])
def test_an_unreadable_registry_is_registry_unreadable_and_changes_nothing(repo, text):
    (repo / cl.REGISTRY).write_text(text, encoding="utf-8")
    manifest = put_manifest(repo, "database-only")
    before = snapshot(repo)
    code, doc, runner = apply(repo, manifest, FakeCluster())
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "registry_unreadable" and err["retryable"] is False
    assert err["remedy"]["kind"] == "operator" and cl.REGISTRY in err["remedy"]["description"] and err["context"]["path"] == cl.REGISTRY
    assert snapshot(repo) == before and runner.calls == []
