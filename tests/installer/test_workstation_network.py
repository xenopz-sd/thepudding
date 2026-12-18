"""The workstation's part of a platform: the route by the least-privileged path, the SSH pin, undo, status (spec workstation-networking
phase 1: R1 to R10, R16, R19, R20, R22; AC-1, AC-2, AC-5, AC-6). Offline: a fake workstation answers ``ip``, ``nmcli`` and
``sudo -n <helper>`` from the shapes recorded on the owner's workstation (``tests/fixtures/live-shapes/workstation-networkmanager.json``).
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

import workstation_helper as wh
import workstation_network as wn

REAL_QUERY_A = wn.query_a  # bound at import, before the offline conftest replaces it for every test

SHAPE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "live-shapes" / "workstation-networkmanager.json").read_text())
HOST = "192.0.2.69"
UUID = "00000000-0000-4000-8000-000000000001"
ENV1 = {"PROXMOX_HOST_LAN_IP": HOST, "PLATFORM_INDEX": "1", "PLATFORM_DOMAIN": "throwaway.example.test",
        "PROXMOX_SSH_PUBLIC_KEY_FILE": "/home/u/.ssh/id_ed25519.pub", "PROXMOX_ENDPOINT": f"https://{HOST}:8006"}
ENV0 = {**ENV1, "PROXMOX_HOST_LAN_IP": "192.0.2.107", "PLATFORM_INDEX": "0", "PLATFORM_DOMAIN": "lab.example.test",
        "PROXMOX_ENDPOINT": "https://192.0.2.107:8006"}


class Desk:
    """A workstation. ``nm``: ``managed`` (the recorded desktop), ``unmanaged``, ``denied`` (permissions ``auth``), ``off``;
    ``helper``: ``ok``, ``missing``, ``outdated``, ``refused``; ``reapply_ok``: whether ``nmcli device reapply`` works."""

    def __init__(self, nm="managed", helper="missing", reapply_ok=True, root=None):
        """``root``: a scratch root; then ``sudo -n <helper> ...`` runs the real helper in-process against it."""
        self.nm, self.helper, self.reapply_ok, self.root = nm, helper, reapply_ok, root
        if helper != "missing":  # installed (in the suite's scratch helper root): refused, outdated or ok
            installed = wn._helper_root() / wn.HELPER.lstrip("/")
            installed.parent.mkdir(parents=True, exist_ok=True)
            installed.write_text("#!/usr/bin/python3\n")
        self.applied_routes: list[str] = []  # what NetworkManager has applied to the device (IP4.ROUTE); set by a reapply
        self.profile_routes = ["10.0.0.0/16 192.0.2.107"]
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if argv[:4] == ["ip", "-j", "route", "get"]:
            if argv[4].startswith("10."):  # a platform address: via the Proxmox host once an applied route covers it
                import ipaddress
                # the most specific covering route wins; of two equal ones the one added last (the fixture's desk carries another
                # platform's 10.0.0.0/16 for the index-0 tests)
                covering = [(ipaddress.ip_network(r.split()[0]).prefixlen, i, r.split()[1]) for i, r in enumerate(self.applied_routes)
                            if ipaddress.ip_address(argv[4]) in ipaddress.ip_network(r.split()[0])]
                via = max(covering)[2] if covering else "192.0.2.254"  # the LAN default gateway
                return 0, json.dumps([{**SHAPE["route_get_host"][0], "dst": argv[4], "gateway": via}])
            return 0, json.dumps([{**SHAPE["route_get_host"][0], "dst": argv[4]}])
        if argv[0] == "nmcli":
            return self._nmcli(argv[1:])
        if argv[:3] == ["sudo", "-n", wn.HELPER]:
            if self.helper in ("missing", "refused"):
                return 1, "sudo: a password is required\n"
            if argv[3] == "check":
                return 0, (wh.identity() if self.helper == "ok" else "thepudding-workstation-helper sha256=0000") + "\n"
            if self.root is not None:
                return wh.main(argv[3:], root=self.root, run=self), ""
            return 0, f"{argv[3]} ok\n"
        if argv[0] == "systemctl" or argv[:3] in (["ip", "route", "replace"], ["ip", "route", "del"]):
            return 0, ""
        raise AssertionError(argv)

    def _nmcli(self, args):
        if args == ["-t", "-f", "RUNNING", "general"]:
            return (0, SHAPE["nmcli_running"]) if self.nm != "off" else (8, "Error: NetworkManager is not running.")
        if args[:4] == ["-t", "-f", "GENERAL.STATE,GENERAL.CONNECTION", "device"]:
            return 0, SHAPE["device_show"] if self.nm != "unmanaged" else "GENERAL.STATE:10 (unmanaged)\nGENERAL.CONNECTION:\n"
        if args == ["-t", "-f", "UUID,DEVICE", "connection", "show", "--active"]:
            return 0, SHAPE["active_connections"]
        if args == ["-t", "-f", "PERMISSION,VALUE", "general", "permissions"]:
            text = SHAPE["nmcli_permissions"]
            return 0, text.replace("settings.modify.system:yes", "settings.modify.system:auth") if self.nm == "denied" else text
        if args[:4] == ["-g", "ipv4.routes", "connection", "show"]:
            return 0, ", ".join(self.profile_routes) + "\n"
        if args[:2] == ["connection", "modify"]:
            value = args[4]
            (self.profile_routes.append if args[3] == "+ipv4.routes" else self.profile_routes.remove)(value)
            return 0, ""
        if args[:2] == ["device", "reapply"]:
            if not self.reapply_ok:
                return 1, "Error: Can't reapply changes to ipv4.routes"
            self.applied_routes = list(self.profile_routes)
            return 0, "Connection successfully reapplied"
        if args[:4] == ["-g", "IP4.ROUTE", "device", "show"]:
            return 0, " | ".join(f"dst = {r.split()[0]}, nh = {r.split()[1]}, mt = 100" for r in self.applied_routes) + "\n"
        raise AssertionError(args)

    def sudo_calls(self):
        return [c for c in self.calls if c[0] == "sudo"]


def _ws(tmp_path, desk):
    (tmp_path / ".ssh").mkdir(exist_ok=True)
    return wn.Workstation(run=desk, home=tmp_path)


# --- AC-1: the three paths ----------------------------------------------------------------------------------------------------------


def test_networkmanager_adds_the_route_to_the_profile_without_sudo(tmp_path):
    desk = Desk(nm="managed", helper="ok")
    report = _ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=False)
    assert report["path"] == "nm" and report["changed"] is True and report["persistent"] is True
    assert ["nmcli", "connection", "modify", UUID, "+ipv4.routes", f"10.1.0.0/16 {HOST}"] in desk.calls
    assert ["nmcli", "device", "reapply", "enp86s0"] in desk.calls
    assert desk.sudo_calls() == [], "path (a) runs no sudo at all"
    assert "10.0.0.0/16 192.0.2.107" in desk.profile_routes, "the other platform's profile route stays"


def test_a_route_already_in_the_profile_is_not_added_twice(tmp_path):
    desk = Desk()
    desk.profile_routes.append(f"10.1.0.0/16 {HOST}")
    _ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=False)
    assert not any(c[:2] == ["nmcli", "connection"] and "modify" in c for c in desk.calls)
    assert ["nmcli", "device", "reapply", "enp86s0"] in desk.calls


@pytest.mark.parametrize("nm, why", [("unmanaged", "does not manage enp86s0"), ("denied", "does not allow settings.modify.system"),
                                      ("off", "not running")])
def test_without_networkmanager_the_helper_adds_the_route_not_persistent(tmp_path, nm, why):
    desk = Desk(nm=nm, helper="ok")
    report = _ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=False)
    assert report["path"] == "helper" and report["changed"] is True and report["persistent"] is False and why in report["reason"]
    assert desk.sudo_calls()[-1] == ["sudo", "-n", wn.HELPER, "route-add", "1", HOST]
    assert not any(c[:2] == ["nmcli", "connection"] for c in desk.calls)


def test_a_genuine_overlap_gets_the_vlan_route_on_every_path(tmp_path):
    desk = Desk(nm="unmanaged", helper="ok")
    _ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=True)
    assert desk.sudo_calls()[-1] == ["sudo", "-n", wn.HELPER, "route-add", "1", HOST, "20"]
    desk = Desk()
    _ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=True)
    assert ["nmcli", "connection", "modify", UUID, "+ipv4.routes", f"10.1.20.0/24 {HOST}"] in desk.calls


@pytest.mark.parametrize("helper", ["missing", "outdated", "refused"])
def test_neither_path_announces_the_setup_and_changes_nothing(tmp_path, helper):
    desk = Desk(nm="denied", helper=helper)
    report = _ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=False)
    assert report["path"] == "announced" and report["changed"] is False and report["command"] == wn.setup_command()
    assert report["command"].startswith("sudo python3 ") and report["command"].endswith("scripts/installer/workstation_setup.py install")
    assert "does not allow" in report["reason"] and report["manual"] == f"sudo ip route add 10.1.0.0/16 via {HOST}"
    assert all(c[3] == "check" for c in desk.sudo_calls()), "only the read-only check ran"
    assert not any(c[:2] == ["nmcli", "connection"] for c in desk.calls)


def test_a_failed_reapply_keeps_the_profile_and_adds_the_live_route_through_the_helper(tmp_path):
    desk = Desk(reapply_ok=False, helper="ok")
    ws = _ws(tmp_path, desk)
    report = ws.ensure_route(ENV1, 20, overlap=False)
    assert report["path"] == "nm" and report["changed"] is True and "next reconnect" in report["reason"]
    assert f"10.1.0.0/16 {HOST}" in desk.profile_routes and desk.sudo_calls()[-1][3] == "route-add"
    undo = ws.undo(ENV1)
    assert desk.sudo_calls()[-1][3] == "route-del" and f"10.1.0.0/16 {HOST}" not in desk.profile_routes, undo


def test_a_failed_reapply_without_the_helper_is_announced(tmp_path):
    report = _ws(tmp_path, Desk(reapply_ok=False, helper="missing")).ensure_route(ENV1, 20, overlap=False)
    assert report["path"] == "announced" and "next reconnect" in report["reason"]


# --- AC-6: no privilege without consent -------------------------------------------------------------------------------------------


def test_the_module_runs_sudo_only_non_interactively_and_only_for_the_helper():
    source = Path(wn.__file__).read_text(encoding="utf-8")
    import re
    for call in re.findall(r'\["sudo"[^\]]*', source):
        assert call.startswith('["sudo", "-n", HELPER'), call
    assert "getpass" not in source and "input(" not in source and "--ask-become-pass" not in source


# --- AC-2: the SSH pin ------------------------------------------------------------------------------------------------------------


def _config(tmp_path):
    return (tmp_path / ".ssh" / "config").read_text(encoding="utf-8")


def test_the_pin_is_written_before_host_star_with_mode_0600(tmp_path):
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "config").write_text("Host gitlab.example\n    User git\n\nHost *\n    ServerAliveInterval 30\n")
    report = wn.write_pin(tmp_path, wn.platform_of(ENV1))
    text = _config(tmp_path)
    assert report["written"] is True and text.index("Host 10.1.*") < text.index("Host *") and text.index("Host gitlab") < text.index("Host 10.1.*")
    assert os.stat(tmp_path / ".ssh" / "config").st_mode & 0o777 == 0o600
    assert "UserKnownHostsFile ~/.ssh/known_hosts.d/thepudding-1" in text and "IdentityFile /home/u/.ssh/id_ed25519.pub" in text
    assert f"# BEGIN ANSIBLE MANAGED BLOCK — platform_devmachine SDN ssh identity pin (10.1.0.0/16 via {HOST})" in text
    backups = list((tmp_path / ".ssh").glob("config.thepudding-*"))
    assert len(backups) == 1 and backups[0].read_text().startswith("Host gitlab.example")


def test_a_manual_block_is_replaced_in_place_and_reported(tmp_path):
    (tmp_path / ".ssh").mkdir()
    manual = "Host 10.1.*\n    User root\n    IdentityFile ~/.ssh/other\n"
    (tmp_path / ".ssh" / "config").write_text("Host a\n    User x\n" + manual + "Host b\n    User y\n")
    report = wn.write_pin(tmp_path, wn.platform_of(ENV1))
    text = _config(tmp_path)
    assert report["replaced_manual_block"] == "lines 3-5" and "~/.ssh/other" not in text
    assert text.index("Host a") < text.index("Host 10.1.*") < text.index("Host b") and text.count("Host 10.1.*") == 1


def test_another_platform_s_block_stays_byte_for_byte(tmp_path):
    (tmp_path / ".ssh").mkdir()
    wn.write_pin(tmp_path, wn.platform_of(ENV0))
    zero = _config(tmp_path)
    wn.write_pin(tmp_path, wn.platform_of(ENV1))
    both = _config(tmp_path)
    assert zero.strip() in both and "Host 10.0.*" in both and "Host 10.1.*" in both
    assert wn.remove_pin(tmp_path, wn.platform_of(ENV1)) is True
    assert _config(tmp_path).strip() == zero.strip(), "undo for N = 1 leaves N = 0's block as it was"


def test_the_role_s_block_is_recognised_and_a_second_run_changes_nothing(tmp_path):
    (tmp_path / ".ssh").mkdir()
    p = wn.platform_of(ENV0)
    (tmp_path / ".ssh" / "config").write_text("\n".join(wn.pin_block(p)).replace("UserKnownHostsFile", "#UserKnownHostsFile") + "\n")
    assert wn.write_pin(tmp_path, p)["written"] is True, "an older block of the role is updated in place"
    assert _config(tmp_path).count("# BEGIN ANSIBLE MANAGED BLOCK") == 1
    assert wn.write_pin(tmp_path, p) == {"written": False, "replaced_manual_block": None, "backup": None, "warnings": []}


def test_a_moved_host_is_updated_in_its_own_block(tmp_path):
    (tmp_path / ".ssh").mkdir()
    wn.write_pin(tmp_path, wn.platform_of(ENV1))
    wn.write_pin(tmp_path, wn.platform_of({**ENV1, "PROXMOX_HOST_LAN_IP": "192.0.2.70"}))
    text = _config(tmp_path)
    assert text.count("Host 10.1.*") == 1 and "Host 192.0.2.70" in text and f"Host {HOST}" not in text


def test_an_earlier_block_with_another_identity_is_warned(tmp_path):
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "config").write_text("Host 10.*\n    IdentityFile ~/.ssh/work\n")
    report = wn.write_pin(tmp_path, wn.platform_of(ENV1))
    assert [w["code"] for w in report["warnings"]] == ["ssh_pin_shadowed"] and "Host 10.*" in report["warnings"][0]["message"]


def test_without_a_key_file_no_pin_is_written(tmp_path):
    report = wn.write_pin(tmp_path, wn.platform_of({**ENV1, "PROXMOX_SSH_PUBLIC_KEY_FILE": ""}))
    assert report["written"] is False and report["warnings"][0]["code"] == "ssh_pin_skipped"


def test_the_pin_is_written_on_the_announced_path_too(tmp_path):
    ws = _ws(tmp_path, Desk(nm="denied", helper="missing"))
    ws.ensure_pin(ENV1)
    ws.ensure_route(ENV1, 20, overlap=False)
    assert "Host 10.1.*" in _config(tmp_path) and ws.report()["ssh_pin"]["written"] is True
    assert ws.report()["route"]["path"] == "announced"


# --- AC-5: undo -------------------------------------------------------------------------------------------------------------------


def test_undo_removes_only_this_platform_s_route_block_and_state(tmp_path):
    desk = Desk()
    ws = _ws(tmp_path, desk)
    ws.ensure_pin(ENV0)
    ws.ensure_pin(ENV1)
    ws.ensure_route(ENV1, 20, overlap=False)
    assert ws.state_path(wn.platform_of(ENV1)).exists()
    undo = ws.undo(ENV1)
    assert ["nmcli", "connection", "modify", UUID, "-ipv4.routes", f"10.1.0.0/16 {HOST}"] in desk.calls
    assert desk.profile_routes == ["10.0.0.0/16 192.0.2.107"], "the other platform's profile route stays"
    assert "Host 10.0.*" in _config(tmp_path) and "Host 10.1.*" not in _config(tmp_path)
    assert not ws.state_path(wn.platform_of(ENV1)).exists() and ws.state_path(wn.platform_of(ENV0)).exists()
    assert len(undo["removed"]) == 2 and desk.sudo_calls() == []


def test_undo_of_a_helper_route_uses_the_helper(tmp_path):
    desk = Desk(nm="unmanaged", helper="ok")
    ws = _ws(tmp_path, desk)
    ws.ensure_route(ENV1, 20, overlap=False)
    ws.undo(ENV1)
    assert desk.sudo_calls()[-1] == ["sudo", "-n", wn.HELPER, "route-del", "1", HOST]


def test_undo_without_the_helper_names_the_manual_command(tmp_path):
    desk = Desk(nm="unmanaged", helper="ok")
    ws = _ws(tmp_path, desk)
    ws.ensure_route(ENV1, 20, overlap=False)
    desk.helper = "missing"
    undo = ws.undo(ENV1)
    assert any(f"sudo ip route del 10.1.0.0/16 via {HOST}" in line for line in undo["left"])


# --- status, persistence (R19, R22), CLI (R20) -------------------------------------------------------------------------------


def test_status_is_read_only(tmp_path):
    desk = Desk(nm="managed", helper="ok")
    doc = _ws(tmp_path, desk).status(ENV1, route_probe=lambda _e, _v: (False, "no route"))
    assert doc["route"] == {"reaches": False, "message": "no route", "path": "nm", "persistent": True} and doc["ssh_pin"]["present"] is False
    assert not any(c[:2] in (["nmcli", "connection"], ["nmcli", "device"]) and ("modify" in c or "reapply" in c) for c in desk.calls)
    assert all(c[3] == "check" for c in desk.sudo_calls()) and not (tmp_path / ".ssh" / "config").exists()


def test_persistence_says_whether_the_route_survives_a_reboot():
    assert wn.persistence(ENV1, run=Desk(nm="managed"))["persistent"] is True
    doc = wn.persistence(ENV1, run=Desk(nm="unmanaged"))
    assert doc["persistent"] is False and doc["warning"]["code"] == "workstation_route_not_persistent"
    assert "after a reboot" in doc["warning"]["message"]


def test_the_cli_reports_json(tmp_path, monkeypatch):
    env_file = tmp_path / "cluster.env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in ENV1.items()))
    out = io.StringIO()
    monkeypatch.setattr(wn.route_check, "check", lambda *_a: (True, "ok"))
    assert wn.main(["status", "--cluster-env", str(env_file), "--format", "json"], workstation=_ws(tmp_path, Desk()), out=out) == 0
    assert json.loads(out.getvalue())["platform_index"] == 1


# --- AC-8 (phase 1): the docs ---------------------------------------------------------------------------------------------------


def test_the_quick_start_and_the_reference_describe_the_paths_the_helper_and_the_undo():
    repo = Path(__file__).resolve().parents[2]
    readme = " ".join((repo / "README.md").read_text(encoding="utf-8").split())
    for phrase in ("NetworkManager", "sudo python3 scripts/installer/workstation_setup.py install", "one sudoers rule",
                   "Trade-off", "workstation_setup.py remove", "after a reboot", "Apply never asks for a password"):
        assert phrase in readme, phrase
    ref = " ".join((repo / "docs" / "CONSUMER-APPLY-REFERENCE.md").read_text(encoding="utf-8").split())
    for phrase in ("`nm`", "`helper`", "`announced`", "/usr/local/libexec/thepudding/workstation-helper", "visudo -cf",
                   "**Trade-off:**", "workstation_network.py apply|status|undo", "`workstation` object"):
        assert phrase in ref, phrase


# --- phase 2: DNS through the forwarder (R11 to R15; AC-3, AC-5) -------------------------------------------------------------


class Forwarder:
    """127.0.0.153 as the tests see it: it answers a platform's name from the forwarder files the helper wrote."""

    def __init__(self, etc):
        self.etc, self.asked = etc, []

    def __call__(self, server, name):
        self.asked.append((server, name))
        for path in (self.etc / "thepudding" / "dnsmasq.d").glob("thepudding-[0-9]*.conf"):
            for line in path.read_text().splitlines():
                if line.startswith("server=/") and name.endswith("." + line.split("/")[1]):
                    return [line.split("/")[2]]
        return []


