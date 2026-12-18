"""The root-owned workstation helper refuses every argument it does not expect (spec workstation-networking R6, AC-6a; owner decision
2026-12-14). It runs as root through one sudoers rule, so its validation is the boundary: a refused argument exits 2 and runs nothing.
Offline: the helper is called in-process with a fake command runner.
"""
from __future__ import annotations

import ast
import json
import os
import sys
from pathlib import Path

import pytest

import workstation_helper as wh

HELPER = Path(wh.__file__)
ONLINK = [{"dst": "192.0.2.69", "dev": "enp86s0", "prefsrc": "192.0.2.219", "flags": [], "uid": 0, "cache": []}]
VIA_GATEWAY = [{"dst": "198.51.100.7", "gateway": "192.0.2.1", "dev": "enp86s0", "prefsrc": "192.0.2.219", "flags": [], "cache": []}]
LOCAL = [{"type": "local", "dst": "192.0.2.219", "dev": "lo", "prefsrc": "192.0.2.219", "flags": [], "cache": []}]


class Host:
    """``ip -j route get`` answers from a table; every other command is recorded and succeeds."""

    def __init__(self, routes=None):
        self.routes = {"192.0.2.69": ONLINK, "198.51.100.7": VIA_GATEWAY, "192.0.2.219": LOCAL, **(routes or {})}
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if argv[:4] == ["ip", "-j", "route", "get"]:
            return (0, json.dumps(self.routes[argv[4]])) if argv[4] in self.routes else (2, "RTNETLINK answers: Network is unreachable")
        return 0, ""

    def changes(self):
        return [c for c in self.calls if c[:4] != ["ip", "-j", "route", "get"]]


def _main(argv, host=None, tmp_path=None):
    host = host or Host()
    rc = wh.main(argv, root=tmp_path or Path("/nonexistent"), run=host)
    return rc, host


def test_route_add_builds_the_platform_block_from_the_index():
    rc, host = _main(["route-add", "1", "192.0.2.69"])
    assert rc == 0 and host.changes() == [["ip", "route", "replace", "10.1.0.0/16", "via", "192.0.2.69"]]


def test_route_add_with_a_vlan_is_that_vlan_s_24():
    rc, host = _main(["route-add", "1", "192.0.2.69", "20"])
    assert rc == 0 and host.changes() == [["ip", "route", "replace", "10.1.20.0/24", "via", "192.0.2.69"]]


def test_route_del_removes_the_same_route_and_a_gone_route_is_done():
    rc, host = _main(["route-del", "0", "192.0.2.69"])
    assert rc == 0 and host.changes() == [["ip", "route", "del", "10.0.0.0/16", "via", "192.0.2.69"]]

    class Gone(Host):
        def __call__(self, argv):
            return (2, "RTNETLINK answers: No such process") if list(argv)[:3] == ["ip", "route", "del"] else super().__call__(argv)
    assert _main(["route-del", "0", "192.0.2.69"], Gone())[0] == 0


@pytest.mark.parametrize("n", ["-1", "256", "01", "1/../x", "../../etc/passwd", "1 ", "", "1e2", "0x1", "١"])
def test_a_bad_index_is_refused_and_runs_nothing(n, capsys):
    rc, host = _main(["route-add", n, "192.0.2.69"])
    assert rc == 2 and host.changes() == [] and "Nothing was changed" in capsys.readouterr().err


@pytest.mark.parametrize("hop, why", [("198.51.100.7", "not on a directly connected network"), ("10.1.20.2", "inside"),
                                       ("127.0.0.1", "not a unicast"), ("224.0.0.1", "not a unicast"), ("169.254.1.1", "not a unicast"),
                                       ("0.0.0.0", "not a unicast"), ("255.255.255.255", "not a unicast"), ("192.0.2.219", "directly"),
                                       ("192.0.2.300", "IPv4"), ("192.0.2.69/16", "IPv4"), ("host.example", "IPv4"),
                                       ("192.0.2.69;id", "IPv4"), ("203.0.113.9", "directly")])
