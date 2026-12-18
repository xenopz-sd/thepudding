"""The launcher never waits on a sudo prompt in JSON mode (spec: fix-launcher-no-sudo-prompt, F-TP-19; AC-1 to AC-6).

An agent's process runner gives its child a pseudo-terminal, so a terminal on stdin cannot tell an agent from a person. The format can:
``--format json`` never prompts; ``--no-prompt`` and ``PUDDING_NONINTERACTIVE=1`` do the same in text mode. Since workstation-networking
(AC-6) nothing asks in any mode: the route goes through NetworkManager or the root-owned helper, else the one announced setup step.
"""

from __future__ import annotations

import io
import subprocess
import sys

import pytest

import consumer_apply as ca
import consumer_install as ci
from test_local_mode_install import FakeInstaller, manifest_with, repo, workstation_for  # noqa: F401 (fixture)
from test_local_mode_registration import FakeCluster, TODAY
from test_consumer_apply_launcher import FakeRunner, facts_doc, result_of


class _Tty(io.StringIO):
    def isatty(self):
        return True


def _apply(root, cluster, installer, *, fmt="json", no_prompt=False, environ=None, route=lambda _e, _v: (True, "ok"), monkeypatch=None):
    """run_apply as the CLI calls it: no explicit ``interactive``; stdin and stderr are terminals (as under an agent's pty)."""
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stderr", _Tty())
    out = io.StringIO()
    code = ca.run_apply(manifest_with(root), "cluster.dev.env", fmt, 2, out=out, runner=FakeRunner(facts=facts_doc()),
                        state_dir=root / ".apply-state", repo_root=root, probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY,
                        install_missing=True, installer=installer, route_probe=route, workstation=workstation_for(root, sudo=False),
                        install_timeout=60.0,
                        environ={"PATH": "/usr/bin", **(environ or {})}, no_prompt=no_prompt)
    return code, out.getvalue()


def test_json_mode_never_asks_for_the_sudo_password(repo, monkeypatch):  # AC-1
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    _apply(repo, cluster, installer, monkeypatch=monkeypatch)
    first = installer.calls[0]
    assert "--ask-become-pass" not in first["argv"] and "devmachine_apply=true" not in first["argv"]
    assert first["interactive"] is False


@pytest.mark.parametrize("switch", ["flag", "env"])
def test_the_switches_stop_the_prompt_in_text_mode(repo, monkeypatch, switch):  # AC-2
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    _apply(repo, cluster, installer, fmt="text", no_prompt=switch == "flag",
           environ={"PUDDING_NONINTERACTIVE": "1"} if switch == "env" else None, monkeypatch=monkeypatch)
    assert "--ask-become-pass" not in installer.calls[0]["argv"] and installer.calls[0]["interactive"] is False


def test_a_person_at_a_terminal_in_text_mode_is_not_asked_either(repo, monkeypatch):  # AC-3, now workstation-networking AC-6
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    _apply(repo, cluster, installer, fmt="text", monkeypatch=monkeypatch)
    assert "--ask-become-pass" not in installer.calls[0]["argv"] and installer.calls[0]["interactive"] is False


def test_text_mode_with_stderr_redirected_does_not_ask(repo, monkeypatch):
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    ca.run_apply(manifest_with(repo), "cluster.dev.env", "text", 2, out=io.StringIO(), runner=FakeRunner(facts=facts_doc()),
                 state_dir=repo / ".apply-state", repo_root=repo, probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY,
                 install_missing=True, installer=installer, route_probe=lambda _e, _v: (True, "ok"),
                 workstation=workstation_for(repo, sudo=False),
                 environ={"PATH": "/usr/bin"})
    assert installer.calls[0]["interactive"] is False


def test_the_non_interactive_installer_gives_the_child_no_terminal(monkeypatch, tmp_path):  # AC-4
    seen = {}

    class FakePopen:
        def __init__(self, argv, **kw):
            seen.update(kw)
            self.pid = 1

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    assert ci.default_installer(["true"], {}, (), tmp_path, 5.0, False) == (0, False)
    assert seen["stdin"] is subprocess.DEVNULL and seen["start_new_session"] is True
    seen.clear()
    ci.default_installer(["true"], {}, (), tmp_path, 5.0, True)
    assert "stdin" not in seen or seen["stdin"] is None, "a person at a terminal keeps it for the one sudo prompt"
    assert seen["start_new_session"] is False


def test_json_mode_without_sudo_and_route_reports_the_route_with_the_note(repo, monkeypatch):  # AC-5
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, text = _apply(repo, cluster, installer, route=lambda _e, v: (False, f"VLAN {v}: traffic goes via 192.168.0.1"),
                        monkeypatch=monkeypatch)
    doc = result_of(text)
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "workstation_route_missing" and err["retryable"] is False and err["remedy"]["kind"] == "operator"
    assert err["context"]["workstation_steps"] == "route: announced" and err["remedy"]["command"].endswith("workstation_setup.py install")
    assert doc["mutated"] is False and installer.calls == []


def test_the_cli_and_the_reference_document_both_switches(capsys):  # AC-6
    assert ca.main(["apply", "--help"]) == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "--no-prompt" in help_text and "PUDDING_NONINTERACTIVE" in help_text
    from pathlib import Path
    ref = " ".join((Path(ca.__file__).resolve().parents[2] / "docs" / "CONSUMER-APPLY-REFERENCE.md").read_text(encoding="utf-8").split())
    assert "--no-prompt" in ref and "PUDDING_NONINTERACTIVE=1" in ref and "never asks for a password" in ref