def _desk_with_forwarder(tmp_path, helper="ok"):
    root = tmp_path / "root"
    etc = root / "etc"
    (etc / "thepudding" / "dnsmasq.d").mkdir(parents=True)
    (etc / "systemd" / "resolved.conf.d").mkdir(parents=True)
    (etc / "systemd" / "system").mkdir(parents=True, exist_ok=True)
    (etc / "systemd" / "system" / "thepudding-dns.service").write_text("[Service]\n")
    desk = Desk(nm="managed", helper=helper, root=root)
    ws = wn.Workstation(run=desk, home=tmp_path, etc=etc, resolve=Forwarder(etc), sleep=lambda _s: None)
    return ws, desk, etc


def test_dns_writes_the_forwarder_file_then_after_it_answers_the_resolved_drop_in(tmp_path):
    ws, desk, etc = _desk_with_forwarder(tmp_path)
    report = ws.ensure_dns(ENV1)
    assert report["path"] == "helper" and report["changed"] is True and report["forwarder"] == "present"
    assert (etc / "thepudding/dnsmasq.d/thepudding-1.conf").read_text().endswith("server=/throwaway.example.test/10.1.20.25\n")
    assert (etc / "systemd/resolved.conf.d/thepudding-1.conf").read_text().endswith("DNS=127.0.0.153\nDomains=~throwaway.example.test\n")
    helper_calls = [c[3] for c in desk.sudo_calls() if c[3] != "check"]
    assert helper_calls == ["dns-forward", "dns-resolve"], "the drop-in comes last"
    assert ws.resolve.asked == [("127.0.0.153", "svc10-20-01.throwaway.example.test")]
    assert ws.ensure_dns(ENV1)["changed"] is False, "a second run changes nothing"


