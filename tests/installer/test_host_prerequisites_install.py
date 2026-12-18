"""The setup wizard installs the host prerequisites itself (spec: host-prerequisites-auto-install; owner decisions 2026-12-13 and
2026-12-14). ``sudo`` and ``iputils-arping`` are installed over the wizard's root SSH, non-interactively and nothing else; the index is
refreshed once only when the install shows a stale index ("Unable to locate package", no candidate, a 404 on a fetch); a refresh that a
repository refuses with 401 (the enterprise repository without a subscription) is a warning, never a stop and never a repository change.
``--no-install-prerequisites`` keeps today's stop. Offline: a fake host that answers the check, dpkg-query, the install and the refresh.
"""
from __future__ import annotations

import json
import subprocess

import pytest

import cluster_env_wizard as wiz
import proxmox_discover as pd
import test_proxmox_discover as tpd
from test_proxmox_discover import home  # noqa: F401 (the fixture)

LOCATE = "Reading package lists...\nE: Unable to locate package iputils-arping\n"
NO_CANDIDATE = "E: Package 'sudo' has no installation candidate\n"
FETCH_404 = ("Err:1 http://deb.debian.org/debian bookworm/main amd64 iputils-arping amd64 3:20221126-1\n  404  Not Found [IP: 151.101.2.132 80]\n"
             "E: Failed to fetch http://deb.debian.org/debian/pool/main/i/iputils/iputils-arping_20221126-1_amd64.deb  404  Not Found "
             "[IP: 151.101.2.132 80]\nE: Unable to fetch some archives, maybe run apt-get update or try with --fix-missing?\n")
ENTERPRISE_401 = ("Hit:1 http://deb.debian.org/debian bookworm InRelease\nErr:2 https://enterprise.proxmox.com/debian/pve bookworm InRelease\n"
                  "  401  Unauthorized [IP: 212.224.123.70 443]\nReading package lists...\n"
                  "E: Failed to fetch https://enterprise.proxmox.com/debian/pve/dists/bookworm/InRelease  401  Unauthorized [IP: 212.224.123.70 443]\n"
                  "E: The repository 'https://enterprise.proxmox.com/debian/pve bookworm InRelease' is not signed.\n")
LOCK = "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 1234 (unattended-upgr)\n"


class Host(tpd.FakeHost):
    """A Proxmox host with or without the prerequisites. ``installs``: the (exit, output) of each install attempt in turn (a success
    installs what was asked); ``update``: the (exit, output) of the refresh; ``fixed``: whether a successful install really fixes it."""

    def __init__(self, sudo=True, arping="iputils", installs=((0, "Setting up ...\n"),), update=(0, "Hit:1 ...\n"), fixed=True, **kw):
        super().__init__(**kw)
        self.sudo, self.arping, self.installs, self.update, self.fixed = sudo, arping, list(installs), update, fixed

    def __call__(self, argv, env=None):
        argv = list(argv)
        command = argv[-1] if argv[0] == "ssh" else ""
        if command == pd.PREREQUISITE_CHECK:
            self.calls.append((argv, None))
            lines = (["sudo=ok"] if self.sudo else []) + (["arping=iputils"] if self.arping == "iputils" else
                                                         ["arping=other"] if self.arping == "other" else [])
            return 0, "\n".join(lines) + "\n"
        if command.startswith("dpkg-query"):
            self.calls.append((argv, None))
            return (0, "install ok installed") if self.arping == "other" else (1, "")
        if " install " in command:
            self.calls.append((argv, None))
            rc, out = self.installs.pop(0)
            if rc == 0 and self.fixed:
                self.sudo = self.sudo or "sudo" in command.split()
                self.arping = "iputils" if "iputils-arping" in command.split() else self.arping
            return rc, out
        if command.endswith("update 2>&1"):
            self.calls.append((argv, None))
            return self.update
        return super().__call__(argv, env)

    def apt(self):
        return [c for c in self.commands() if "apt-get" in c]


def _run(home, fake, **kw):  # noqa: F811
    report: dict = {}
    values, path, text = tpd.run(home, fake, report=report, **kw)
    return report, path, text


