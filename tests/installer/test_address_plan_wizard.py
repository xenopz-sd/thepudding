"""The wizard chooses the platform index and checks the platform domain (spec: platform-address-plan, phase 5; R11, R13, AC-8).

* ``--platform-index`` wins; an existing ``PLATFORM_INDEX`` in the env file is kept; otherwise the lowest index that is not taken.
* Taken (owner decision): a route of the workstation's main table lies inside ``10.<N>.0.0/16`` (any prefix length), whatever its
  gateway, or covers addresses inside it from a wider prefix (the default route excepted) through a gateway other than this host.
* The index is always written, so a re-run keeps it; the result reports ``platform_index`` and ``platform_index_reason``.
* A domain the workstation already resolves through another address (``/etc/resolver/<domain>``, a systemd-resolved drop-in) is
  refused: two platforms need two domains.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

import cluster_env
import cluster_env_wizard as wiz
import proxmox_discover as pd
import test_proxmox_discover as tpd
from test_proxmox_discover import home  # noqa: F401 (the fixture)

HOST = tpd.HOST
#: The fake host has both prerequisites: the report says so and nothing was installed (host-prerequisites-auto-install R7); the
#: workstation keeps its route over a reboot (workstation-networking R22, injected below).
PRESENT = {"host_prerequisites": {"checked": ["sudo", "iputils-arping"], "missing": [], "installed": [], "replaced": [],
                                  "refreshed": False, "warnings": [], "action": "none"},
           "workstation": {"route_persistent": True, "reason": "NetworkManager manages enp86s0"}}



def _without_route_mode(report: dict) -> dict:
    """The report minus the route mode (PLATFORM_ROUTE_MODE, test_route_mode_external.py); these hosts are on the LAN: managed."""
    assert report.get("route_mode") == "managed", report.get("route_mode_reason")
    return {k: v for k, v in report.items() if k not in ("route_mode", "route_mode_reason", "dns_mode", "dns_mode_reason", "admin_source_cidr",
                                                              "admin_source_cidr_reason", "sdn_bridge", "egress_interface")}

def _kept(_values):
    return {"persistent": True, "reason": "NetworkManager manages enp86s0"}


def _routes(*items):
    return list(items)


# --- the choice (pure) ---------------------------------------------------------------------------------------------------------------------

def test_a_workstation_without_platform_routes_gets_index_0():
    n, reason = pd.choose_platform_index(_routes({"dst": "default", "gateway": "192.168.0.1"}, {"dst": "192.168.0.0/24", "dev": "eth0"}), HOST)
    assert n == 0 and "10.0.0.0/16" in reason


@pytest.mark.parametrize("route", [{"dst": "10.0.20.0/24", "gateway": "192.168.0.107"}, {"dst": "10.0.0.0/16", "gateway": "192.168.0.107"},
                                   {"dst": "10.0.20.0/24", "gateway": HOST}, {"dst": "10.0.100.7", "dev": "wg0"}])
def test_a_route_inside_the_block_takes_the_index_whatever_its_gateway(route):
    n, reason = pd.choose_platform_index(_routes({"dst": "default", "gateway": "192.168.0.1"}, route), HOST)
    assert n == 1
    assert reason.startswith("10.0.0.0/16: route ") and route["dst"] in reason


def test_a_wider_route_through_another_host_takes_every_block_it_covers():
    n, reason = pd.choose_platform_index(_routes({"dst": "10.0.0.0/15", "gateway": "192.168.0.107"}), HOST)
    assert n == 2 and "10.0.0.0/15" in reason


def test_a_wider_route_through_this_host_does_not_take_the_index():
    n, _ = pd.choose_platform_index(_routes({"dst": "10.0.0.0/8", "gateway": HOST}), HOST)
    assert n == 0


def test_the_default_route_takes_nothing():
    assert pd.choose_platform_index(_routes({"dst": "default", "gateway": "10.0.0.1"}), HOST)[0] == 0


def test_no_free_index_is_refused():
    with pytest.raises(pd.DiscoverError, match="no free platform index"):
        pd.choose_platform_index(_routes({"dst": "10.0.0.0/8", "gateway": "192.168.0.107"}), HOST)


# --- the resolver check (R11) --------------------------------------------------------------------------------------------------------------

def test_a_macos_resolver_file_for_another_address_is_a_conflict(tmp_path):
    (tmp_path / "etc" / "resolver").mkdir(parents=True)
    (tmp_path / "etc" / "resolver" / "lab.example.test").write_text("nameserver 10.0.20.25\n")
    assert "10.0.20.25" in pd.resolver_conflict("lab.example.test", "10.1.20.25", tmp_path)
    assert pd.resolver_conflict("lab.example.test", "10.0.20.25", tmp_path) is None
    assert pd.resolver_conflict("other.example.test", "10.1.20.25", tmp_path) is None


def test_a_systemd_resolved_drop_in_for_another_address_is_a_conflict(tmp_path):
    drop = tmp_path / "etc" / "systemd" / "resolved.conf.d"
    drop.mkdir(parents=True)
    (drop / "pudding.conf").write_text("[Resolve]\nDNS=10.0.20.25#lab.example.test\nDomains=~lab.example.test\n")
    assert "10.0.20.25" in pd.resolver_conflict("lab.example.test", "10.1.20.25", tmp_path)
    assert pd.resolver_conflict("lab.example.test", "10.0.20.25", tmp_path) is None
    assert pd.resolver_conflict("lab2.example.test", "10.1.20.25", tmp_path) is None


def test_no_resolver_files_is_no_conflict(tmp_path):
    assert pd.resolver_conflict("lab.example.test", "10.1.20.25", tmp_path) is None


# --- discover writes the index ------------------------------------------------------------------------------------------------------------

class RoutedHost(tpd.FakeHost):
    """The fake host, and a workstation routing table for ``ip -j route show``."""

    def __init__(self, routes, **kw):
        super().__init__(**kw)
        self.routes = routes

    def __call__(self, argv, env=None):
        if list(argv)[:4] == ["ip", "-j", "route", "show"]:
            self.calls.append((list(argv), None))
            return 0, json.dumps(self.routes)
        return super().__call__(argv, env)


def _run(home, fake, env_file=None, **kw):
    report: dict = {}
    kw.setdefault("persistence", _kept)
    values, path, text = tpd.run(home, fake, env_file=env_file, resolver_root=home, report=report, **kw)
    return values, path, text, report


def test_discover_writes_the_chosen_index_and_reports_why(home):  # AC-8
    fake = RoutedHost([{"dst": "10.0.0.0/16", "gateway": "192.168.0.107"}])
    values, path, text, report = _run(home, fake)
    assert cluster_env.load_env_file(str(path))["PLATFORM_INDEX"] == "1"
    assert _without_route_mode(report) == {"platform_index": 1, "platform_index_reason": "10.0.0.0/16: route 10.0.0.0/16 via 192.168.0.107", **PRESENT}
    assert "Platform index 1" in text


def test_discover_writes_index_0_too_so_a_re_run_keeps_it(home):
    _, path, _, report = _run(home, RoutedHost([]))
    assert cluster_env.load_env_file(str(path))["PLATFORM_INDEX"] == "0" and report["platform_index"] == 0


def test_an_existing_index_in_the_env_file_is_kept(home):  # AC-8
    path = home / "cluster.dev.env"
    path.write_text("PLATFORM_INDEX=3\n")
    fake = RoutedHost([{"dst": "10.3.0.0/16", "gateway": HOST}])
    _, path, _, report = _run(home, fake, env_file=path)
    text = path.read_text()
    assert text.count("PLATFORM_INDEX=") == 1 and "PLATFORM_INDEX=3" in text
    assert _without_route_mode(report) == {"platform_index": 3, "platform_index_reason": f"kept from {path}", **PRESENT}
    assert not any(a[:4] == ["ip", "-j", "route", "show"] for a, _ in fake.calls), "a kept index reads no routes"


def test_the_option_wins_over_the_env_file_and_the_routes(home):  # AC-8
    path = home / "cluster.dev.env"
    path.write_text("PLATFORM_INDEX=3\n")
    _, path, _, report = _run(home, RoutedHost([{"dst": "10.5.0.0/16", "gateway": "192.168.0.107"}]), env_file=path, platform_index=5)
    assert "PLATFORM_INDEX=5" in path.read_text() and _without_route_mode(report) == {"platform_index": 5, "platform_index_reason": "--platform-index", **PRESENT}


def test_an_invalid_option_is_refused(home):
    with pytest.raises(cluster_env.ValidationError, match="PLATFORM_INDEX"):
        _run(home, RoutedHost([]), platform_index=256)


def test_a_domain_resolved_elsewhere_is_refused_before_the_file_is_written(home):  # R11, AC-8
    (home / "etc" / "resolver").mkdir(parents=True)
    (home / "etc" / "resolver" / "lab.example.test").write_text("nameserver 10.0.20.25\n")
    with pytest.raises(pd.DiscoverError, match="lab.example.test"):
        _run(home, RoutedHost([{"dst": "10.0.0.0/16", "gateway": "192.168.0.107"}]))
    assert not (home / "cluster.dev.env").exists()


def test_the_cli_takes_the_index_and_prints_the_json_result(home, monkeypatch, capsys):
    seen = {}

    def fake_discover(**kw):
        seen.update(kw)
        kw["report"].update({"platform_index": 2, "platform_index_reason": "--platform-index"})
        return {"PLATFORM_INDEX": "2", "PLATFORM_DOMAIN": "lab.example.test"}

    monkeypatch.setattr(pd, "discover", fake_discover)
    code = wiz.main(["--env-file", str(home / "x.env"), "--discover", "--host", HOST, "--domain", "lab.example.test", "--platform-index", "2", "--json"])
    assert code == 0 and seen["platform_index"] == 2
    doc = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert doc["platform_index"] == 2 and doc["platform_index_reason"] == "--platform-index" and doc["env_file"].endswith("x.env")


# --- DNS ownership by domain (fix MR !264, until workstation-networking): a domain another platform routes is refused ---
def _drop_in(tmp_path, name, server, domain, index):
    import workstation_helper as wh
    drop = tmp_path / "etc" / "systemd" / "resolved.conf.d"
    drop.mkdir(parents=True, exist_ok=True)
    (drop / name).write_text(f"{wh.marker(domain, index)}\n[Resolve]\nDNS={server}\nDomains=~{domain}\n")


def test_a_domain_another_platform_routes_is_refused(tmp_path):
    _drop_in(tmp_path, "platform-dns-1.conf", "10.1.20.25", "throwaway.example.test", 1)  # the drop-in workstation_dns.py writes
    assert "10.1.20.25" in pd.resolver_conflict("throwaway.example.test", "10.0.20.25", tmp_path)
    assert pd.resolver_conflict("throwaway.example.test", "10.1.20.25", tmp_path) is None, "the same platform again"


@pytest.mark.parametrize("routed, new", [("example.test", "lab.example.test"), ("lab.example.test", "example.test")])
def test_a_parent_or_child_domain_another_platform_routes_is_refused(tmp_path, routed, new):
    _drop_in(tmp_path, "platform-dns.conf", "10.0.20.25", routed, 0)
    assert pd.resolver_conflict(new, "10.1.20.25", tmp_path) is not None
    assert pd.resolver_conflict("other.test", "10.1.20.25", tmp_path) is None


# --- workstation-networking R22 (owner decision 2026-12-14): the reboot warning without NetworkManager ---------------------------


def test_without_networkmanager_the_wizard_warns_that_the_route_does_not_survive_a_reboot(home):
    from test_workstation_network import Desk
    import workstation_network as wn
    seen = []

    def probe(values):
        seen.append(values["PROXMOX_HOST_LAN_IP"])
        return wn.persistence(values, run=Desk(nm="unmanaged"))

    _, path, text, report = _run(home, RoutedHost([]), persistence=probe)
    assert path.exists() and seen == [HOST]
    assert report["workstation"]["route_persistent"] is False
    assert [w["code"] for w in report["warnings"]] == ["workstation_route_not_persistent"]
    assert "warning: " in text and "after a reboot" in text


def test_with_networkmanager_there_is_no_warning(home):
    from test_workstation_network import Desk
    import workstation_network as wn
    _, _, text, report = _run(home, RoutedHost([]), persistence=lambda v: wn.persistence(v, run=Desk(nm="managed")))
    assert report["workstation"]["route_persistent"] is True and "warnings" not in report and "warning:" not in text


def test_a_domain_the_local_forwarder_routes_is_read_through_its_files(tmp_path):  # workstation-networking: thepudding-<N>.conf
    _drop_in(tmp_path, "thepudding-1.conf", "127.0.0.153", "throwaway.example.test", 1)
    forward = tmp_path / "etc" / "thepudding" / "dnsmasq.d"
    forward.mkdir(parents=True)
    (forward / "thepudding-1.conf").write_text("# thepudding DNS throwaway.example.test (10.1.0.0/16)\nserver=/throwaway.example.test/10.1.20.25\n")
    assert "10.1.20.25" in pd.resolver_conflict("throwaway.example.test", "10.0.20.25", tmp_path), "another platform's domain"
    assert pd.resolver_conflict("throwaway.example.test", "10.1.20.25", tmp_path) is None, "the same platform again"
    assert pd.resolver_conflict("other.test", "10.0.20.25", tmp_path) is None
