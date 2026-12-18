"""``plan`` and ``status`` show the cross-project isolation rule of an existing platform (platform-address-plan MR 1, R9a, AC-7a).

The rule of earlier releases covered VLANs 64 to 127 only. On an existing platform the gateway role updates it in place; ``plan`` shows that update
first, as ``platform.isolation`` and the warning ``isolation_rule_update``. A matching rule shows ``none``; an unreadable rule set shows ``unknown``.
The read is one ``GET /cluster/firewall/rules`` through the read-only API client. Offline: a fake cluster and fake readers.
"""
from __future__ import annotations
import io
import json

import pytest

import consumer_apply as ca
import consumer_plan as cp
import platform_isolation as pi
import proxmox_read as pr
from test_consumer_plan_contract import Readers
from test_local_mode_install import FIRST_RUN_ENV, TODAY, manifest_with
from test_local_mode_registration import FakeCluster, repo  # noqa: F401 (repo is a fixture)

OLD = "10.0.64.0/18"
DESIRED = ",".join(pi.project_vlan_cidrs(prefix="10.0"))


class FirewallCluster(FakeCluster):
    def __init__(self, rules=None, fail_rules=False, **kw):
        super().__init__(**kw)
        self._rules, self._fail_rules = rules, fail_rules
        self.rule_reads = 0

    def firewall_rules(self):
        self.rule_reads += 1
        if self._fail_rules:
            raise pr.ProxmoxReadError("GET /cluster/firewall/rules answered 403")
        return self._rules or []


def _xproj(cidrs):
    return [{"pos": 0, "comment": "sdn_gateway: DENY any -> management VLAN 10 (managed)", "type": "in", "action": "DROP", "dest": "10.0.10.0/24"},
            {"pos": 1, "comment": pi.XPROJ_COMMENT, "type": "forward", "action": "DROP", "enable": 1, "source": cidrs, "dest": cidrs}]


def _registered(repo):
    manifest = manifest_with(repo)
    slug = manifest.split("/")[2]
    path = repo / "infra/platform-foundation/projects.yaml"
    path.write_text(path.read_text() + f'  - slug: {slug}\n    vlan_id: 140\n    onboarding_date: "2026-12-01"\n    status: active\n')
    ledger = repo / "infra/platform-foundation/host-indices.yaml"
    ledger.write_text(ledger.read_text() + "140:\n- svc_code: svc01\n  instance: 1\n  host_index: 0\n  anchor: true\n  status: allocated\n"
                      "- role_code: workload\n  instance: 1\n  host_index: 1\n  status: allocated\n")
    (repo / "ansible/inventory").mkdir(parents=True, exist_ok=True)
    (repo / "ansible/inventory/svc-07-secrets-manager.generated.yml").write_text("all: {}\n")
    (repo / "ansible/inventory/svc-07-secrets-manager.installed.json").write_text("{}\n")
    return manifest


def _read(operation, repo, manifest, cluster, fmt="json"):
    out = io.StringIO()
    readers = Readers({"vlan_id": 140, "database": {"guest": True}, "secrets": {"policy": True, "approle": True}, "workload": {"guest": True}})
    code = ca.run_read(operation, manifest, "cluster.dev.env", fmt, False, 2, out=out, runner=readers, state_dir=repo / ".apply-state",
                       repo_root=repo, proxmox=cluster, today=TODAY)
    if fmt != "json":
        return code, out.getvalue()
    doc = json.loads(out.getvalue())
    assert cp.validate_plan(doc) == [], cp.validate_plan(doc)
    return code, doc


@pytest.mark.parametrize("operation", ["plan", "status"])
def test_an_existing_platform_with_the_old_rule_shows_the_update(repo, operation):
    code, doc = _read(operation, repo, _registered(repo), FirewallCluster(rules=_xproj(OLD), vnets=["p20", "p140"]))
    assert code == 0
    iso = doc["platform"]["isolation"]
    assert iso["state"] == "update" and iso["current"] == [OLD] and iso["desired"] == pi.project_vlan_cidrs(prefix="10.0")
    warning = [w for w in doc["warnings"] if w["code"] == "isolation_rule_update"]
    assert len(warning) == 1 and "128" in warning[0]["message"] and "254" in warning[0]["message"]


