"""The one-time workstation setup: the root-owned helper, its one sudoers rule and the local DNS forwarder as a unit of its own, and
the undo (spec workstation-networking R6.1, R6.4, R11, R14; owner decisions 2026-12-14). The forwarder is dnsmasq-base plus
``thepudding-dns.service``: the distribution's ``dnsmasq.service`` binds the wildcard on port 53 (and its postinst starts it), which
collides with systemd-resolved's stub, so it is never enabled, started or restarted. Offline: a scratch root, fake ``visudo``,
``systemctl`` and package managers; ``chown`` is stubbed (the tests do not run as root).
"""
from __future__ import annotations

import io
import os
import stat

import pytest

import workstation_setup as ws


class Box:
    """The workstation's commands. ``binary``: whether a dnsmasq binary is on PATH before the setup; ``managers``: the package
    managers present; ``distribution_active``: whether the distribution's dnsmasq.service runs."""

    def __init__(self, binary=False, visudo=(0, "parsed OK"), install=(0, "Setting up dnsmasq-base"), managers=("apt-get",),
                 distribution_active=False, resolved_active=True):
        self.binary, self.visudo, self.install_result, self.managers = binary, visudo, install, managers
        self.distribution_active = distribution_active
        self.resolved_active = resolved_active  # whether systemd-resolved runs
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if argv[0] == "visudo":
            assert open(argv[-1]).read() == ws.rule(self.user), "visudo checks the very file that is installed"
            return self.visudo
        if "apt-get" in argv or argv[0] == "dnf":
            if self.install_result[0] == 0:
                self.binary = True
            return self.install_result
        if argv[:3] == ["systemctl", "is-active", ws.RESOLVED_UNIT]:
            return (0, "active\n") if self.resolved_active else (3, "inactive\n")
        if argv[:2] == ["systemctl", "is-active"]:
            return (0, "active\n") if self.distribution_active else (3, "inactive\n")
        if argv[0] == "systemctl":
            return 0, ""
        raise AssertionError(argv)

    def which(self, name):
        if name == "dnsmasq":
            return "/usr/sbin/dnsmasq" if self.binary else None
        return f"/usr/bin/{name}" if name in self.managers else None


def _install(tmp_path, user="alice", box=None, out=None):
    box = box or Box()
    box.user = user
    done = ws.install(root=tmp_path, environ={"SUDO_USER": user}, run=box, chown=lambda _p: None, which=box.which,
                      out=out or io.StringIO())
    return done, box


def test_install_puts_the_helper_and_one_rule_for_exactly_its_path(tmp_path):
    _, box = _install(tmp_path)
    helper = tmp_path / "usr/local/libexec/thepudding/workstation-helper"
    assert helper.read_bytes() == ws.HELPER_SOURCE.read_bytes()
    assert stat.S_IMODE(os.stat(helper).st_mode) == 0o755 and stat.S_IMODE(os.stat(helper.parent).st_mode) == 0o755
    sudoers = tmp_path / "etc/sudoers.d/thepudding-workstation"
    assert stat.S_IMODE(os.stat(sudoers).st_mode) == 0o440
    rules = [line for line in sudoers.read_text().splitlines() if line and not line.startswith("#")]
    assert rules == ["alice ALL=(root) NOPASSWD: /usr/local/libexec/thepudding/workstation-helper"]
    assert box.calls[0] == ["systemctl", "is-active", ws.RESOLVED_UNIT] and box.calls[1][:2] == ["visudo", "-cf"]
    assert [p.name for p in sudoers.parent.iterdir()] == ["thepudding-workstation"], "no temporary file is left in sudoers.d"


def test_the_forwarder_is_its_own_unit_on_127_0_0_153_with_its_own_directory(tmp_path):  # AC-4
    _, box = _install(tmp_path)
    unit = (tmp_path / ws.UNIT).read_text()
    exec_start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    assert exec_start.split()[0] == "ExecStart=/usr/sbin/dnsmasq"
    for flag in ("--conf-file=/dev/null", "--listen-address=127.0.0.153", "--bind-interfaces", "--no-resolv", "--keep-in-foreground",
                 "--conf-dir=/etc/thepudding/dnsmasq.d,*.conf"):
        assert flag in exec_start.split(), flag
    assert sum(f.startswith("--listen-address") for f in exec_start.split()) == 1 and "--interface" not in exec_start
    assert (tmp_path / ws.FORWARDER_DIR).is_dir() and not (tmp_path / "etc/dnsmasq.d").exists()
    assert ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "--no-install-recommends", "dnsmasq-base"] in box.calls
    assert box.calls[-4:-1] == [["systemctl", "daemon-reload"], ["systemctl", "enable", "thepudding-dns.service"],
                                ["systemctl", "restart", "thepudding-dns.service"]]


