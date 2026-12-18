"""Opt-in revocation of the installer's host access at teardown (fix MR !264: after the AC-11 teardown the API token in the cluster env
file still worked on the host). The real tasks of ``platform_clean_slate`` run on localhost with a fake ``ansible`` that records the host
command; the token secret never reaches an argv or the output. Offline.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
SECRET = "SENTINEL-0000-1111"


def _run(tmp: Path, revoke: bool) -> tuple[subprocess.CompletedProcess, Path, Path]:
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    log = tmp / "host.log"
    (bin_dir / "ansible").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n', encoding="utf-8")
    (bin_dir / "ansible").chmod(0o755)
    (bin_dir / "python").symlink_to(sys.executable)
    env_file = tmp / "cluster.env"
    from test_consumer_apply_launcher import ENV_TEXT  # a valid cluster env file
    env_file.write_text(ENV_TEXT.replace("PROXMOX_API_TOKEN=SENTINEL-token-ABC123", f'PROXMOX_API_TOKEN="terraform@pve!installer={SECRET}"'),
                        encoding="utf-8")
    tasks = [t for t in yaml.safe_load((ROLES / "platform_clean_slate/tasks/main.yml").read_text(encoding="utf-8"))
             if str(t.get("name", "")).startswith("Clean-Slate | Revoke host access")]
    assert len(tasks) == 6
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": {
        "platform_venv_python": str(bin_dir / "python"), "platform_repo_root": str(REPO), "cluster_env_file": str(env_file),
        "platform_clean_slate_cluster_env_helper": "scripts/installer/cluster_env.py", "platform_clean_slate_proxmox_inventory": "x",
        "platform_clean_slate_proxmox_host": "192.0.2.69", "platform_clean_slate_revoke_host_access": revoke}, "tasks": tasks}]
    (tmp / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False"}
    proc = subprocess.run([str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(tmp / "play.yml")],
                          capture_output=True, text=True, env=env, cwd=tmp, check=False)
    return proc, log, env_file


def test_revocation_removes_the_token_on_the_host_and_in_the_env_file(tmp_path):
    proc, log, env_file = _run(tmp_path, revoke=True)
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert "pveum user token remove terraform@pve installer" in log.read_text(encoding="utf-8")
    assert "PROXMOX_API_TOKEN" not in env_file.read_text(encoding="utf-8")
    assert SECRET not in proc.stdout + proc.stderr + log.read_text(encoding="utf-8")


def test_without_the_opt_in_nothing_is_revoked_and_the_report_says_the_token_still_works(tmp_path):
    proc, log, env_file = _run(tmp_path, revoke=False)
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert not log.exists() and SECRET in env_file.read_text(encoding="utf-8")
    assert "still works on the host" in proc.stdout and "platform_clean_slate_revoke_host_access=true" in proc.stdout


def test_the_default_is_off():
    defaults = yaml.safe_load((ROLES / "platform_clean_slate/defaults/main.yml").read_text(encoding="utf-8"))
    assert defaults["platform_clean_slate_revoke_host_access"] is False
