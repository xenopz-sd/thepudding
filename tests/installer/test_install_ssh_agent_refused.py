"""A failed install whose output shows the SSH agent refusing to sign (fix-install-ssh-agent-refused).

`apply --install-missing` scans the captured output of a failed install, without printing it again or keeping it, for "agent refused
operation" or "sign_and_send_pubkey: signing failed". When one is there, the error has `context.reason: ssh_agent_refused` (not
`install_failed`) and `remedy.description` "the SSH agent refused to sign: unlock or approve it for the whole run, then run the same
command". Offline: injected installers, and the real default installer on a tiny child process.
"""
from __future__ import annotations
import io
import json
import sys
from pathlib import Path

import pytest

import consumer_apply as ca
import consumer_install as ci
from test_consumer_apply_launcher import FakeRunner, facts_doc, result_of
from test_local_mode_install import TODAY, FakeInstaller, manifest_with, workstation_for
from test_local_mode_registration import FakeCluster, repo  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
HINT = "the SSH agent refused to sign: unlock or approve it for the whole run, then run the same command"
SECRET_LINE = "SENTINEL-output-line-never-in-the-result"


class Failing(FakeInstaller):
    """Fails the named playbook; ``findings`` is what the default installer's scan would report for its output."""
    def __init__(self, root, cluster, fail_on, findings=frozenset()):
        super().__init__(root, cluster)
        self.fail_on_name, self.findings = fail_on, findings

    def __call__(self, argv, env, pass_fds, cwd, timeout, interactive):
        rc, timed_out = super().__call__(argv, env, pass_fds, cwd, timeout, interactive)
        playbook = next(a.split("/")[-1] for a in argv if a.endswith(".yml") and "playbooks/" in a)
        if playbook == self.fail_on_name:
            return (2, False, self.findings) if self.findings else (2, False)
        return rc, timed_out


def _apply(repo, installer, cluster):
    out = io.StringIO()
    code = ca.run_apply(manifest_with(repo), "cluster.dev.env", "json", 2, out=out, runner=FakeRunner(facts=facts_doc()),
                        state_dir=repo / ".apply-state", repo_root=repo, probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY,
                        install_missing=True, installer=installer, route_probe=lambda _e, _v: (True, "ok"),
                        workstation=workstation_for(repo), environ={"PATH": "/usr/bin"})
    return code, result_of(out.getvalue())


# --- the scan -------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("line", [
    b"fatal: [svc07]: UNREACHABLE! => {\"msg\": \"Failed to connect: sign_and_send_pubkey: signing failed for ED25519 \\\"key\\\" from agent: agent refused operation\"}\n",
    b"root@10.0.20.10: Permission denied (publickey). sign_and_send_pubkey: signing failed for RSA \"id\" from agent: agent refused operation\n",
    b"Agent refused operation\n",
    "sign_and_send_pubkey: SIGNING FAILED for ED25519\n",
])
def test_the_scan_finds_either_phrase_in_any_case(line):
    found: set[str] = set()
    ci.scan_line(line, found)
    assert found == {"ssh_agent_refused"}


@pytest.mark.parametrize("line", [b"Permission denied (publickey).\n", b"agent refused\n", b"\xff\xfe broken bytes\n", b""])
def test_other_lines_find_nothing(line):
    found: set[str] = set()
    ci.scan_line(line, found)
    assert found == set()


# --- the error ------------------------------------------------------------------------------------------------------------------------------
def test_an_agent_refusal_is_reason_ssh_agent_refused_with_the_hint(repo):
    cluster = FakeCluster()
    code, doc = _apply(repo, Failing(repo, cluster, "svc-07-bootstrap.yml", frozenset({"ssh_agent_refused"})), cluster)
    (err,) = doc["errors"]
    assert code == 5 and err["code"] == "run_failed" and err["retryable"] is True
    assert err["context"]["reason"] == "ssh_agent_refused" and err["context"]["service"] == "SVC-07"
    assert err["remedy"]["description"] == HINT and err["remedy"]["command"].endswith("--install-missing")
    assert doc["installs"][-1] == {**doc["installs"][-1], "service": "SVC-07", "outcome": "failed"}