def _stop(home, fake, **kw):  # noqa: F811
    report: dict = {}
    with pytest.raises(pd.DiscoverError) as info:
        tpd.run(home, fake, report=report, **kw)
    assert not (home / "cluster.dev.env").exists(), "nothing is written after a stop"
    return info.value, report


# --- AC-1, AC-2: exactly the missing packages, non-interactive and minimal ------------------------------------------------------


@pytest.mark.parametrize("host_kw, names", [({"sudo": False, "arping": None}, "sudo iputils-arping"),
                                            ({"sudo": False}, "sudo"), ({"arping": "other"}, "iputils-arping")])
def test_the_missing_packages_are_installed_in_one_command_and_the_run_continues(home, host_kw, names):  # noqa: F811
    fake = Host(**host_kw)
    report, path, _ = _run(home, fake)
    assert fake.apt() == [f"DEBIAN_FRONTEND=noninteractive timeout 600 apt-get -o DPkg::Lock::Timeout=120 install -y "
                          f"--no-install-recommends {names} 2>&1"]
    assert path.exists()
    checks = [c for c in fake.commands() if c == pd.PREREQUISITE_CHECK]
    assert len(checks) == 2, "the check runs again after the install (AC-4)"
    first_pvesh = next(i for i, c in enumerate(fake.commands()) if c.startswith("pvesh"))
    assert all(i < first_pvesh for i, c in enumerate(fake.commands()) if "apt-get" in c), "the install is in the root-access step"


def test_both_present_runs_no_install(home):  # noqa: F811
    fake = Host()
    report, _, _ = _run(home, fake)
    assert fake.apt() == [] and not any(c.startswith("dpkg-query") for c in fake.commands())
    assert report["host_prerequisites"] == {"checked": ["sudo", "iputils-arping"], "missing": [], "installed": [], "replaced": [],
                                            "refreshed": False, "warnings": [], "action": "none"}


def test_the_install_never_upgrades_or_names_another_package(home):  # noqa: F811
    fake = Host(sudo=False, arping="other")
    _run(home, fake)
    for command in fake.apt():
        assert not any(word in command.split() for word in ("upgrade", "dist-upgrade", "full-upgrade", "autoremove", "purge"))
        packages = command.split("--no-install-recommends ")[1].replace(" 2>&1", "").split() if " install " in command else []
        assert set(packages) <= set(pd.INSTALLABLE)


def test_a_name_outside_the_allow_list_is_refused_before_ssh():
    with pytest.raises(ValueError):
        pd.install_command(["sudo", "curl"])
    with pytest.raises(ValueError):
        pd.install_command(["sudo; rm -rf /"])


# --- R4: Debian's arping is replaced and reported ---------------------------------------------------------------------------------


def test_debian_arping_is_replaced_and_reported(home):  # noqa: F811
    fake = Host(arping="other")
    report, _, text = _run(home, fake)
    hp = report["host_prerequisites"]
    assert hp["action"] == "installed" and hp["missing"] == ["iputils-arping"] and hp["installed"] == ["iputils-arping"]
    assert hp["replaced"] == ["arping"]
    before = text.index("replaces Debian's arping")
    assert before < text.index("Installed iputils-arping"), "said before the install, reported after"
    assert "Replaced Debian's arping with iputils-arping" in text


def test_without_debian_arping_nothing_is_replaced(home):  # noqa: F811
    report, _, text = _run(home, Host(sudo=False, arping=None))
    assert report["host_prerequisites"]["replaced"] == [] and "replaces" not in text
    assert "Installed sudo on" in text and "Installed iputils-arping on" in text


# --- R2, AC-3: one refresh only on a stale index --------------------------------------------------------------------------------


@pytest.mark.parametrize("first", [LOCATE, NO_CANDIDATE, FETCH_404], ids=["unable-to-locate", "no-candidate", "fetch-404"])
def test_a_stale_index_is_refreshed_once_and_the_install_retried(home, first):  # noqa: F811
    fake = Host(sudo=False, arping=None, installs=[(100, first), (0, "Setting up ...\n")])
    report, path, _ = _run(home, fake)
    apt = fake.apt()
    assert [("install" if " install " in c else "update") for c in apt] == ["install", "update", "install"]
    assert apt[1] == "DEBIAN_FRONTEND=noninteractive timeout 600 apt-get -o DPkg::Lock::Timeout=120 update 2>&1"
    assert report["host_prerequisites"]["refreshed"] is True and path.exists()