def test_a_forwarder_that_does_not_answer_leaves_resolved_unchanged(tmp_path):
    ws, desk, etc = _desk_with_forwarder(tmp_path)
    ws.resolve = lambda _s, _n: []
    report = ws.ensure_dns(ENV1)
    assert report["path"] == "announced" and "does not answer" in report["reason"] and report["command"] == wn.setup_command()
    assert not (etc / "systemd/resolved.conf.d/thepudding-1.conf").exists(), "never a drop-in that points at a dead forwarder"


@pytest.mark.parametrize("helper, forwarder, why", [("missing", True, "not installed"), ("ok", False, "forwarder is not set up")])
def test_without_the_helper_or_the_forwarder_dns_is_the_announced_setup(tmp_path, helper, forwarder, why):
    ws, desk, etc = _desk_with_forwarder(tmp_path, helper=helper)
    if not forwarder:
        (etc / "systemd" / "system" / "thepudding-dns.service").unlink()
    report = ws.ensure_dns(ENV1)
    assert report["path"] == "announced" and why in report["reason"] and report["command"] == wn.setup_command()
    assert [c[3] for c in desk.sudo_calls()] in ([], ["check"]) and not (etc / "thepudding/dnsmasq.d/thepudding-1.conf").exists()


def test_two_platforms_side_by_side_route_each_domain_to_its_own_server(tmp_path):
    ws, _desk, etc = _desk_with_forwarder(tmp_path)
    ws.ensure_dns(ENV0)
    ws.ensure_dns(ENV1)
    assert ws.resolve("127.0.0.153", "auth.lab.example.test") == ["10.0.20.25"]
    assert ws.resolve("127.0.0.153", "auth.throwaway.example.test") == ["10.1.20.25"]
    drop_ins = [wn._resolve_section(p.read_text()) for p in sorted((etc / "systemd/resolved.conf.d").glob("thepudding-*.conf"))]
    assert {d for x in drop_ins for d in x["DNS"]} == {"127.0.0.153"}, "resolved's global list holds one address"


