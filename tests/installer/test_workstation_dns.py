"""The SVC-10 banner's workstation DNS lines and the drop-in names (spec workstation-networking; AC-11 of platform-address-plan: a
printed command overwrote another platform's drop-in). Since workstation-networking nothing writes a global drop-in any more: the
platform's own ``thepudding-<N>.conf`` files go through the local forwarder (``workstation_network``, the helper). Offline.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "installer"))
import workstation_dns as wd  # noqa: E402


def test_every_index_gets_thepudding_n_files_and_the_old_names_are_only_for_the_migration():
    assert wd.files(0) == ["/etc/thepudding/dnsmasq.d/thepudding-0.conf", "/etc/systemd/resolved.conf.d/thepudding-0.conf"]
    assert wd.files(1) == ["/etc/thepudding/dnsmasq.d/thepudding-1.conf", "/etc/systemd/resolved.conf.d/thepudding-1.conf"]
    assert wd.drop_in_path(0).endswith("/platform-dns.conf") and wd.drop_in_path(1).endswith("/platform-dns-1.conf")


def test_the_banner_names_the_platform_s_own_files_and_writes_no_global_drop_in():
    for index, server in ((0, "10.0.20.25"), (1, "10.1.20.25")):
        joined = "\n".join(wd.banner("platform.example.test", server, index))
        assert all(f in joined for f in wd.files(index)) and "127.0.0.153" in joined
        assert "workstation_network.py apply" in joined and "workstation_setup.py install" in joined
        assert "DNS=" not in joined and "tee /etc/systemd" not in joined and "platform-dns" not in joined
        assert "/etc/resolver/platform.example.test" in joined and "mkdir -p /etc/resolver" in joined


def test_a_banner_line_needs_no_backslash():  # the banner is printed as JSON by Ansible, which doubles every backslash
    assert not any("\\" in line for line in wd.banner("platform.example.test", "10.1.20.25", 1))


@pytest.mark.parametrize("domain, server, index", [("throwaway.meridian.test", "10.0.20.25", 1), ("Bad_Domain", "10.1.20.25", 1),
                                                    ("platform.example.test", "10.1.20.25", 256)])
def test_a_server_of_another_platform_or_a_bad_value_is_refused(domain, server, index, capsys):
    with pytest.raises(ValueError):
        wd.banner(domain, server, index)
    assert wd.main(["--domain", domain, "--server", server, "--platform-index", str(index), "--banner"]) == 2
    assert "workstation_dns_invalid" in capsys.readouterr().err


def test_the_cli_prints_the_banner_as_json_or_the_by_hand_command(capsys):
    assert wd.main(["--domain", "platform.example.test", "--server", "10.1.20.25", "--platform-index", "1", "--banner"]) == 0
    assert json.loads(capsys.readouterr().out) == wd.banner("platform.example.test", "10.1.20.25", 1)
    assert wd.main(["--domain", "platform.example.test", "--server", "10.1.20.25", "--platform-index", "1"]) == 0
    assert capsys.readouterr().out.strip() == wd.BY_HAND


def test_the_svc10_banner_takes_the_step_from_the_helper():
    text = (Path(__file__).resolve().parents[2] / "ansible/roles/svc10_handoff/tasks/main.yml").read_text(encoding="utf-8")
    assert "scripts/installer/workstation_dns.py" in text and "sudo tee /etc/systemd/resolved.conf.d/platform-dns.conf" not in text


def test_the_command_line_is_marked_internal_and_names_the_user_command(capsys):
    """The CLI exists for the svc10_handoff role only; its docstring and --help say so and name the user command."""
    assert "**Internal.**" in wd.__doc__ and "svc10_handoff" in wd.__doc__ and "workstation_network.py apply" in wd.__doc__
    with pytest.raises(SystemExit):
        wd.main(["--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "Internal: for the svc10_handoff role only" in help_text and "workstation_network.py apply" in help_text