@pytest.mark.parametrize("box", [Box(), Box(binary=True), Box(managers=("dnf",)), Box(distribution_active=True)],
                         ids=["apt", "binary-present", "dnf", "distribution-running"])
def test_the_setup_never_enables_starts_or_restarts_the_distribution_service(tmp_path, box):
    _install(tmp_path, box=box)
    touched = [c for c in box.calls if c[0] == "systemctl" and c[1] != "is-active" and any("dnsmasq.service" == a for a in c)]
    assert touched == [], touched
    assert not any(c[-1] == "dnsmasq" and "apt-get" in c for c in box.calls), "apt installs dnsmasq-base, never the service package"


def test_a_binary_already_present_installs_no_package_and_dnf_installs_dnsmasq(tmp_path):
    _, box = _install(tmp_path, box=Box(binary=True))
    assert not any("apt-get" in c or c[0] == "dnf" for c in box.calls)
    _, box = _install(tmp_path / "f", box=Box(managers=("dnf",)))
    assert ["dnf", "install", "-y", "dnsmasq"] in box.calls


def test_a_running_distribution_dnsmasq_is_left_alone_and_named(tmp_path):
    out = io.StringIO()
    _install(tmp_path, box=Box(distribution_active=True), out=out)
    assert "dnsmasq.service is running too" in out.getvalue()


def test_without_a_known_package_manager_the_setup_stops(tmp_path):
    with pytest.raises(ws.SetupError, match="dnsmasq-base"):
        _install(tmp_path, box=Box(managers=()))


def test_a_rule_visudo_refuses_is_never_installed(tmp_path):
    with pytest.raises(ws.SetupError):
        _install(tmp_path, box=Box(visudo=(1, "syntax error")))
    assert list((tmp_path / "etc/sudoers.d").iterdir()) == []


@pytest.mark.parametrize("user", ["", "root", "Alice", "a b", "a;b", "../x", "x" * 40])
def test_the_rule_is_only_for_a_valid_invoking_user(tmp_path, user):
    with pytest.raises(ws.SetupError):
        ws.install(root=tmp_path, environ={"SUDO_USER": user} if user else {}, run=lambda _a: (0, ""), chown=lambda _p: None,
                   which=lambda _n: None, out=io.StringIO())
    assert not (tmp_path / "etc/sudoers.d/thepudding-workstation").exists()


def test_remove_stops_and_removes_the_unit_its_directory_the_helper_and_the_rule(tmp_path):
    _install(tmp_path)
    calls = []
    done = ws.remove(root=tmp_path, run=lambda a: calls.append(list(a)) or (0, ""), out=io.StringIO())
    assert calls == [["systemctl", "disable", "--now", "thepudding-dns.service"], ["systemctl", "daemon-reload"]]
    for rel in (ws.UNIT, ws.FORWARDER_DIR, "etc/thepudding", "usr/local/libexec/thepudding", "etc/sudoers.d/thepudding-workstation"):
        assert not (tmp_path / rel).exists(), rel
    assert len(done) == 3 and ws.remove(root=tmp_path, run=lambda a: (0, ""), out=io.StringIO()) == []


def test_remove_is_refused_while_a_platform_s_dns_files_remain(tmp_path):
    _install(tmp_path)
    (tmp_path / ws.FORWARDER_DIR / "thepudding-1.conf").write_text("server=/t.example.test/10.1.20.25\n")
    calls = []
    with pytest.raises(ws.SetupError, match="thepudding-1.conf"):
        ws.remove(root=tmp_path, run=lambda a: calls.append(a) or (0, ""), out=io.StringIO())
    assert calls == [] and (tmp_path / ws.UNIT).exists() and (tmp_path / "usr/local/libexec/thepudding/workstation-helper").exists()


def test_the_cli_refuses_without_root(monkeypatch, capsys):
    monkeypatch.setattr(ws.os, "geteuid", lambda: 1000)
    assert ws.main(["install"]) == 2 and "run it with sudo" in capsys.readouterr().err