def test_an_earlier_release_s_own_file_is_reported_with_its_removal_and_a_foreign_one_is_a_conflict(tmp_path):
    ws, _desk, etc = _desk_with_forwarder(tmp_path)
    d = etc / "systemd/resolved.conf.d"
    (d / "platform-dns.conf").write_text(SHAPE["resolved_drop_ins"]["platform-dns.conf"])  # routes lab.thepudding.eu, not N = 0's domain
    (d / "citadel-lab-dns.conf").write_text(SHAPE["resolved_drop_ins"]["citadel-lab-dns.conf"])
    (d / "platform-dns-1.conf").write_text("# thepudding DNS throwaway.example.test (10.1.0.0/16)\n[Resolve]\nDNS=10.1.20.25\n"
                                           "Domains=~throwaway.example.test\n")
    ws.ensure_dns(ENV1)
    codes = {w["code"]: w["message"] for w in ws.report()["warnings"]}
    assert "platform-dns-1.conf" in codes["workstation_dns_legacy_file"] and "sudo rm" in codes["workstation_dns_legacy_file"]
    conflicts = [w["message"] for w in ws.report()["warnings"] if w["code"] == "workstation_dns_conflict"]
    assert len(conflicts) == 2 and any("citadel-lab-dns.conf" in m for m in conflicts) and any("/platform-dns.conf" in m for m in conflicts)
    assert (d / "platform-dns-1.conf").exists() and (d / "citadel-lab-dns.conf").exists(), "nothing foreign or legacy is removed"
    assert wn.legacy_dns_file(wn.platform_of({**ENV0, "PLATFORM_DOMAIN": "lab.thepudding.eu"}), etc) == d / "platform-dns.conf"
    assert wn.legacy_dns_file(wn.platform_of(ENV0), etc) is None, "N = 0 migrates platform-dns.conf only for its own domain"


