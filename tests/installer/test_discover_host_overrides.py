"""`cluster_env_wizard.py --discover --admin-source-cidr CIDR --sdn-bridge NAME --egress-interface NAME`.

The three values replace the discovered or absent defaults: ADMIN_SOURCE_CIDR (default: this workstation's /32 toward the host),
PLATFORM_SDN_BRIDGE and PLATFORM_EGRESS_INTERFACE (default: not written, the platform uses vmbr0). The CIDR and the names are validated
before any SSH; each interface is checked on the host with `ip -j link` over the discovery session, and a missing one stops before
anything is written. The chosen values are in the report (the `--json` result).
"""
from __future__ import annotations
import io
import json
from pathlib import Path

import pytest

import cluster_env_wizard as wiz
import proxmox_discover as pd
from test_proxmox_discover import FakeHost, HOST, SHAPE

LINKS = [{"ifname": "lo"}, {"ifname": "eno1"}, {"ifname": "vmbr0"}, {"ifname": "vmbr1"}, {"ifname": "bond0.100"}]
ROOT = Path(__file__).resolve().parents[2]


class LinkHost(FakeHost):
    """A FakeHost that also answers `ip -j link` and records how often it was asked."""
    def __init__(self, links=None, **kw):
        super().__init__(**kw)
        self.links = LINKS if links is None else links

    def __call__(self, argv, env=None):
        if argv[0] == "ssh" and argv[-1] == "ip -j link":
            self.calls.append((list(argv), None))
            return 0, json.dumps(self.links)
        return super().__call__(argv, env)