def test_the_setup_uses_only_the_standard_library():
    import ast
    import sys
    tree = ast.parse(ws.HELPER_SOURCE.with_name("workstation_setup.py").read_text(encoding="utf-8"))
    names = {(n.module if isinstance(n, ast.ImportFrom) else a.name).split(".")[0]
             for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in (n.names if isinstance(n, ast.Import) else [n])}
    assert names - {"__future__"} <= set(sys.stdlib_module_names)
# --- migrate-legacy-dns (AC-12 precondition finding, 2026-12-15) --------------------------------------------------------------------
class Dns:
    """The workstation's resolver for ``migrate_legacy_dns``: ``dig`` answers per ``(server, domain)``; ``systemctl`` restarts resolved.
    ``served``: the legacy server (10.0.20.25) answers an SOA for these domains. ``forwarded``: 127.0.0.153 answers for these."""
    def __init__(self, served=(), forwarded=(), restart=(0, "")):
        self.served, self.forwarded, self.restart = set(served), set(forwarded), restart
        self.calls: list[list[str]] = []
    def __call__(self, argv):
        argv = list(argv)
        self.calls.append(argv)
        if argv[0] == "dig":
            server, domain = argv[-3].lstrip("@"), argv[-2]
            assert argv[-1] == "SOA"
            answers = self.forwarded if server == "127.0.0.153" else self.served
            return 0, (f"ns.{domain}. hostmaster.{domain}. 1 7200 900 1209600 86400\n" if domain in answers else "")
        if argv[:2] == ["systemctl", "restart"]:
            assert argv[2] == "systemd-resolved"
            return self.restart
        raise AssertionError(argv)
    def moved(self):
        return [c for c in self.calls if c[0] == "systemctl"]
LEGACY = {"citadel-lab-dns.conf": "lab.meridian.test", "platform-dns.conf": "lab.thepudding.eu"}
def _legacy(root, files=LEGACY, server="10.0.20.25"):
    directory = root / "etc/systemd/resolved.conf.d"
    directory.mkdir(parents=True, exist_ok=True)
    for name, domain in files.items():
        (directory / name).write_text(f"[Resolve]\nDNS={server}\nDomains=~{domain}\n")
    return directory
def _platform(root, n=0, domain="lab.meridian.test", dropin=True, forward=True):
    if dropin:
        directory = root / "etc/systemd/resolved.conf.d"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"thepudding-{n}.conf").write_text(f"# thepudding DNS {domain} (10.{n}.0.0/16)\n[Resolve]\nDNS=127.0.0.153\nDomains=~{domain}\n")
    if forward:
        directory = root / ws.FORWARDER_DIR
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"thepudding-{n}.conf").write_text(f"server=/{domain}/10.{n}.20.25\n")
def _migrate(root, dns, which=lambda name: f"/usr/bin/{name}"):
    out = io.StringIO()
    done = ws.migrate_legacy_dns(root=root, run=dns, which=which, out=out)
    return done, out.getvalue()
def test_migrate_moves_the_legacy_files_when_the_forwarder_answers_and_the_drop_in_exists(tmp_path):
    directory = _legacy(tmp_path)
    _platform(tmp_path)
    dns = Dns(served={"lab.meridian.test"}, forwarded={"lab.meridian.test"})
    done, text = _migrate(tmp_path, dns)
    backup = tmp_path / "root/thepudding-dns-backup"
    assert sorted(p.name for p in backup.iterdir()) == ["citadel-lab-dns.conf", "platform-dns.conf"]
    assert stat.S_IMODE(os.stat(backup).st_mode) == 0o700
    assert sorted(p.name for p in directory.iterdir()) == ["thepudding-0.conf"], "only the platform's own file stays"
    assert dns.moved() == [["systemctl", "restart", "systemd-resolved"]]
    assert "mv /root/thepudding-dns-backup/*.conf /etc/systemd/resolved.conf.d/" in text, "the rollback line is printed"
    assert len(done) >= 2
def test_a_domain_the_legacy_server_no_longer_serves_needs_no_forwarder_and_goes_too(tmp_path):
    directory = _legacy(tmp_path, {"platform-dns.conf": "lab.thepudding.eu"})
    dns = Dns()
    _migrate(tmp_path, dns)
    assert not (directory / "platform-dns.conf").exists() and (tmp_path / "root/thepudding-dns-backup/platform-dns.conf").exists()
    assert not any(c[-3:-1] == ["@127.0.0.153", "lab.thepudding.eu"] for c in dns.calls), "a gone domain is not asked of the forwarder"
