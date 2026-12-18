"""The duplicate-gateway check in ``status`` (spec: platform-address-plan, phase 6; R14, R15, AC-9).

Over root SSH on the Proxmox host, read-only: the host's own MACs (``ip -j link show``), then ``arping`` on ``p20`` from and to the
platform's gateway ``10.<N>.20.1`` (never ``-D``). Replies from the host's own MACs are dropped; any other reply is ``found`` with the
MAC(s) and the warning ``address_plan_collision``; a missing ``arping``, a missing ``p20``, a failed SSH or no host address is
``unknown``, never ``none``. ``status`` reports it as ``platform.address_plan``; its exit code does not change (drift is data).
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_check as apc  # noqa: E402
import consumer_apply as ca  # noqa: E402
import test_local_mode_install as t  # noqa: E402
import test_local_mode_registration as reg  # noqa: E402

OWN = "bc:24:11:00:00:01"
LINKS = json.dumps([{"ifname": "vmbr0", "address": "bc:24:11:00:00:09"}, {"ifname": "vmbr0v20", "address": OWN},
                    {"ifname": "p20", "address": OWN}, {"ifname": "lo", "address": "00:00:00:00:00:00"}])
ENV = {"PROXMOX_HOST_LAN_IP": "192.0.2.69", "PROXMOX_SSH_PUBLIC_KEY_FILE": "/home/op/.ssh/id_ed25519.pub"}


def _arping(*macs, gateway="10.1.20.1"):
    lines = [f"ARPING {gateway} from {gateway} p20"] + [f"Unicast reply from {gateway} [{m.upper()}]  0.580ms" for m in macs]
    return 0 if macs else 1, "\n".join(lines + [f"Sent 3 probes (1 broadcast(s))", f"Received {len(macs)} response(s)"]) + "\n"


class FakeSsh:
    def __init__(self, arping=(1, ""), links=(0, LINKS)):
        self.answers, self.calls = {"ip": links, "arping": arping}, []

    def __call__(self, argv):
        self.calls.append(list(argv))
        remote = argv[-1]
        return self.answers["ip" if remote.startswith("ip ") else "arping"]


def test_only_the_host_s_own_macs_answer_none():
    ssh = FakeSsh(arping=_arping(OWN))
    assert apc.check(ENV, 1, run=ssh) == {"index": 1, "block": "10.1.0.0/16", "duplicate_gateway": "none", "macs": []}


def test_a_foreign_mac_is_found():
    ssh = FakeSsh(arping=_arping(OWN, "52:54:00:12:34:56"))
    result = apc.check(ENV, 1, run=ssh)
    assert result["duplicate_gateway"] == "found" and result["macs"] == ["52:54:00:12:34:56"]


def test_no_reply_is_none():
    assert apc.check(ENV, 1, run=FakeSsh(arping=_arping()))["duplicate_gateway"] == "none"


@pytest.mark.parametrize("arping", [(127, "bash: line 1: arping: command not found\n"), (2, "arping: unknown iface p20\n"),
                                    (255, "")], ids=["no-arping", "no-p20", "ssh-failed"])
def test_a_check_that_cannot_run_is_unknown(arping):
    result = apc.check(ENV, 1, run=FakeSsh(arping=arping))
    assert result["duplicate_gateway"] == "unknown" and result["reason"]


def test_an_unreadable_link_list_is_unknown():
    assert apc.check(ENV, 1, run=FakeSsh(links=(255, "")))["duplicate_gateway"] == "unknown"


def test_without_a_host_address_nothing_runs_and_the_result_is_unknown():
    ssh = FakeSsh()
    assert apc.check({}, 1, run=ssh)["duplicate_gateway"] == "unknown" and ssh.calls == []


def test_the_commands_are_read_only_arp_from_and_to_the_platform_gateway():  # R15, AC-9
    ssh = FakeSsh(arping=_arping(OWN))
    apc.check(ENV, 1, run=ssh)
    remotes = [c[-1] for c in ssh.calls]
    assert remotes == ["ip -j link show", "arping -c 3 -w 3 -I p20 -s 10.1.20.1 10.1.20.1"]
    assert all("-D" not in r.split() for r in remotes)
    for call in ssh.calls:
        assert call[:2] == ["ssh", "-o"] and "BatchMode=yes" in call and call[-2] == "root@192.0.2.69"
        assert call[call.index("-i") + 1] == "/home/op/.ssh/id_ed25519", "the private key of the env file's public key"


def test_index_0_probes_10_0_20_1():
    ssh = FakeSsh(arping=_arping(OWN, gateway="10.0.20.1"))
    assert apc.check(ENV, 0, run=ssh)["block"] == "10.0.0.0/16"
    assert ssh.calls[-1][-1] == "arping -c 3 -w 3 -I p20 -s 10.0.20.1 10.0.20.1"


# --- status ---------------------------------------------------------------------------------------------------------------------------------

from test_plan_platform_isolation import FirewallCluster, Readers, _registered, _xproj, repo  # noqa: E402,F401 (fixture)

import consumer_plan as cp  # noqa: E402
import platform_isolation as pi  # noqa: E402


def _status(repo, check=None, operation="status"):
    out = io.StringIO()
    readers = Readers({"vlan_id": 140, "database": {"guest": True}, "secrets": {"policy": True, "approle": True}, "workload": {"guest": True}})
    cluster = FirewallCluster(rules=_xproj(",".join(pi.project_vlan_cidrs(prefix="10.0"))), vnets=["p20", "p140"])
    code = ca.run_read(operation, _registered(repo), "cluster.dev.env", "json", False, 2, out=out, runner=readers, state_dir=repo / ".apply-state",
                       repo_root=repo, proxmox=cluster, today=reg.TODAY, address_check=check)
    doc = json.loads(out.getvalue())
    assert cp.validate_plan(doc) == [], cp.validate_plan(doc)
    return code, doc


FOUND = {"index": 0, "block": "10.0.0.0/16", "duplicate_gateway": "found", "macs": ["52:54:00:12:34:56"]}


def test_status_reports_the_address_plan_and_warns_on_a_collision_without_changing_its_exit_code(repo):
    base_code, base = _status(repo)
    code, doc = _status(repo, check=lambda env, n: dict(FOUND, index=n))
    assert code == base_code
    assert doc["platform"]["address_plan"] == FOUND
    warning = [w for w in doc["warnings"] if w["code"] == "address_plan_collision"]
    assert warning and "52:54:00:12:34:56" in warning[0]["message"] and "PLATFORM_INDEX" in warning[0]["message"]
    assert "address_plan" not in (base.get("platform") or {})


@pytest.mark.parametrize("state", ["none", "unknown"])
def test_status_with_none_or_unknown_has_no_warning(repo, state):
    view = {"index": 0, "block": "10.0.0.0/16", "duplicate_gateway": state, "macs": []}
    if state == "unknown":
        view["reason"] = "arping is not installed on the host (package iputils-arping)"
    code, doc = _status(repo, check=lambda env, n: view)
    assert doc["platform"]["address_plan"] == view
    assert not [w for w in doc["warnings"] if w["code"] == "address_plan_collision"]


def test_plan_does_not_run_the_check(repo):
    calls = []
    _status(repo, check=lambda env, n: calls.append(n) or FOUND, operation="plan")
    assert calls == []


def test_the_cli_wires_the_real_check_for_status(monkeypatch):
    seen = {}
    monkeypatch.setattr(ca, "run_read", lambda *a, **kw: seen.update(kw) or 0)
    ca.main(["status", "--manifest", "m.yml", "--cluster-env", "c.env"])
    assert seen.get("address_check") is apc.check


# --- workstation-networking R19: status shows this workstation's part, read-only ----------------------------------------------


def test_status_reports_the_workstation_read_only_and_valid(repo):  # noqa: F811
    from test_workstation_network import Desk
    import workstation_network as wn
    desk = Desk(nm="managed", helper="missing")
    out = io.StringIO()
    readers = Readers({"vlan_id": 140, "database": {"guest": True}, "secrets": {"policy": True, "approle": True}, "workload": {"guest": True}})
    cluster = FirewallCluster(rules=_xproj(",".join(pi.project_vlan_cidrs(prefix="10.0"))), vnets=["p20", "p140"])
    ws = wn.Workstation(run=desk, home=repo)
    code = ca.run_read("status", _registered(repo), "cluster.dev.env", "json", False, 2, out=out, runner=readers,
                       state_dir=repo / ".apply-state", repo_root=repo, proxmox=cluster, today=reg.TODAY,
                       workstation_check=lambda env: ws.status(env, route_probe=lambda _e, _v: (True, "ok")))
    doc = json.loads(out.getvalue())
    assert code == 0 and cp.validate_plan(doc) == []
    assert doc["workstation"] == {"route": {"reaches": True, "message": "ok", "path": "nm", "persistent": True},
                                  "ssh_pin": {"present": False}, "dns": {"path": "announced", "files_current": False, "resolves": False},
                                  "helper": "missing"}
    assert not any("modify" in c or "reapply" in c for c in desk.calls) and not (repo / ".ssh" / "config").exists()
