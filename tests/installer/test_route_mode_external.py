"""PLATFORM_ROUTE_MODE: a workstation route managed outside thepudding (a VPN, a router).

`managed` (the default) is as before: apply adds the route to 10.<N>.0.0/16 via the Proxmox host, and the route check passes only
through that host. `external` (for example a Proxmox host behind OPNsense, reached through a VPN): the preflight and the route step
add no route and stop on none, the route check of every installer accepts any route, and once the platform's first guest is up
(SVC-07's primary, 10.<N>.20.10) a TCP connect to its SSH port proves that the route carries the platform; else apply stops with
`workstation_route_unreachable` and a remedy that names the VPN or router routing. The wizard writes the mode: `--route-mode`, else the
one in the file, else detected (a router or a non-Ethernet device toward the host: external).
"""
from __future__ import annotations
import io
import json
from pathlib import Path
import pytest
import cluster_env
import consumer_install as ci
import proxmox_discover as pd
import route_check as rc
from test_local_mode_install import EXPOSE, FIRST_RUN_ENV, FakeInstaller, apply, manifest_with, workstation_for
from test_local_mode_registration import FakeCluster, repo  # noqa: F401
from test_workstation_network import Desk

EXTERNAL = "PLATFORM_ROUTE_MODE=external\n"
NO_ROUTE = staticmethod(lambda _e, v: (False, f"no route to 10.0.{v}.1 (VLAN {v})"))


class Reach:
    """The TCP probe: answers ``ok`` and records what it was asked."""
    def __init__(self, ok=True, detail="timed out"):
        self.ok, self.detail, self.calls = ok, detail, []

    def __call__(self, host, port):
        self.calls.append((host, port))
        return (True, "") if self.ok else (False, self.detail)


def _apply(repo, manifest, cluster, installer, reach, *, desk=None, env=FIRST_RUN_ENV + EXTERNAL, setup=False):
    """``setup``: the one-time workstation setup was run (the helper and the DNS forwarder, needed for an ``expose`` block's DNS)."""
    (repo / "cluster.dev.env").write_text(env)
    ws = workstation_for(repo, sudo=setup, desk=desk or Desk(nm="denied", helper="ok" if setup else "missing"))
    import consumer_apply as ca
    from test_local_mode_install import TODAY, FakeRunner, facts_doc, result_of
    out = io.StringIO()
    code = ca.run_apply(manifest, "cluster.dev.env", "json", 2, out=out, runner=FakeRunner(facts=facts_doc()), state_dir=repo / ".apply-state",
                        repo_root=repo, probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY, install_missing=True, installer=installer,
                        route_probe=NO_ROUTE.__func__, workstation=ws, environ={"PATH": "/usr/bin"}, reach_probe=reach)
    return code, result_of(out.getvalue()), ws


# --- the key ------------------------------------------------------------------------------------------------------------------------------------


def test_absent_is_managed_and_external_is_read():
    assert cluster_env.resolve_route_mode({}) == "managed"
    assert cluster_env.resolve_route_mode({"PLATFORM_ROUTE_MODE": "external"}) == "external"


def test_another_value_is_refused_naming_the_key_never_the_value():
    with pytest.raises(cluster_env.ValidationError, match="PLATFORM_ROUTE_MODE must be one of managed, external") as exc:
        cluster_env.resolve_route_mode({"PLATFORM_ROUTE_MODE": "vpn-SENTINEL"})
    assert "SENTINEL" not in str(exc.value)


def test_apply_with_an_invalid_mode_stops_before_anything(repo):
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = _apply(repo, manifest_with(repo), cluster, installer, Reach(), env=FIRST_RUN_ENV + "PLATFORM_ROUTE_MODE=vpn\n")
    assert code == 2 and doc["errors"][0]["code"] == "cluster_env_invalid" and installer.calls == []


# --- the route check of every installer (route_check.py) ----------------------------------------------------------------------------------


def test_external_accepts_a_route_through_a_tunnel_or_a_router():
    tunnel = [{"dst": "10.2.20.1", "dev": "wg0", "prefsrc": "172.16.200.2"}]
    ok, message = rc.evaluate_external(tunnel, 20, 2)
    assert ok and "dev wg0" in message and "PLATFORM_ROUTE_MODE=external" in message
    ok, message = rc.evaluate_external([{"dst": "10.2.20.1", "gateway": "192.168.1.1", "dev": "eth0"}], 20, 2)
    assert ok and "via 192.168.1.1" in message


def test_external_without_any_route_fails_and_names_the_vpn_routing():
    ok, message = rc.evaluate_external([], 20, 2)
    assert not ok and "10.2.0.0/16" in message and "VPN or router" in message


def test_managed_still_requires_the_proxmox_host_as_next_hop():
    ok, _ = rc.evaluate([{"dst": "10.2.20.1", "dev": "wg0", "prefsrc": "172.16.200.2"}], 20, "172.16.2.10", 2, covering=[])
    assert not ok