@pytest.mark.parametrize("forwarded,dropin,forward,reason", [
    (set(), True, True, "does not answer"),
    ({"lab.meridian.test"}, False, True, "thepudding-<N>.conf"),
    ({"lab.meridian.test"}, True, False, "dns-forward"),
], ids=["forwarder-silent", "no-resolved-drop-in", "no-forwarder-file"])
def test_migrate_stops_and_moves_nothing_when_a_served_domain_is_not_ready(tmp_path, forwarded, dropin, forward, reason):
    directory = _legacy(tmp_path)
    _platform(tmp_path, dropin=dropin, forward=forward)
    dns = Dns(served={"lab.meridian.test"}, forwarded=forwarded)
    with pytest.raises(ws.SetupError, match="nothing was moved") as error:
        _migrate(tmp_path, dns)
    assert reason in str(error.value) and "lab.meridian.test" in str(error.value)
    assert sorted(p.name for p in directory.glob("*.conf") if not p.name.startswith("thepudding-")) == sorted(LEGACY), "both files stay"
    assert not (tmp_path / "root/thepudding-dns-backup").exists() and dns.moved() == []
def test_the_drop_in_of_another_domain_does_not_count(tmp_path):
    _legacy(tmp_path)
    _platform(tmp_path, n=1, domain="throwaway.meridian.test")
    with pytest.raises(ws.SetupError, match="lab.meridian.test"):
        _migrate(tmp_path, Dns(served={"lab.meridian.test"}, forwarded={"lab.meridian.test"}))
def test_the_error_names_the_helper_commands_that_make_the_domain_ready(tmp_path):
    _legacy(tmp_path, {"citadel-lab-dns.conf": "lab.meridian.test"})
    with pytest.raises(ws.SetupError) as error:
        _migrate(tmp_path, Dns(served={"lab.meridian.test"}))
    assert "workstation-helper dns-forward <N> lab.meridian.test 10.<N>.20.25" in str(error.value)
    assert "workstation-helper dns-resolve <N> lab.meridian.test" in str(error.value)
def test_without_legacy_files_there_is_nothing_to_migrate_and_nothing_runs(tmp_path):
    _platform(tmp_path)
    dns = Dns()
    done, text = _migrate(tmp_path, dns)
    assert done == [] and "nothing to migrate" in text and dns.calls == []
    assert not (tmp_path / "root/thepudding-dns-backup").exists()
def test_a_file_with_a_dns_server_and_no_routing_domain_is_left_alone_and_named(tmp_path):
    directory = _legacy(tmp_path, {"vpn.conf": "x"})
    (directory / "vpn.conf").write_text("[Resolve]\nDNS=10.9.9.9\n")
    (directory / "other.conf").write_text("[Resolve]\nLLMNR=no\n")
    done, text = _migrate(tmp_path, Dns())
    assert done == [] and (directory / "vpn.conf").exists() and (directory / "other.conf").exists()
    assert "vpn.conf" in text and "other.conf" not in text
def test_the_platform_s_own_files_and_the_catch_all_domain_are_never_moved(tmp_path):
    directory = _legacy(tmp_path, {"all.conf": "."})
    _platform(tmp_path)
    done, text = _migrate(tmp_path, Dns(served={"."}, forwarded={"."}))
    assert done == [] and (directory / "all.conf").exists() and (directory / "thepudding-0.conf").exists()
def test_migrate_needs_dig_and_stops_before_it_moves_anything(tmp_path):
    directory = _legacy(tmp_path)
    with pytest.raises(ws.SetupError, match="dig"):
        _migrate(tmp_path, Dns(), which=lambda name: None)
    assert (directory / "citadel-lab-dns.conf").exists()
def test_migrate_puts_the_files_back_when_resolved_does_not_restart(tmp_path):
    directory = _legacy(tmp_path)
    _platform(tmp_path)
    dns = Dns(served={"lab.meridian.test"}, forwarded={"lab.meridian.test"}, restart=(1, "Job failed"))
    with pytest.raises(ws.SetupError, match="restored"):
        _migrate(tmp_path, dns)
    assert sorted(p.name for p in directory.glob("*.conf")) == ["citadel-lab-dns.conf", "platform-dns.conf", "thepudding-0.conf"]
    assert dns.moved() == [["systemctl", "restart", "systemd-resolved"]] * 2, "resolved is restarted again with the files back"