def test_a_converged_rule_shows_none_and_no_warning(repo):
    code, doc = _read("plan", repo, _registered(repo), FirewallCluster(rules=_xproj(DESIRED), vnets=["p20", "p140"]))
    assert code == 0 and doc["platform"]["isolation"]["state"] == "none"
    assert not [w for w in doc["warnings"] if w["code"] == "isolation_rule_update"]


def test_an_unreadable_rule_set_is_unknown_and_does_not_change_the_exit_code(repo):
    code, doc = _read("plan", repo, _registered(repo), FirewallCluster(fail_rules=True, vnets=["p20", "p140"]))
    assert code == 0 and doc["platform"]["isolation"]["state"] == "unknown"


def test_a_platform_without_the_rule_shows_absent(repo):
    code, doc = _read("plan", repo, _registered(repo), FirewallCluster(rules=[], vnets=["p20", "p140"]))
    assert code == 0 and doc["platform"]["isolation"]["state"] == "absent"


def test_the_text_output_names_the_update(repo):
    code, text = _read("plan", repo, _registered(repo), FirewallCluster(rules=_xproj(OLD), vnets=["p20", "p140"]), fmt="text")
    assert code == 0 and "PLATFORM isolation update" in text and "WARNING isolation_rule_update" in text


def test_a_first_run_without_a_token_reads_no_rules(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = FirewallCluster(rules=_xproj(OLD), vnets=[])
    code, doc = _read("plan", repo, manifest_with(repo), cluster)
    assert code == 0 and "platform" not in doc and cluster.rule_reads == 0


def test_the_api_client_reads_the_rules_with_one_get():
    seen = []

    def transport(url, headers):
        seen.append(url)
        return 200, {"data": _xproj(OLD)}
    reader = pr.ProxmoxRead({"PROXMOX_ENDPOINT": "https://192.0.2.1:8006", "PROXMOX_API_TOKEN": "SENTINEL-token"}, transport)
    assert reader.firewall_rules()[1]["source"] == OLD
    assert seen == ["https://192.0.2.1:8006/api2/json/cluster/firewall/rules"]


@pytest.mark.parametrize("operation", ["plan", "status"])
def test_a_partial_install_is_reported(repo, operation):  # AC-11: an inventory without its completion marker
    manifest = _registered(repo)
    (repo / "ansible/inventory/svc-07-secrets-manager.installed.json").unlink()
    (repo / "ansible/inventory/svc-07-secrets-manager.install-started.json").write_text("{}\n")  # this clone started the install
    code, doc = _read(operation, repo, manifest, FirewallCluster(rules=_xproj(pi.project_vlan_cidrs(prefix="10.0")), vnets=["p20", "p140"]))
    partial = [w for w in doc["warnings"] if w["code"] == "platform_service_partial"]
    assert [w["context"] for w in partial] == [{"service": "SVC-07", "inventory": "ansible/inventory/svc-07-secrets-manager.generated.yml"}]
    assert "--install-missing finishes it" in partial[0]["message"]


def test_a_finished_install_is_not_partial(repo):
    code, doc = _read("status", repo, _registered(repo), FirewallCluster(rules=_xproj(pi.project_vlan_cidrs(prefix="10.0")), vnets=["p20", "p140"]))
    assert not [w for w in doc["warnings"] if w["code"] == "platform_service_partial"]


@pytest.mark.parametrize("operation", ["plan", "status"])
def test_an_earlier_release_s_service_is_reported_as_legacy(repo, operation):  # an inventory, neither marker: apply adopts it
    manifest = _registered(repo)
    (repo / "ansible/inventory/svc-07-secrets-manager.installed.json").unlink()
    code, doc = _read(operation, repo, manifest, FirewallCluster(rules=_xproj(pi.project_vlan_cidrs(prefix="10.0")), vnets=["p20", "p140"]))
    assert [w["context"]["service"] for w in doc["warnings"] if w["code"] == "platform_service_legacy"] == ["SVC-07"]
    assert not [w for w in doc["warnings"] if w["code"] == "platform_service_partial"]