def test_a_failure_without_the_phrases_stays_install_failed(repo):
    cluster = FakeCluster()
    code, doc = _apply(repo, Failing(repo, cluster, "svc-07-bootstrap.yml"), cluster)
    err = doc["errors"][0]
    assert code == 5 and err["context"]["reason"] == "install_failed" and HINT not in err["remedy"]["description"]


def test_a_timeout_stays_install_timeout_even_with_the_phrases(repo):
    cluster = FakeCluster()

    class Hanging(FakeInstaller):
        def __call__(self, argv, env, pass_fds, cwd, timeout, interactive):
            super().__call__(argv, env, pass_fds, cwd, timeout, interactive)
            return None, True, frozenset({"ssh_agent_refused"})

    code, doc = _apply(repo, Hanging(repo, cluster), cluster)
    assert code == 5 and doc["errors"][0]["context"]["reason"] == "install_timeout"


def test_a_successful_install_with_the_phrases_is_not_an_error(repo):
    cluster = FakeCluster()

    class Noisy(FakeInstaller):
        def __call__(self, argv, env, pass_fds, cwd, timeout, interactive):
            rc, timed_out = super().__call__(argv, env, pass_fds, cwd, timeout, interactive)
            return rc, timed_out, frozenset({"ssh_agent_refused"})  # a retried connection that then worked

    code, doc = _apply(repo, Noisy(repo, cluster), cluster)
    assert code == 0 and doc["errors"] == []


# --- the real default installer: captured, passed through, scanned, never kept -------------------------------------------------------------
def _child(tmp_path, text: str, rc: int) -> list[str]:
    script = tmp_path / "child.py"
    script.write_text(f"import sys\nsys.stdout.write({text!r}.split('|')[0])\nsys.stderr.write({text!r}.split('|')[1])\nsys.exit({rc})\n")
    return [sys.executable, str(script)]


def test_the_default_installer_scans_stdout_and_stderr_and_returns_only_the_finding(tmp_path, capfd):
    argv = _child(tmp_path, f"{SECRET_LINE}\n|debug1: sign_and_send_pubkey: signing failed for ED25519 from agent: agent refused operation\n", 4)
    result = ci.default_installer(argv, {"PATH": "/usr/bin"}, (), tmp_path, 30.0, False)
    assert result == (4, False, frozenset({"ssh_agent_refused"}))
    assert SECRET_LINE not in json.dumps([str(x) for x in result]), "the output is never part of the return value"
    err = capfd.readouterr().err
    assert SECRET_LINE in err and "agent refused operation" in err, "the output still reaches stderr, as before"


def test_the_default_installer_without_a_finding_returns_two_values(tmp_path, capfd):
    assert ci.default_installer(_child(tmp_path, "ok\n|warning\n", 0), {"PATH": "/usr/bin"}, (), tmp_path, 30.0, False) == (0, False)
    assert ci.default_installer(_child(tmp_path, "x\n|Permission denied (publickey).\n", 2), {"PATH": "/usr/bin"}, (), tmp_path, 30.0,
                                False) == (2, False)
    capfd.readouterr()


def test_the_error_never_carries_the_output(repo):
    cluster = FakeCluster()
    code, doc = _apply(repo, Failing(repo, cluster, "svc-07-bootstrap.yml", frozenset({"ssh_agent_refused"})), cluster)
    assert code == 5 and SECRET_LINE not in json.dumps(doc) and "sign_and_send_pubkey" not in json.dumps(doc)


# --- the docs --------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("rel", ["docs/CONSUMER-APPLY-REFERENCE.md", "skills/thepudding/references/errors.md", "docs/AI-MANIFEST-AUTHORING.md"])
def test_the_reason_is_documented(rel):
    assert "ssh_agent_refused" in (REPO / rel).read_text(encoding="utf-8"), rel


def test_the_changelog_records_it():
    assert "ssh_agent_refused" in (REPO / "CHANGELOG.md").read_text(encoding="utf-8").split("## [0.24.0]", 1)[0]