def test_undo_for_n1_removes_its_dns_files_and_leaves_n0_s(tmp_path):  # AC-5
    ws, _desk, etc = _desk_with_forwarder(tmp_path)
    ws.ensure_dns(ENV0)
    ws.ensure_dns(ENV1)
    undo = ws.undo(ENV1)
    assert any("thepudding-1.conf" in line for line in undo["removed"])
    assert sorted(p.name for p in (etc / "thepudding" / "dnsmasq.d").iterdir()) == ["thepudding-0.conf"]
    assert [p.name for p in (etc / "systemd/resolved.conf.d").iterdir()] == ["thepudding-0.conf"]


def test_without_systemd_resolved_dns_is_announced_without_a_command(tmp_path):
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "resolv.conf").write_text("nameserver 192.0.2.1\n")
    ws = wn.Workstation(run=Desk(helper="ok"), home=tmp_path, etc=etc, resolve=lambda _s, _n: [])
    report = ws.ensure_dns(ENV1)
    assert report["path"] == "announced" and "systemd-resolved" in report["reason"] and "command" not in report


def test_query_a_reads_a_real_dns_answer():
    import socket
    import threading
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))

    def answer():
        data, peer = server.recvfrom(512)
        q_end = 12 + data[12:].index(b"\0") + 5
        reply = data[:2] + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00" + data[12:q_end]
        reply += b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + socket.inet_aton("10.1.20.25")
        server.sendto(reply, peer)

    threading.Thread(target=answer, daemon=True).start()
    try:
        assert REAL_QUERY_A("127.0.0.1", "svc10-20-01.throwaway.example.test", port=server.getsockname()[1]) == ["10.1.20.25"]
    finally:
        server.close()