def test_a_bad_next_hop_is_refused_and_runs_nothing(hop, why, capsys):
    rc, host = _main(["route-add", "1", hop])
    assert rc == 2 and host.changes() == [] and why in capsys.readouterr().err


@pytest.mark.parametrize("vlan", ["0", "255", "-20", "20/16", "020", "x"])
def test_a_bad_vlan_is_refused(vlan):
    rc, host = _main(["route-add", "1", "192.0.2.69", vlan])
    assert rc == 2 and host.changes() == []


@pytest.mark.parametrize("argv", [[], ["route-add"], ["route-add", "1"], ["route-add", "1", "192.0.2.69", "20", "extra"],
                                  ["--root", "/tmp", "route-add", "1", "192.0.2.69"], ["route-add", "--root=/tmp", "1", "192.0.2.69"],
                                  ["check", "extra"], ["sh", "-c", "id"], ["route-replace", "1", "192.0.2.69"], ["dns-remove"],
                                  ["dns-remove", "1", "2"], ["dns-forward", "1", "t.example.test"], ["dns-resolve", "1"]])
def test_an_unknown_command_an_option_or_an_extra_argument_is_refused(argv):
    rc, host = _main(argv)
    assert rc == 2 and host.changes() == []


def test_check_names_the_helper_by_the_hash_of_its_own_file(capsys):
    assert wh.main(["check"]) == 0
    import hashlib
    assert capsys.readouterr().out.strip() == f"thepudding-workstation-helper sha256={hashlib.sha256(HELPER.read_bytes()).hexdigest()}"


def test_a_failing_ip_is_exit_1():
    class Fails(Host):
        def __call__(self, argv):
            return (2, "RTNETLINK answers: Operation not permitted") if list(argv)[:3] == ["ip", "route", "replace"] else super().__call__(argv)
    assert _main(["route-add", "1", "192.0.2.69"], Fails())[0] == 1


def test_the_helper_imports_only_the_standard_library_and_runs_isolated():
    tree = ast.parse(HELPER.read_text(encoding="utf-8"))
    imported = {(n.module if isinstance(n, ast.ImportFrom) else a.name).split(".")[0]
                for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in (n.names if isinstance(n, ast.Import) else [n])}
    imported.discard("__future__")
    assert imported <= set(sys.stdlib_module_names), imported - set(sys.stdlib_module_names)
    assert HELPER.read_text(encoding="utf-8").startswith("#!/usr/bin/python3 -I\n"), "isolated mode: no user site, no PYTHON* variables"


def test_the_commands_run_with_a_fixed_path_not_the_caller_s():
    import inspect
    source = inspect.getsource(wh.default_run)
    assert 'env={"PATH": _PATH' in source and wh._PATH == "/usr/sbin:/usr/bin:/sbin:/bin"


# --- the DNS commands (phase 2): only the two thepudding-<N>.conf files, only this platform's DNS address -----------------------


def _scratch(tmp_path):
    (tmp_path / "etc" / "thepudding" / "dnsmasq.d").mkdir(parents=True)
    return tmp_path


def _files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_dns_forward_writes_only_this_platform_s_forwarder_file_and_reloads_dnsmasq(tmp_path):
    root = _scratch(tmp_path)
    rc, host = _main(["dns-forward", "1", "throwaway.example.test", "10.1.20.25"], tmp_path=root)
    assert rc == 0 and _files(root) == ["etc/thepudding/dnsmasq.d/thepudding-1.conf"]
    assert (root / "etc/thepudding/dnsmasq.d/thepudding-1.conf").read_text() == (
        "# thepudding DNS throwaway.example.test (10.1.0.0/16)\nserver=/throwaway.example.test/10.1.20.25\n")
    assert host.changes() == [["systemctl", "restart", "thepudding-dns.service"]]
    assert os.stat(root / "etc/thepudding/dnsmasq.d/thepudding-1.conf").st_mode & 0o777 == 0o644