def test_the_cli_in_external_mode_needs_no_lan_address_and_passes_a_tunnel_route(tmp_path, monkeypatch, capsys):
    env = tmp_path / "c.env"
    env.write_text("PLATFORM_INDEX=2\nPLATFORM_ROUTE_MODE=external\n")
    monkeypatch.setattr(rc, "route_get", lambda addr: [{"dst": addr, "dev": "wg0"}])
    assert rc._main(["--env-file", str(env), "--vlan", "20"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    env.write_text("PLATFORM_INDEX=2\n")  # managed: the LAN address is still required
    assert rc._main(["--env-file", str(env), "--vlan", "20"]) == 2


# --- apply ----------------------------------------------------------------------------------------------------------------------------------


def test_external_adds_no_route_stops_on_none_and_checks_the_first_guest_after_svc07(repo):
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    reach = Reach()
    desk = Desk(nm="denied", helper="missing")  # neither path could add a route: managed mode would stop at the preflight
    code, doc, _ = _apply(repo, manifest_with(repo), cluster, installer, reach, desk=desk)
    assert code == 0, doc.get("errors")
    assert doc["workstation"]["route"]["path"] == "external" and doc["workstation"]["route"]["changed"] is False
    assert reach.calls == [("10.0.20.10", 22)], "probed once, on SVC-07's primary"
    assert "svc-07-bootstrap.yml" in installer.order()
    assert not any(c[0] == "nmcli" and ("modify" in c or "reapply" in c) for c in desk.calls), "no NetworkManager change"
    assert not any("route-add" in c for c in desk.calls), "no route was added through the helper"


def test_an_unreachable_platform_stops_after_svc07_with_the_vpn_remedy(repo):
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = _apply(repo, manifest_with(repo, EXPOSE), cluster, installer, Reach(ok=False, detail="timed out"), setup=True)
    (err,) = doc["errors"]
    assert code == 2 and err["code"] == "workstation_route_unreachable" and err["retryable"] is True
    assert "10.0.20.10:22" in err["message"] and "timed out" in err["message"]
    assert "VPN or router" in err["remedy"]["description"] and "10.0.0.0/16" in err["remedy"]["description"]
    assert err["remedy"]["command"].startswith("ip route get 10.0.20.10")
    assert err["context"]["workstation_steps"] == "route: external"
    order = installer.order()
    assert order[-1] == "svc-07-bootstrap.yml", "stopped right after the first guest, before the next install"
    assert doc["mutated"] is True


def test_on_a_rerun_with_svc07_installed_the_probe_comes_before_any_install(repo):
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, _, _ = _apply(repo, manifest_with(repo), cluster, installer, Reach())
    assert code == 0
    installer2 = FakeInstaller(repo, cluster)
    reach = Reach(ok=False)
    env = (repo / "cluster.dev.env").read_text()
    code, doc, _ = _apply(repo, manifest_with(repo, EXPOSE), cluster, installer2, reach, env=env, setup=True)
    assert code == 2 and doc["errors"][0]["code"] == "workstation_route_unreachable"
    assert installer2.calls == [] and reach.calls == [("10.0.20.10", 22)]


def test_managed_mode_is_unchanged_and_never_probes(repo):
    cluster = FakeCluster()
    reach = Reach(ok=False)
    code, doc, _ = _apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), reach, env=FIRST_RUN_ENV,
                          desk=Desk(nm="denied", helper="missing"))
    assert code == 2 and doc["errors"][0]["code"] == "workstation_route_missing" and reach.calls == []


def test_the_default_probe_is_a_tcp_connect_with_retries():
    calls = []

    class Conn:
        def close(self):
            calls.append("closed")

    def refuse(addr, timeout):
        calls.append(addr)
        raise TimeoutError()

    ok, detail = ci.default_reach_probe("10.2.20.10", 22, attempts=3, connect=refuse, sleep=lambda _s: None)
    assert not ok and detail == "timed out" and calls == [("10.2.20.10", 22)] * 3
    calls.clear()
    assert ci.default_reach_probe("10.2.20.10", 22, connect=lambda addr, timeout: Conn(), sleep=lambda _s: None) == (True, "")
    assert calls == ["closed"]


# --- the wizard ------------------------------------------------------------------------------------------------------------------------------


def _sys(tmp_path, dev, kind):
    path = tmp_path / "sys" / "class" / "net" / dev
    path.mkdir(parents=True)
    (path / "type").write_text(f"{kind}\n")
    return tmp_path


def test_the_wizard_detects_a_router_or_a_tunnel_as_external_and_a_lan_host_as_managed(tmp_path):
    assert pd.choose_route_mode([{"dst": "172.16.2.10", "gateway": "192.168.1.1", "dev": "eth0"}], "172.16.2.10")[0] == "external"
    root = _sys(tmp_path / "a", "wg0", 65534)
    mode, reason = pd.choose_route_mode([{"dst": "172.16.2.10", "dev": "wg0", "prefsrc": "172.16.200.2"}], "172.16.2.10", root)
    assert mode == "external" and "wg0" in reason
    root = _sys(tmp_path / "b", "enp86s0", 1)
    assert pd.choose_route_mode([{"dst": "192.168.0.69", "dev": "enp86s0"}], "192.168.0.69", root)[0] == "managed"
    assert pd.choose_route_mode([{"dst": "192.168.0.69", "dev": "unknown0"}], "192.168.0.69", tmp_path / "none")[0] == "managed"


def test_the_wizard_writes_the_mode_keeps_it_and_the_option_wins(tmp_path):
    from test_proxmox_discover import FakeHost
    home = tmp_path
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAA test\n")
    env_file = home / "cluster.dev.env"
    report: dict = {}
    pd.discover(host="192.0.2.10", domain="lab.example.test", env_file=env_file, runner=FakeHost(), ssh_dir=home / ".ssh", out=io.StringIO(),
                report=report, persistence=lambda _v: {"persistent": True, "reason": "x"}, resolver_root=tmp_path / "r",
                route_mode="external")
    assert "PLATFORM_ROUTE_MODE=external" in env_file.read_text() and report["route_mode_reason"] == "--route-mode"
    report = {}
    pd.discover(host="192.0.2.10", domain="lab.example.test", env_file=env_file, runner=FakeHost(), ssh_dir=home / ".ssh", out=io.StringIO(),
                report=report, persistence=lambda _v: {"persistent": True, "reason": "x"}, resolver_root=tmp_path / "r")
    assert report["route_mode"] == "external" and report["route_mode_reason"].startswith("kept from")