def test_query_a_gives_nothing_for_a_refusal_or_no_server():
    import socket
    import threading
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))

    def refuse():
        data, peer = server.recvfrom(512)
        server.sendto(data[:2] + b"\x81\x85" + data[4:], peer)  # REFUSED, as the forwarder answers a name outside its domains

    threading.Thread(target=refuse, daemon=True).start()
    try:
        assert REAL_QUERY_A("127.0.0.1", "example.org", port=server.getsockname()[1]) == []
    finally:
        server.close()
    assert REAL_QUERY_A("127.0.0.1", "example.org", timeout=0.2, port=9) == []




def test_the_docs_describe_the_forwarder_its_files_the_conflict_and_the_undo():  # AC-8 (phase 2)
    repo = Path(__file__).resolve().parents[2]
    runbook = " ".join((repo / "infra/projects/svc-10-internal-dns/INSTALL-RUNBOOK.md").read_text(encoding="utf-8").split())
    for phrase in ("127.0.0.153", "thepudding-dns.service", "server=/<platform-domain>/10.<N>.20.25", "DNS=127.0.0.153",
                   "workstation_dns_conflict", "workstation_dns_legacy_file", "workstation_network.py undo", "workstation_setup.py remove"):
        assert phrase in runbook, phrase
    assert "platform-dns.conf && sudo systemctl" not in runbook, "the global drop-in recipe is gone"
    ref = " ".join((repo / "docs/CONSUMER-APPLY-REFERENCE.md").read_text(encoding="utf-8").split())
    assert "`workstation.dns`" in ref and "thepudding-<N>.conf" in ref
    readme = " ".join((repo / "README.md").read_text(encoding="utf-8").split())
    assert "dnsmasq on `127.0.0.153`" in readme