def test_a_failing_refresh_still_leads_to_the_retry(home):  # noqa: F811
    fake = Host(sudo=False, installs=[(100, LOCATE), (0, "ok\n")], update=(100, "E: Some index files failed to download.\n"))
    report, path, _ = _run(home, fake)
    assert len(fake.apt()) == 3 and path.exists()
    warning = report["host_prerequisites"]["warnings"][0]
    assert warning["code"] == "package_index_refresh_failed" and warning["context"]["exit_status"] == "100"


def test_a_second_failure_stops_with_install_failed(home):  # noqa: F811
    fake = Host(sudo=False, installs=[(100, LOCATE), (100, LOCATE)])
    err, report = _stop(home, fake)
    assert err.code == "host_prerequisites_install_failed" and len(fake.apt()) == 3
    assert err.context["exit_status"] == "100" and "Unable to locate package" in err.context["output"]
    assert err.command == f"ssh root@{tpd.HOST} 'apt-get install -y sudo'", "today's command, to run by hand"
    assert report["host_prerequisites"]["action"] == "not_installed"


def test_another_failure_runs_no_refresh(home):  # noqa: F811
    fake = Host(sudo=False, installs=[(100, LOCK)])
    err, _ = _stop(home, fake)
    assert err.code == "host_prerequisites_install_failed" and len(fake.apt()) == 1, "the dpkg lock is not a stale index"
    assert "Could not get lock" in err.context["output"]


def test_the_failure_output_is_its_last_ten_lines(home):  # noqa: F811
    long = "".join(f"line {i}\n" for i in range(40)) + LOCK
    err, _ = _stop(home, Host(sudo=False, installs=[(100, long)]))
    assert err.context["output"].splitlines()[-1].startswith("E: Could not get lock") and len(err.context["output"].splitlines()) == 10


# --- R2a, AC-3a: the enterprise repository's 401 is a warning ---------------------------------------------------------------------


def test_the_enterprise_401_is_a_warning_and_the_run_continues(home):  # noqa: F811
    fake = Host(sudo=False, installs=[(100, LOCATE), (0, "ok\n")], update=(100, ENTERPRISE_401))
    report, path, text = _run(home, fake)
    warnings = report["host_prerequisites"]["warnings"]
    assert [w["code"] for w in warnings] == ["package_repository_unauthorized"]
    assert warnings[0]["context"]["repositories"] == "https://enterprise.proxmox.com/debian/pve/dists/bookworm/InRelease"
    assert "warning: " in text and "enterprise.proxmox.com" in text and path.exists()
    touched = [c for c in fake.commands() if c != pd.PREREQUISITE_CHECK and not c.startswith(("pvesh", "dpkg-query", "true"))
               and "apt-get" not in c]
    assert touched == [], f"no other command on the host (no repository change): {touched}"
    assert not any("/etc/apt" in c or "sources" in c for c in fake.commands())


def test_the_401_parser_reads_err_lines_when_there_is_no_failed_to_fetch():
    out = "Err:2 https://enterprise.proxmox.com/debian/ceph-quincy bookworm InRelease\n  401  Unauthorized [IP: 212.224.123.70 443]\n"
    assert pd.refused_repositories(out) == ["https://enterprise.proxmox.com/debian/ceph-quincy"]
    assert pd.refused_repositories("Hit:1 http://deb.debian.org/debian bookworm InRelease\n") == []


# --- AC-4, AC-7 ------------------------------------------------------------------------------------------------------------------


def test_a_check_that_still_finds_a_package_missing_stops(home):  # noqa: F811
    err, _ = _stop(home, Host(sudo=False, fixed=False))
    assert err.code == "host_prerequisites_install_failed" and "sudo" in str(err)


def test_an_install_that_times_out_is_install_failed(home):  # noqa: F811
    err, _ = _stop(home, Host(sudo=False, installs=[(124, "")]))
    assert err.code == "host_prerequisites_install_failed" and err.context["exit_status"] == "124"


