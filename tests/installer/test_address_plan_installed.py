"""The installed platform is the authority for its index (spec: platform-address-plan, phase 5; R7, AC-6), and the gate opens with it.

* ``ProxmoxRead.vnet_subnets("p20")`` reads the shared-services subnet (``GET /cluster/sdn/vnets/p20/subnets``, read-only).
* ``plan`` and ``apply`` stop with ``platform_index_mismatch`` (exit 2, not retryable, operator remedy) when that subnet is not
  ``10.<N>.20.0/24`` for the env file's N, before anything runs; they pass when they agree, on a bare host (no ``p20``) and without a
  token (first run): a fresh platform.
* Fail closed (owner, per AGENTS.md): with a token, a ``p20`` read that fails stops ``apply`` with ``platform_index_unverified`` (exit 8,
  retryable, retry remedy) unless the VNet list shows no ``p20``; ``plan`` and ``status`` report it as a warning and keep their exit code.
* Owner decision: the gate opens to 0-255 in the same change as the check, never one without the other.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_snapshot as snap  # noqa: E402
import consumer_apply as ca  # noqa: E402
import proxmox_read as pr  # noqa: E402
import test_local_mode_install as t  # noqa: E402
import test_local_mode_registration as reg  # noqa: E402


class SubnetCluster(reg.FakeCluster):
    """A fake cluster whose p20 has the given subnets (``None``: the read fails)."""

    def __init__(self, p20=("10.0.20.0/24",), **kw):
        super().__init__(**kw)
        self.p20, self.subnet_reads = p20, []

    def vnet_subnets(self, vnet):
        self.subnet_reads.append(vnet)
        if self.p20 is None:
            raise pr.ProxmoxReadError(f"GET /cluster/sdn/vnets/{vnet}/subnets answered 500")
        return list(self.p20)


def _repo(tmp_path, monkeypatch, index: int | None):
    monkeypatch.chdir(tmp_path)
    root = snap._repo(tmp_path)
    if index is not None:
        env = root / "cluster.dev.env"
        env.write_text(env.read_text(encoding="utf-8") + f"PLATFORM_INDEX={index}\n", encoding="utf-8")
    return root


def _plan(root, cluster):
    out = io.StringIO()
    code = ca.run_read("plan", t.manifest_with(root), "cluster.dev.env", "json", False, 2, out=out, state_dir=root / ".apply-state",
                       repo_root=root, proxmox=cluster, today=reg.TODAY)
    return code, json.loads(out.getvalue())


# --- the read -----------------------------------------------------------------------------------------------------------------------------

def test_the_reader_gets_the_p20_subnets_with_one_get():
    calls = []

    def transport(url, headers):
        calls.append(url)
        return 200, {"data": [{"subnet": "zone1-10.1.20.0-24", "cidr": "10.1.20.0/24", "gateway": "10.1.20.1", "type": "subnet"}]}

    reader = pr.ProxmoxRead({"PROXMOX_ENDPOINT": "https://192.0.2.5:8006", "PROXMOX_API_TOKEN": "t"}, transport=transport)
    assert reader.vnet_subnets("p20") == ["10.1.20.0/24"]
    assert calls == ["https://192.0.2.5:8006/api2/json/cluster/sdn/vnets/p20/subnets"]


def test_the_reader_takes_the_cidr_from_the_subnet_id_when_cidr_is_absent():
    reader = pr.ProxmoxRead({"PROXMOX_ENDPOINT": "https://192.0.2.5:8006", "PROXMOX_API_TOKEN": "t"},
                            transport=lambda u, h: (200, {"data": [{"subnet": "zone1-10.0.20.0-24"}]}))
    assert reader.vnet_subnets("p20") == ["10.0.20.0/24"]


def test_a_refused_read_is_an_error():
    reader = pr.ProxmoxRead({"PROXMOX_ENDPOINT": "https://192.0.2.5:8006", "PROXMOX_API_TOKEN": "t"}, transport=lambda u, h: (403, None))
    with pytest.raises(pr.ProxmoxReadError):
        reader.vnet_subnets("p20")


# --- AC-6: plan --------------------------------------------------------------------------------------------------------------------------

def test_plan_stops_when_the_installed_platform_has_another_index(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, 1)
    code, doc = _plan(root, SubnetCluster(p20=("10.0.20.0/24",)))
    assert code == 2
    err = doc["errors"][0]
    assert err["code"] == "platform_index_mismatch"
    assert "10.0.20.0/24" in err["message"] and "PLATFORM_INDEX=0" in err["message"]


@pytest.mark.parametrize("index, p20", [(1, ("10.1.20.0/24",)), (None, ("10.0.20.0/24",)), (0, ("10.0.20.0/24",)), (1, ())])
def test_plan_passes_when_they_agree_and_on_a_bare_host(tmp_path, monkeypatch, index, p20):
    root = _repo(tmp_path, monkeypatch, index)
    code, doc = _plan(root, SubnetCluster(p20=p20))
    assert code == 0 and doc["errors"] == [], doc["errors"]


def test_an_env_file_without_the_index_on_a_platform_with_index_1_stops(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, None)
    code, doc = _plan(root, SubnetCluster(p20=("10.1.20.0/24",)))
    assert code == 2 and doc["errors"][0]["code"] == "platform_index_mismatch" and "PLATFORM_INDEX=1" in doc["errors"][0]["message"]


# --- AC-6: apply -------------------------------------------------------------------------------------------------------------------------

def test_apply_stops_before_anything_runs_when_the_index_disagrees(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, 1)
    cluster = SubnetCluster(p20=("10.0.20.0/24",))
    installer = t.FakeInstaller(root, cluster)
    code, doc, _ = t.apply(root, t.manifest_with(root), cluster, installer, sudo=False)
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "platform_index_mismatch"
    assert err["retryable"] is False and err["remedy"]["kind"] == "operator" and "PLATFORM_INDEX=0" in err["remedy"]["description"]
    assert err["context"] == {"installed_subnet": "10.0.20.0/24", "expected_subnet": "10.1.20.0/24"}
    assert installer.calls == []


def test_apply_reads_the_subnet_once_and_only_p20(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, 1)
    cluster = SubnetCluster(p20=("10.1.20.0/24",))
    t.apply(root, t.manifest_with(root), cluster, t.FakeInstaller(root, cluster), sudo=False)
    assert cluster.subnet_reads == ["p20"]


# --- the gate opens with the check (owner decision) ----------------------------------------------------------------------------------------

def test_apply_and_plan_accept_every_index_now_that_the_installed_index_is_checked():
    assert ca.SUPPORTED_PLATFORM_INDEXES == tuple(range(256))


def test_apply_with_index_1_names_the_platform_s_route_in_the_remedy(tmp_path, monkeypatch):  # LM-NET-01 with N = 1 (R12)
    root = _repo(tmp_path, monkeypatch, 1)
    cluster = SubnetCluster(p20=())
    installer = t.FakeInstaller(root, cluster)
    code, doc, _ = t.apply(root, t.manifest_with(root), cluster, installer,
                           route=lambda _e, v: (False, f"VLAN {v}: traffic goes via 192.168.0.1"), sudo=False)
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "workstation_route_missing"
    assert doc["workstation"]["route"]["target"] == "10.1.0.0/16"
    assert doc["workstation"]["route"]["manual"].startswith("sudo ip route add 10.1.0.0/16 via ")
    assert installer.calls == []


def test_apply_with_index_1_runs_the_installers(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, 1)
    cluster = SubnetCluster(p20=())
    installer = t.FakeInstaller(root, cluster)
    code, doc, _ = t.apply(root, t.manifest_with(root), cluster, installer, sudo=False)
    assert not [e for e in doc.get("errors", []) if e["code"] in ("cluster_env_invalid", "platform_index_mismatch")], doc.get("errors")
    assert installer.calls, "the installers run for an index the infrastructure builds"


def test_the_new_code_is_in_both_result_schemas():
    for name in ("consumer-apply-result.schema.json", "consumer-plan-result.schema.json"):
        schema = json.loads((Path(ca.__file__).parent / name).read_text(encoding="utf-8"))
        assert "platform_index_mismatch" in json.dumps(schema), name


# --- fail closed (owner decision on !256) --------------------------------------------------------------------------------------------------

class UnreadableCluster(SubnetCluster):
    """The p20 subnet read fails; ``vnets`` says whether p20 exists (``fail_vnets``: that read fails too)."""

    def __init__(self, vnets=("p20",), fail_vnets=False):
        super().__init__(p20=None, vnets=vnets, fail=fail_vnets)


@pytest.mark.parametrize("cluster", [UnreadableCluster(), UnreadableCluster(fail_vnets=True)], ids=["p20-listed", "vnets-unreadable"])
def test_apply_stops_retryably_when_p20_cannot_be_read(tmp_path, monkeypatch, cluster):
    root = _repo(tmp_path, monkeypatch, 1)
    installer = t.FakeInstaller(root, cluster)
    code, doc, _ = t.apply(root, t.manifest_with(root), cluster, installer, sudo=False)
    err = doc["errors"][0]
    assert code == 8 and err["code"] == "platform_index_unverified"
    assert err["retryable"] is True and err["remedy"]["kind"] == "retry" and err["remedy"]["description"]
    assert installer.calls == []


def test_apply_continues_on_a_fresh_platform_without_p20(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, 1)
    cluster = UnreadableCluster(vnets=())
    installer = t.FakeInstaller(root, cluster)
    code, doc, _ = t.apply(root, t.manifest_with(root), cluster, installer, sudo=False)
    assert not [e for e in doc.get("errors", []) if e["code"] in ("platform_index_unverified", "platform_index_mismatch")], doc.get("errors")
    assert installer.calls


def test_apply_continues_without_a_token(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, 1)
    env = root / "cluster.dev.env"
    env.write_text("".join(l + "\n" for l in env.read_text(encoding="utf-8").splitlines() if not l.startswith("PROXMOX_API_TOKEN")),
                   encoding="utf-8")
    cluster = UnreadableCluster()
    assert ca.index_check({}, cluster, 1) is None
    code, doc, _ = t.apply(root, t.manifest_with(root), cluster, t.FakeInstaller(root, cluster), sudo=False, install_missing=True)
    assert not [e for e in doc.get("errors", []) if e["code"] in ("platform_index_unverified", "platform_index_mismatch")], doc.get("errors")
    assert cluster.subnet_reads == []


def test_plan_reports_an_unreadable_p20_as_a_warning_and_keeps_its_exit_code(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, 1)
    code, doc = _plan(root, UnreadableCluster())
    assert code == 0 and doc["errors"] == []
    assert [w["code"] for w in doc["warnings"]] == ["platform_index_unverified"]


def test_plan_on_a_fresh_platform_has_no_warning(tmp_path, monkeypatch):
    root = _repo(tmp_path, monkeypatch, 1)
    code, doc = _plan(root, UnreadableCluster(vnets=()))
    assert code == 0 and doc["warnings"] == []