def test_the_suite_sees_only_its_scratch_root_for_the_helper(tmp_path):
    """The offline suite never reads /usr/local/libexec/thepudding/ (a workstation with the real helper installed made three tests
    fail, AC-12 2026-12-15): the helper's presence is read below a scratch root, empty unless a test puts the file there."""
    root = wn._helper_root()
    assert root != Path("/") and str(root).startswith(str(tmp_path.parent.parent)), root
    assert wn.helper_state(lambda argv: (1, "sudo: a password is required\n"))["state"] == "missing"
    installed = root / wn.HELPER.lstrip("/")
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_text("#!/usr/bin/python3\n")
    assert wn.helper_state(lambda argv: (1, "sudo: a password is required\n"))["state"] == "refused"
def test_outside_the_suite_the_helper_is_read_at_its_installed_path():
    source = Path(wn.__file__).read_text(encoding="utf-8")
    assert 'def _helper_root() -> Path:\n    return Path("/")\n' in source
    assert wn.HELPER == "/usr/local/libexec/thepudding/workstation-helper"
# --- the route is used only once NetworkManager has applied it (AC-12 run 2, 2026-12-16) ----------------------------------------------
# `nmcli device reapply` returns before NM has applied the configuration: it restarts DHCP and commits the IPv4 configuration, the
# static route with it, after the new lease (journal of the owner's workstation: lease 21 ms after the reapply returned). Apply probed
# the route once, at once, and stopped. The module now waits for NM's own view (IP4.ROUTE of the device), then for the kernel's choice
# (`ip route get`), bounded at 30 s.
class LateDesk(Desk):
    """A workstation whose NetworkManager applies the profile's routes ``delay`` seconds after the reapply returns, and whose kernel
    uses them ``kernel_lag`` seconds after NM lists them. Time is a fake clock that only ``sleep`` advances."""
    def __init__(self, delay, kernel_lag=0.0, **kw):
        super().__init__(**kw)
        self.delay, self.kernel_lag, self.now, self.reapplied_at, self.pending = delay, kernel_lag, 0.0, None, []
    def clock(self):
        return self.now
    def sleep(self, seconds):
        self.now += seconds
    def _due(self, extra=0.0):
        return self.reapplied_at is not None and self.now >= self.reapplied_at + self.delay + extra
    def __call__(self, argv):
        argv = list(argv)
        if argv[:3] == ["nmcli", "device", "reapply"]:
            self.calls.append(argv)
            self.reapplied_at, self.pending = self.now, list(self.profile_routes)
            return 0, "Connection successfully reapplied\n"
        if argv[:5] == ["nmcli", "-g", "IP4.ROUTE", "device", "show"]:
            self.applied_routes = self.pending if self._due() else [r for r in self.applied_routes if r in self.pending]
            return super().__call__(argv)
        if argv[:4] == ["ip", "-j", "route", "get"] and argv[4].startswith("10."):
            self.applied_routes = self.pending if self._due(self.kernel_lag) else []
            return super().__call__(argv)
        return super().__call__(argv)
