"""`consumer_apply.py register` is GitLab mode only (fix-register-local-noop).

Local mode (`REGISTRATION_MODE=local` or absent): register validates the manifest and exits 0 without contacting the platform (no
Proxmox read, no GitLab call) and without writing anything: `registration.registered_locally` is false, `mutated` is false, and the
result says that apply registers the slug in local mode. GitLab mode is unchanged: register opens the registration merge request.
"""
from __future__ import annotations
import io
import json

import pytest

import consumer_apply as ca
import consumer_apply_result as res
import consumer_register as creg
import proxmox_read as pr
from test_consumer_apply_launcher import put_manifest, result_of
from test_consumer_register import ENV, FakeGitLab, TODAY
from test_consumer_register import ENV_TEXT as GITLAB_TEXT
from test_local_mode_registration import ENV_TEXT as LOCAL_ABSENT_TEXT, registry, repo, snapshot  # noqa: F401

LOCAL_EXPLICIT_TEXT = LOCAL_ABSENT_TEXT + "REGISTRATION_MODE=local\n"


@pytest.fixture()
def no_platform(monkeypatch):
    """Any attempt to reach the platform fails the test: the Proxmox reader and the GitLab client."""
    def refuse(*_a, **_k):
        raise AssertionError("register contacted the platform in local mode")

    monkeypatch.setattr(pr, "ProxmoxRead", refuse)
    monkeypatch.setattr(creg, "GitLab", refuse)
    monkeypatch.setattr(creg, "register", refuse)


def register(repo, manifest, fmt="json", env_text=None):
    if env_text is not None:
        (repo / "cluster.dev.env").write_text(env_text, encoding="utf-8")
    out = io.StringIO()
    code = ca.run_register(manifest, "cluster.dev.env", fmt, 0, 2, out=out, state_dir=repo / ".apply-state", repo_root=repo,
                           environ={}, today=TODAY)
    return code, out.getvalue()


# --- local mode -----------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("env_text", [LOCAL_ABSENT_TEXT, LOCAL_EXPLICIT_TEXT], ids=["absent", "local"])
def test_local_register_exits_0_without_contacting_the_platform_or_writing(repo, no_platform, env_text):
    manifest = put_manifest(repo, "database-only")
    slug = manifest.split("/")[2]
    before = snapshot(repo)
    code, text = register(repo, manifest, env_text=env_text)
    doc = result_of(text)
    assert code == 0 and doc["exit_code"] == 0 and doc["action"] == "register" and doc["registration_mode"] == "local"
    reg = doc["registration"]
    assert reg["registered_locally"] is False and reg["slug"] == slug and doc["mutated"] is False
    assert "apply registers the slug" in reg["message"] and "local mode" in reg["message"]
    assert doc["errors"] == [] and "vlan_id" not in reg and "merge_request" not in reg
    assert {k: v for k, v in snapshot(repo).items() if k != "cluster.dev.env"} == {k: v for k, v in before.items() if k != "cluster.dev.env"}
    assert slug not in registry(repo), "no registry row was written"
    assert not (repo / ".apply-state").exists(), "no lock was taken"


def test_local_register_in_text_format_prints_that_apply_registers_the_slug(repo, no_platform):
    manifest = put_manifest(repo, "database-only")
    code, text = register(repo, manifest, fmt="text")
    lines = text.strip().splitlines()
    assert code == 0 and any(line.startswith("REGISTRATION ") and "apply registers the slug" in line for line in lines), text
    assert lines[-1] == "OUTCOME: success (exit 0)" or lines[-1].startswith("OUTCOME: ") and "(exit 0)" in lines[-1]


def test_local_register_still_validates_the_manifest(repo, no_platform):
    manifest = put_manifest(repo, "database-only")
    path = repo / manifest
    path.write_text(path.read_text() + "not_a_block: true\n")
    code, text = register(repo, manifest)
    doc = result_of(text)
    assert code == 1 and doc["registration"] is None and doc["mutated"] is False


def test_the_message_fits_the_schema_and_says_gitlab_mode_only():
    assert len(ca.LOCAL_REGISTER_MESSAGE) <= 300 and "GitLab mode only" in ca.LOCAL_REGISTER_MESSAGE
    result = res.build_result(slug="notes", environment="dev", exit_code=0, validation={"valid": True}, facts=None, handoff_path=None,
                              handoff_written=False, handoff_result=None, errors=[], action="register", registration_mode="local",
                              registration={"slug": "notes", "registered_locally": False, "message": ca.LOCAL_REGISTER_MESSAGE})
    assert res.validate_result(result) == [] and result["mutated"] is False


# --- GitLab mode (unchanged) ----------------------------------------------------------------------------------------------------------------
def test_gitlab_register_still_opens_the_merge_request(repo):
    (repo / "cluster.dev.env").write_text(GITLAB_TEXT, encoding="utf-8")
    manifest = put_manifest(repo, "database-only")
    fake = FakeGitLab()
    out = io.StringIO()
    code = ca.run_register(manifest, "cluster.dev.env", "json", 0, 2, out=out, gitlab=creg.GitLab(ENV, fake), state_dir=repo / ".apply-state",
                           repo_root=repo, environ=ENV, today=TODAY, sleep=lambda _s: None, clock=lambda: 0)
    doc = json.loads(out.getvalue())
    assert res.validate_result(doc) == []
    assert code == 10 and doc["registration_mode"] == "gitlab" and doc["registration"]["merged"] is False
    assert doc["registration"]["merge_request"].startswith("https://") and "registered_locally" not in doc["registration"]
    assert "message" not in doc["registration"]


# --- docs and changelog ---------------------------------------------------------------------------------------------------------------------
def test_the_skill_the_apply_reference_and_the_changelog_say_gitlab_mode_only():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    skill = (root / "skills/thepudding/SKILL.md").read_text(encoding="utf-8")
    row = next(line for line in skill.splitlines() if line.startswith("| 7 |"))
    assert "GitLab mode only" in row and "register" in row
    reference = (root / "docs/CONSUMER-APPLY-REFERENCE.md").read_text(encoding="utf-8")
    new_slug = next(line for line in reference.splitlines() if line.startswith("| A new slug |"))
    local_column = new_slug.split("|")[2]
    assert "`register` is GitLab mode only" in local_column and "exits 0" in local_column
    action = next(line for line in reference.splitlines() if line.startswith("| `register` |"))
    assert "GitLab mode only" in action
    assert "register` in local mode" in (root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [0.24.0]", 1)[0]
