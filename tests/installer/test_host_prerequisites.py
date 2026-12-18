"""The Proxmox host's two prerequisites (spec: host-prerequisites; owner decision 2026-12-13).

The gateway role runs ``sudo`` on the host and ``status`` runs iputils ``arping`` there; a Proxmox VE host installed from the ISO has
neither (Debian's other ``arping`` package has another command line). Instead of changing the roles, both are documented prerequisites,
and the wizard checks them over SSH in its root-access step: if either is missing, it stops before it writes anything and prints one
install command.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import proxmox_discover as pd
import test_proxmox_discover as tpd
from test_proxmox_discover import home  # noqa: F401 (the fixture)

REPO = Path(__file__).resolve().parents[2]
CHECK = pd.PREREQUISITE_CHECK


class Host(tpd.FakeHost):
    def __init__(self, sudo=True, arping="iputils", **kw):
        super().__init__(**kw)
        self.sudo, self.arping = sudo, arping

    def __call__(self, argv, env=None):
        if list(argv)[0] == "ssh" and list(argv)[-1] == CHECK:
            self.calls.append((list(argv), None))
            lines = (["sudo=ok"] if self.sudo else []) + (["arping=iputils"] if self.arping == "iputils" else
                                                         ["arping=other"] if self.arping == "other" else [])
            return 0, "\n".join(lines) + "\n"
        return super().__call__(argv, env)


def test_both_present_is_nothing_missing():
    assert pd.missing_prerequisites("sudo=ok\narping=iputils\n") == []


@pytest.mark.parametrize("out, missing", [("arping=iputils\n", ["sudo"]), ("sudo=ok\n", ["iputils-arping"]),
                                          ("sudo=ok\narping=other\n", ["iputils-arping"]), ("", ["sudo", "iputils-arping"])])
def test_what_is_missing(out, missing):
    assert pd.missing_prerequisites(out) == missing


def test_the_check_is_one_read_only_command():
    assert "apt" not in CHECK and "install" not in CHECK
    assert "command -v sudo" in CHECK and "arping -V" in CHECK and "iputils" in CHECK


def test_the_install_command_names_only_what_is_missing():
    assert pd.prerequisite_command("192.0.2.10", ["iputils-arping"]) == "ssh root@192.0.2.10 'apt-get install -y iputils-arping'"
    assert pd.prerequisite_command("192.0.2.10", ["sudo", "iputils-arping"]) == \
        "ssh root@192.0.2.10 'apt-get install -y sudo iputils-arping'"


@pytest.mark.parametrize("host_kw, missing", [({"sudo": False}, "sudo"), ({"arping": "other"}, "iputils-arping"),
                                               ({"arping": None}, "iputils-arping"), ({"sudo": False, "arping": None}, "sudo iputils-arping")])
def test_the_wizard_stops_in_the_root_access_step_with_one_command(home, host_kw, missing):
    fake = Host(**host_kw)  # --no-install-prerequisites: today's stop (host-prerequisites-auto-install R6)
    with pytest.raises(pd.DiscoverError) as info:
        tpd.run(home, fake, install_prerequisites=False)
    assert info.value.command == f"ssh root@{tpd.HOST} 'apt-get install -y {missing}'"
    assert "sudo" in str(info.value) or "arping" in str(info.value)
    assert not (home / "cluster.dev.env").exists(), "nothing is written"
    assert not any(c.startswith("pvesh") for c in fake.commands()), "the check runs before anything else is read"


def test_the_wizard_checks_right_after_the_key_is_installed(home):
    fake = Host(key_installed=False, sudo=False)
    with pytest.raises(pd.DiscoverError) as info:
        tpd.run(home, fake, ask_password=lambda _p: "SENTINEL-root-pw", install_prerequisites=False)
    assert info.value.command.endswith("'apt-get install -y sudo'")
    assert any(a[0] == "ssh-copy-id" for a, _ in fake.calls)


def test_with_both_present_the_wizard_writes_the_file(home):
    _, path, _ = tpd.run(home, Host())
    assert path.exists()


def test_the_cli_prints_the_one_command(home, monkeypatch, capsys):
    import cluster_env_wizard as wiz

    def stop(**_kw):
        raise pd.DiscoverError("The Proxmox host lacks sudo.", command="ssh root@192.0.2.10 'apt-get install -y sudo'")

    monkeypatch.setattr(pd, "discover", stop)
    assert wiz.main(["--env-file", str(home / "x.env"), "--discover", "--host", "192.0.2.10", "--domain", "lab.example.test"]) == 1
    err = capsys.readouterr().err
    assert "  run: ssh root@192.0.2.10 'apt-get install -y sudo'" in err


def test_the_quick_start_and_the_skill_name_both_prerequisites():
    readme = " ".join((REPO / "README.md").read_text(encoding="utf-8").split())
    quick = readme[readme.index("## Quick start"):readme.index("## Use the platform from your project")]
    assert "`sudo`" in quick and "`iputils-arping`" in quick and "apt-get install -y sudo iputils-arping" in quick
    skill = " ".join((REPO / "skills" / "thepudding" / "SKILL.md").read_text(encoding="utf-8").split())
    start = skill.index("## 0. Find the platform")
    section = skill[start:skill.index("## Rules", start)]
    assert "`sudo`" in section and "`iputils-arping`" in section


def test_the_quick_start_and_the_skill_describe_the_install_and_the_opt_out():  # host-prerequisites-auto-install R10, AC-8
    readme = " ".join((REPO / "README.md").read_text(encoding="utf-8").split())
    quick = readme[readme.index("## Quick start"):readme.index("## Use the platform from your project")]
    assert "installs `sudo` and `iputils-arping`" in quick and "`--no-install-prerequisites`" in quick
    assert "replaces Debian's `arping`" in quick
    skill = " ".join((REPO / "skills" / "thepudding" / "SKILL.md").read_text(encoding="utf-8").split())
    start = skill.index("## 0. Find the platform")
    section = skill[start:skill.index("## Rules", start)]
    assert "`host_prerequisites`" in section and "`host_prerequisites_missing`" in section
    assert "`host_prerequisites_install_failed`" in section and "`package_repository_unauthorized`" in section