def test_dns_resolve_writes_only_this_platform_s_drop_in_and_reloads_resolved(tmp_path):
    root = _scratch(tmp_path)
    rc, host = _main(["dns-resolve", "0", "lab.example.test"], tmp_path=root)
    assert rc == 0 and _files(root) == ["etc/systemd/resolved.conf.d/thepudding-0.conf"]
    assert (root / "etc/systemd/resolved.conf.d/thepudding-0.conf").read_text() == (
        "# thepudding DNS lab.example.test (10.0.0.0/16)\n[Resolve]\nDNS=127.0.0.153\nDomains=~lab.example.test\n")
    assert host.changes() == [["systemctl", "reload-or-restart", "systemd-resolved.service"]]


def test_dns_remove_removes_only_this_platform_s_two_files(tmp_path):
    root = _scratch(tmp_path)
    for n, d in (("0", "lab.example.test"), ("1", "throwaway.example.test")):
        _main(["dns-forward", n, d, f"10.{n}.20.25"], tmp_path=root)
        _main(["dns-resolve", n, d], tmp_path=root)
    (root / "etc/systemd/resolved.conf.d/citadel-lab-dns.conf").write_text("[Resolve]\nDNS=10.0.20.25\n")
    rc, _ = _main(["dns-remove", "1"], tmp_path=root)
    assert rc == 0 and _files(root) == ["etc/systemd/resolved.conf.d/citadel-lab-dns.conf", "etc/systemd/resolved.conf.d/thepudding-0.conf",
                                        "etc/thepudding/dnsmasq.d/thepudding-0.conf"]


def test_without_the_forwarder_s_directory_dns_forward_fails_and_writes_nothing(tmp_path):
    rc, host = _main(["dns-forward", "1", "throwaway.example.test", "10.1.20.25"], tmp_path=tmp_path)
    assert rc == 1 and _files(tmp_path) == [] and host.changes() == []


@pytest.mark.parametrize("name", ["../../etc/passwd", "a/b.example", "example..test", "Lab.Example.Test", "-lab.example.test",
                                  "lab-.example.test", "lab.example.test\nserver=/x/1.2.3.4", "lab.example.test/", "localhost",
                                  "lab.example.test #", "lab.example.t", "*.example.test", "lab.example.test.", "", "a" * 64 + ".test"])
def test_a_bad_domain_is_refused_and_writes_nothing(tmp_path, name):
    root = _scratch(tmp_path)
    for argv in (["dns-forward", "1", name, "10.1.20.25"], ["dns-resolve", "1", name]):
        rc, host = _main(argv, tmp_path=root)
        assert rc == 2 and host.changes() == [] and _files(root) == []


@pytest.mark.parametrize("n, address", [("1", "10.0.20.25"), ("1", "10.1.20.26"), ("1", "127.0.0.1"), ("0", "10.1.20.25"),
                                         ("1", "10.1.20.025"), ("1", "10.1.20.25 "), ("1", "8.8.8.8")])
def test_another_dns_address_is_refused(tmp_path, n, address):
    root = _scratch(tmp_path)
    rc, host = _main(["dns-forward", n, "throwaway.example.test", address], tmp_path=root)
    assert rc == 2 and host.changes() == [] and _files(root) == []


@pytest.mark.parametrize("n", ["../1", "1/../../etc", "/etc/x", "1.conf", "256"])
def test_a_path_in_the_index_is_refused_for_every_dns_command(tmp_path, n):
    root = _scratch(tmp_path)
    for argv in (["dns-forward", n, "throwaway.example.test", "10.1.20.25"], ["dns-resolve", n, "throwaway.example.test"],
                 ["dns-remove", n]):
        rc, host = _main(argv, tmp_path=root)
        assert rc == 2 and host.changes() == [] and _files(root) == []