def _late_ws(tmp_path, desk):
    (tmp_path / ".ssh").mkdir(exist_ok=True)
    return wn.Workstation(run=desk, home=tmp_path, sleep=desk.sleep, clock=desk.clock)
@pytest.mark.parametrize("delay, kernel_lag", [(0.0, 0.0), (0.02, 0.0), (3.0, 0.0), (12.0, 2.0), (29.0, 0.5)])
def test_the_route_is_reported_applied_once_nm_lists_it_and_the_kernel_uses_it(tmp_path, delay, kernel_lag):
    desk = LateDesk(delay, kernel_lag, nm="managed", helper="ok")
    report = _late_ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=False)
    assert report["path"] == "nm" and report["changed"] is True and report["applied"] is True, report
    assert desk.now >= delay + kernel_lag and desk.now <= delay + kernel_lag + 1.5, "it returns soon after the route is used"
    reapply = desk.calls.index(["nmcli", "device", "reapply", "enp86s0"])
    after = desk.calls[reapply + 1:]
    assert after[0][:5] == ["nmcli", "-g", "IP4.ROUTE", "device", "show"], "NM's own view first"
    assert any(c[:4] == ["ip", "-j", "route", "get"] and c[4] == "10.1.20.1" for c in after), "then the kernel's choice for VLAN 20"
    assert report["waited_seconds"] == pytest.approx(desk.now, abs=0.01)
@pytest.mark.parametrize("delay, kernel_lag, stage", [(31.0, 0.0, "nm"), (120.0, 0.0, "nm"), (5.0, 40.0, "kernel")])
def test_a_route_nm_does_not_apply_within_30_s_is_reported_with_its_cause_and_the_diagnosis(tmp_path, delay, kernel_lag, stage):
    desk = LateDesk(delay, kernel_lag, nm="managed", helper="ok")
    report = _late_ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=False)
    assert report["changed"] is True and report["applied"] is False and report["path"] == "nm"
    assert 30.0 <= desk.now <= 31.5, f"bounded at 30 s (waited {desk.now})"
    if stage == "nm":
        assert "NetworkManager has not applied the route 10.1.0.0/16 via 192.0.2.69 on enp86s0" in report["reason"]
    else:
        assert "NetworkManager lists the route" in report["reason"] and "the kernel still sends 10.1.20.1 via 192.0.2.254" in report["reason"]
    for command in ("nmcli -g IP4.ROUTE device show enp86s0", "ip route show 10.1.0.0/16", "ip route get 10.1.20.1",
                    "journalctl -u NetworkManager --since"):
        assert command in report["diagnosis"], command
    assert "workstation_setup.py" not in report["reason"] + report["diagnosis"], "the one-time setup is not the remedy"
def test_a_project_vlan_route_waits_for_its_own_gateway(tmp_path):
    desk = LateDesk(1.0, nm="managed", helper="ok")
    report = _late_ws(tmp_path, desk).ensure_route(ENV1, 100, overlap=False)
    assert report["applied"] is True and any(c[:5] == ["ip", "-j", "route", "get", "10.1.100.1"] for c in desk.calls)
def test_a_route_already_applied_by_an_earlier_run_returns_at_once(tmp_path):
    desk = LateDesk(0.0, nm="managed", helper="ok")
    desk.profile_routes.append(f"10.1.0.0/16 {HOST}")
    report = _late_ws(tmp_path, desk).ensure_route(ENV1, 20, overlap=False)
    assert report["applied"] is True and desk.now < 0.5