def test_migrate_puts_the_files_back_when_the_forwarder_stops_answering_after_the_move(tmp_path):
    directory = _legacy(tmp_path)
    _platform(tmp_path)
    class Dropping(Dns):
        def __call__(self, argv):
            if argv[:2] == ["systemctl", "restart"] and len(self.moved()) == 0:
                self.forwarded = set()
            return super().__call__(argv)
    with pytest.raises(ws.SetupError, match="restored"):
        _migrate(tmp_path, Dropping(served={"lab.meridian.test"}, forwarded={"lab.meridian.test"}))
    assert (directory / "citadel-lab-dns.conf").exists()
def test_a_second_migration_keeps_the_first_backup(tmp_path):
    _legacy(tmp_path, {"citadel-lab-dns.conf": "lab.meridian.test"})
    _platform(tmp_path)
    dns = Dns(served={"lab.meridian.test"}, forwarded={"lab.meridian.test"})
    _migrate(tmp_path, dns)
    _legacy(tmp_path, {"citadel-lab-dns.conf": "lab.meridian.test"})
    _migrate(tmp_path, dns)
    names = sorted(p.name for p in (tmp_path / "root/thepudding-dns-backup").iterdir())
    assert len(names) == 2 and names[0] == "citadel-lab-dns.conf" and names[1].startswith("citadel-lab-dns.conf.")
def test_the_cli_offers_migrate_legacy_dns_and_refuses_it_without_root(monkeypatch, capsys):
    monkeypatch.setattr(ws.os, "geteuid", lambda: 1000)
    assert ws.main(["migrate-legacy-dns"]) == 2 and "migrate-legacy-dns" in capsys.readouterr().err
def test_the_cli_runs_the_migration_and_reports_a_stop_as_exit_1(monkeypatch, capsys):
    monkeypatch.setattr(ws.os, "geteuid", lambda: 0)
    def stop(**_kw):
        raise ws.SetupError("nothing was moved: the forwarder does not answer")
    monkeypatch.setattr(ws, "migrate_legacy_dns", stop)
    assert ws.main(["migrate-legacy-dns"]) == 1 and "nothing was moved" in capsys.readouterr().err
def test_the_testing_guide_runs_the_precondition_one_step_at_a_time_and_migrates_with_the_command():
    from pathlib import Path
    guide = (Path(__file__).resolve().parents[2] / "docs/TESTING.md").read_text(encoding="utf-8")
    start = guide.index("(1) The one-time setup")
    text = guide[start:guide.index("**2. The phase 0.2 gates")]
    blocks = [b for b in text.split("```bash")[1:]]
    assert blocks[0].lstrip().startswith('test -f scripts/installer/workstation_setup.py || { echo "run from the thepudding clone"; exit 1; }')
    assert "sudo python3 scripts/installer/workstation_setup.py migrate-legacy-dns" in text
    for block in (b.split("```")[0] for b in blocks):
        assert "mv /etc/systemd/resolved.conf.d" not in block, "the legacy files move only through the command"
        assert not ("dns-forward" in block and "dns-resolve" in block), "the registration steps are separate blocks"
    assert text.count("Check the output before you go on") >= 7


def test_without_systemd_resolved_the_setup_stops_before_it_writes_or_installs_anything(tmp_path):
    box = Box(resolved_active=False)
    box.user = "alice"
    with pytest.raises(ws.SetupError, match="systemd-resolved.service is not active.*Nothing was installed"):
        ws.install(root=tmp_path, environ={"SUDO_USER": "alice"}, run=box, chown=lambda _p: None, which=box.which, out=io.StringIO())
    assert box.calls == [["systemctl", "is-active", ws.RESOLVED_UNIT]], "the check is the first command, and the only one"
    assert not any(tmp_path.rglob("*")), "nothing was written: no helper, no sudoers rule, no unit"


def test_the_resolved_check_comes_before_the_helper_the_rule_and_the_package(tmp_path):
    _, box = _install(tmp_path)
    assert box.calls[0] == ["systemctl", "is-active", ws.RESOLVED_UNIT]