def discover(tmp_path, fake, env_file=None, **kw):
    (tmp_path / ".ssh").mkdir(exist_ok=True)
    (tmp_path / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAA test\n")
    (tmp_path / ".ssh" / "id_ed25519").write_text("PRIVATE\n")
    env_file = env_file or tmp_path / "cluster.dev.env"
    report: dict = {}
    values = pd.discover(host=HOST, domain="lab.example.test", env_file=env_file, runner=fake, ssh_dir=tmp_path / ".ssh", out=io.StringIO(),
                         report=report, persistence=lambda _v: {"persistent": True, "reason": "x"}, resolver_root=tmp_path / "r",
                         dns_resolves=lambda _n: False, **kw)
    return values, env_file, report


def link_calls(fake):
    return [a[-1] for a, _ in fake.calls if a[0] == "ssh" and a[-1] == "ip -j link"]


# --- without the options: as before ---------------------------------------------------------------------------------------------------------
def test_without_the_options_the_discovered_cidr_is_written_and_nothing_else_is_asked_or_written(tmp_path):
    fake = LinkHost()
    values, env_file, report = discover(tmp_path, fake)
    prefsrc = SHAPE["route_get"][0]["prefsrc"]
    assert values["ADMIN_SOURCE_CIDR"] == f"{prefsrc}/32" and link_calls(fake) == []
    text = env_file.read_text()
    assert "PLATFORM_SDN_BRIDGE" not in text and "PLATFORM_EGRESS_INTERFACE" not in text
    assert report["admin_source_cidr"] == f"{prefsrc}/32" and report["admin_source_cidr_reason"].startswith("discovered")
    assert report["sdn_bridge"] is None and report["egress_interface"] is None


# --- with the options -----------------------------------------------------------------------------------------------------------------------
def test_the_options_replace_the_defaults_are_checked_once_on_the_host_and_are_reported(tmp_path):
    fake = LinkHost()
    values, env_file, report = discover(tmp_path, fake, admin_cidr="198.51.100.0/24", sdn_bridge="vmbr1", egress_interface="bond0.100")
    text = env_file.read_text()
    assert "ADMIN_SOURCE_CIDR=198.51.100.0/24" in text and "PLATFORM_SDN_BRIDGE=vmbr1" in text and "PLATFORM_EGRESS_INTERFACE=bond0.100" in text
    assert values["ADMIN_SOURCE_CIDR"] == "198.51.100.0/24" and values["PLATFORM_SDN_BRIDGE"] == "vmbr1"
    assert link_calls(fake) == ["ip -j link"], "one read-only `ip -j link` over the discovery SSH session"
    assert report["admin_source_cidr"] == "198.51.100.0/24" and report["admin_source_cidr_reason"] == "--admin-source-cidr"
    assert report["sdn_bridge"] == "vmbr1" and report["egress_interface"] == "bond0.100"


def test_one_option_alone_writes_only_its_key(tmp_path):
    values, env_file, report = discover(tmp_path, LinkHost(), sdn_bridge="vmbr1")
    text = env_file.read_text()
    assert "PLATFORM_SDN_BRIDGE=vmbr1" in text and "PLATFORM_EGRESS_INTERFACE" not in text
    assert report["sdn_bridge"] == "vmbr1" and report["egress_interface"] is None


def test_a_value_already_in_the_file_is_kept_and_reported_when_the_option_is_absent(tmp_path):
    env_file = tmp_path / "cluster.dev.env"
    env_file.write_text("PLATFORM_SDN_BRIDGE=vmbr1\nPLATFORM_EGRESS_INTERFACE=vmbr0\n")
    _, _, report = discover(tmp_path, LinkHost(), env_file=env_file)
    assert report["sdn_bridge"] == "vmbr1" and report["egress_interface"] == "vmbr0"
    assert "PLATFORM_SDN_BRIDGE=vmbr1" in env_file.read_text()


# --- validation, before any SSH -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("value", ["not-a-cidr", "192.0.2.7/24", "0.0.0.0/0", "2001:db8::/32", "", "192.0.2.7/33"])
def test_an_invalid_cidr_is_refused_before_ssh_and_nothing_is_written(tmp_path, value):
    fake = LinkHost()
    with pytest.raises(pd.DiscoverError) as exc:
        discover(tmp_path, fake, admin_cidr=value)
    assert exc.value.code == "admin_source_cidr_invalid" and fake.calls == [] and not (tmp_path / "cluster.dev.env").exists()


@pytest.mark.parametrize("option,kw", [("--sdn-bridge", "sdn_bridge"), ("--egress-interface", "egress_interface")])
@pytest.mark.parametrize("value", ["vmbr 1", "1vmbr", "vmbr1;reboot", "a" * 16, "$(id)"])
def test_an_invalid_interface_name_is_refused_before_ssh(tmp_path, option, kw, value):
    fake = LinkHost()
    with pytest.raises(pd.DiscoverError) as exc:
        discover(tmp_path, fake, **{kw: value})
    assert exc.value.code == "interface_name_invalid" and option in str(exc.value) and fake.calls == []


@pytest.mark.parametrize("value", ["192.0.2.7/32", "198.51.100.0/24", "10.1.0.0/16"])
def test_valid_cidrs_are_accepted(value):
    assert pd.validate_admin_cidr(value) == value


# --- the host check -------------------------------------------------------------------------------------------------------------------------
def test_a_bridge_the_host_does_not_have_stops_before_anything_is_written_and_names_what_the_host_has(tmp_path):
    fake = LinkHost()
    with pytest.raises(pd.DiscoverError) as exc:
        discover(tmp_path, fake, sdn_bridge="vmbr9", egress_interface="vmbr1")
    assert exc.value.code == "host_interface_missing" and "--sdn-bridge vmbr9" in str(exc.value) and "--egress-interface" not in str(exc.value)
    assert "vmbr0" in str(exc.value) and exc.value.context == {"--sdn-bridge": "vmbr9"}
    assert exc.value.command == f"ssh root@{HOST} 'ip -j link'"
    assert not (tmp_path / "cluster.dev.env").exists(), "nothing written"
    assert not any("pvesh" in c for c in fake.commands()), "stopped before the discovery reads"


def test_both_missing_interfaces_are_named_together(tmp_path):
    with pytest.raises(pd.DiscoverError) as exc:
        discover(tmp_path, LinkHost(links=[{"ifname": "vmbr0"}]), sdn_bridge="vmbr8", egress_interface="vmbr9")
    assert exc.value.context == {"--sdn-bridge": "vmbr8", "--egress-interface": "vmbr9"}


def test_the_cidr_alone_needs_no_host_check(tmp_path):
    fake = LinkHost()
    discover(tmp_path, fake, admin_cidr="198.51.100.7/32")
    assert link_calls(fake) == []


# --- the CLI --------------------------------------------------------------------------------------------------------------------------------
ARGS = ["--env-file", "c.env", "--discover", "--host", "192.0.2.10", "--domain", "lab.example.test"]


def test_the_cli_passes_the_options_and_defaults_to_none(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(pd, "discover", lambda **kw: seen.update(kw) or {})
    args = ["--env-file", str(tmp_path / "c.env"), *ARGS[2:]]
    assert wiz.main([*args, "--admin-source-cidr", "198.51.100.0/24", "--sdn-bridge", "vmbr1", "--egress-interface", "vmbr0"]) == 0
    assert (seen["admin_cidr"], seen["sdn_bridge"], seen["egress_interface"]) == ("198.51.100.0/24", "vmbr1", "vmbr0")
    wiz.main(args)
    assert (seen["admin_cidr"], seen["sdn_bridge"], seen["egress_interface"]) == (None, None, None)


def test_the_json_result_carries_the_chosen_values_and_a_failure_carries_the_code(monkeypatch, tmp_path, capsys):
    def fake_discover(**kw):
        kw["report"].update({"admin_source_cidr": kw["admin_cidr"], "sdn_bridge": kw["sdn_bridge"], "egress_interface": None})
        return {}

    monkeypatch.setattr(pd, "discover", fake_discover)
    args = ["--env-file", str(tmp_path / "c.env"), *ARGS[2:], "--json"]
    assert wiz.main([*args, "--admin-source-cidr", "198.51.100.0/24", "--sdn-bridge", "vmbr1"]) == 0
    doc = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert doc["admin_source_cidr"] == "198.51.100.0/24" and doc["sdn_bridge"] == "vmbr1" and doc["egress_interface"] is None

    def refuse(**kw):
        raise pd.DiscoverError("no vmbr9", code="host_interface_missing", context={"--sdn-bridge": "vmbr9"})

    monkeypatch.setattr(pd, "discover", refuse)
    assert wiz.main([*args, "--sdn-bridge", "vmbr9"]) == 1
    doc = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert doc["error"]["code"] == "host_interface_missing" and doc["error"]["context"] == {"--sdn-bridge": "vmbr9"}


def test_the_help_lists_the_options(capsys):
    with pytest.raises(SystemExit):
        wiz.main(["--env-file", "c.env", "--help"])
    out = capsys.readouterr().out
    assert "--admin-source-cidr CIDR" in out and "--sdn-bridge NAME" in out and "--egress-interface NAME" in out


# --- the docs -------------------------------------------------------------------------------------------------------------------------------
def test_the_readme_the_example_file_and_the_changelog_describe_the_options():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert all(o in readme for o in ("--admin-source-cidr", "--sdn-bridge", "--egress-interface", "ip -j link"))
    example = (ROOT / "cluster.env.example").read_text(encoding="utf-8")
    assert "--sdn-bridge NAME" in example and "--admin-source-cidr" in example
    assert "--admin-source-cidr" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split("## [0.23.1]", 1)[0]  # added after v0.23.1 (Unreleased or a later version)