def test_the_runner_catches_its_timeout(monkeypatch):
    def slow(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="ssh", timeout=900)
    monkeypatch.setattr(pd.subprocess, "run", slow)
    rc, out = pd.subprocess_runner(["ssh", "root@192.0.2.10", "true"])
    assert rc == 124 and "timed out" in out


# --- R6, AC-5: the opt-out keeps today's stop -------------------------------------------------------------------------------------


def test_the_opt_out_stops_as_before_and_installs_nothing(home):  # noqa: F811
    fake = Host(sudo=False, arping="other")
    err, report = _stop(home, fake, install_prerequisites=False)
    assert err.code == "host_prerequisites_missing" and fake.apt() == []
    assert err.command == f"ssh root@{tpd.HOST} 'apt-get install -y sudo iputils-arping'"
    assert report["host_prerequisites"]["action"] == "not_installed" and report["host_prerequisites"]["installed"] == []


# --- R7, R8, AC-6: the JSON documents ---------------------------------------------------------------------------------------------


def _cli(home, monkeypatch, fake, *extra):  # noqa: F811
    real = pd.discover
    monkeypatch.setattr(pd, "discover", lambda **kw: real(**kw, runner=fake, ssh_dir=home / ".ssh"))
    return wiz.main(["--env-file", str(home / "cluster.dev.env"), "--discover", "--host", tpd.HOST, "--domain", "lab.example.test",
                     *extra])


def test_the_json_result_carries_host_prerequisites(home, monkeypatch, capsys):  # noqa: F811
    assert _cli(home, monkeypatch, Host(sudo=False, arping="other"), "--json") == 0
    doc = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    hp = doc["host_prerequisites"]
    assert hp["action"] == "installed" and hp["missing"] == ["sudo", "iputils-arping"] and hp["replaced"] == ["arping"]


def test_with_json_a_failure_prints_one_json_document(home, monkeypatch, capsys):  # noqa: F811
    assert _cli(home, monkeypatch, Host(sudo=False), "--json", "--no-install-prerequisites") == 1
    captured = capsys.readouterr()
    doc = json.loads(captured.out.strip().splitlines()[-1])
    assert doc["error"]["code"] == "host_prerequisites_missing"
    assert doc["error"]["command"] == f"ssh root@{tpd.HOST} 'apt-get install -y sudo'"
    assert doc["env_file"].endswith("cluster.dev.env") and doc["host_prerequisites"]["action"] == "not_installed"
    assert f"  run: ssh root@{tpd.HOST} 'apt-get install -y sudo'" in captured.err, "the text lines stay"


def test_with_json_another_stop_is_discover_failed(home, monkeypatch, capsys):  # noqa: F811
    def stop(**_kw):
        raise pd.DiscoverError("The SSH key could not be installed.", command="ssh-copy-id -i k root@192.0.2.10")
    monkeypatch.setattr(pd, "discover", stop)
    assert wiz.main(["--env-file", str(home / "x.env"), "--discover", "--host", tpd.HOST, "--domain", "lab.example.test", "--json"]) == 1
    doc = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert doc["error"]["code"] == "discover_failed" and doc["error"]["command"].startswith("ssh-copy-id")


def test_without_json_a_failure_prints_no_json(home, monkeypatch, capsys):  # noqa: F811
    assert _cli(home, monkeypatch, Host(sudo=False), "--no-install-prerequisites") == 1
    out = capsys.readouterr().out
    assert not any(line.lstrip().startswith("{") for line in out.splitlines()), out


def test_the_cli_installs_by_default(home, monkeypatch):  # noqa: F811
    seen = {}
    monkeypatch.setattr(pd, "discover", lambda **kw: seen.update(kw) or {})
    wiz.main(["--env-file", str(home / "x.env"), "--discover", "--host", tpd.HOST, "--domain", "lab.example.test"])
    assert seen["install_prerequisites"] is True
    wiz.main(["--env-file", str(home / "x.env"), "--discover", "--host", tpd.HOST, "--domain", "lab.example.test",
              "--no-install-prerequisites"])
    assert seen["install_prerequisites"] is False
