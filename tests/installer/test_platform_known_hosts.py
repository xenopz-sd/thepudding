"""A platform's guest host keys live in its own known_hosts file, and its teardown removes them (fix MR !264: after the AC-11 teardown
the keys of ten guests stayed in ~/.ssh/known_hosts, and a reinstall at the same addresses brings new host keys).

The real ``known_hosts_refresh`` role and the real teardown tasks of ``platform_clean_slate`` run on localhost with ``HOME`` in a scratch
directory and a fake ``ssh-keyscan``: install (key A), teardown, reinstall (key B). Offline.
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
sys.path.insert(0, str(REPO / "scripts" / "installer"))
import platform_ssh  # noqa: E402

KEY_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
KEY_B = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
GUEST = "10.1.20.10"
TEARDOWN = ("Clean-Slate | Remove this platform's known_hosts file on the control node",
            "Clean-Slate | Remove the legacy host keys of this platform's range from ~/.ssh/known_hosts")


def _play(tmp: Path, tasks: list[dict], key: str = "") -> subprocess.CompletedProcess:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "ssh-keyscan").write_text(f'#!/bin/sh\nfor a in "$@"; do h="$a"; done\necho "$h {key}"\n', encoding="utf-8")
    (bin_dir / "ssh-keyscan").chmod(0o755)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": True, "vars": {"platform_index": 1},
             "tasks": [{"ansible.builtin.import_role": {"name": "platform_address"}}, *tasks]}]
    (tmp / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp / "home"), "PATH": f"{bin_dir}:{os.environ['PATH']}", "ANSIBLE_ROLES_PATH": str(ROLES),
           "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_LOCAL_TEMP": str(tmp / "atmp")}
    return subprocess.run([str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(tmp / "play.yml")],
                          capture_output=True, text=True, env=env, cwd=tmp, check=False)


def _refresh(tmp: Path, key: str) -> subprocess.CompletedProcess:
    return _play(tmp, [{"ansible.builtin.include_role": {"name": "known_hosts_refresh"},
                        "vars": {"khr_ips": [GUEST], "khr_marker_prefix": "# {mark} test key for "}}], key)


def _teardown(tmp: Path) -> subprocess.CompletedProcess:
    tasks = [t for t in yaml.safe_load((ROLES / "platform_clean_slate/tasks/main.yml").read_text(encoding="utf-8"))
             if t.get("name") in TEARDOWN]
    assert [t["name"] for t in tasks] == list(TEARDOWN)
    return _play(tmp, tasks)


def test_install_teardown_reinstall_with_new_host_keys(tmp_path):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    legacy = home / ".ssh" / "known_hosts"  # what an earlier release wrote: this platform's guest and the other platform's
    legacy.write_text(f"{GUEST} {KEY_A}\n10.1.20.25 {KEY_A}\n10.0.20.10 {KEY_A}\n192.168.0.69 {KEY_A}\n", encoding="utf-8")
    own = home / ".ssh" / "known_hosts.d" / "thepudding-1"

    proc = _refresh(tmp_path, KEY_A)  # install
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert KEY_A in own.read_text(encoding="utf-8")

    proc = _teardown(tmp_path)
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert not own.exists(), "the platform's known_hosts file is removed"
    assert legacy.read_text(encoding="utf-8") == f"10.0.20.10 {KEY_A}\n192.168.0.69 {KEY_A}\n", "only this platform's range is purged"

    proc = _refresh(tmp_path, KEY_B)  # reinstall: new host keys at the same address
    assert proc.returncode == 0, proc.stdout[-2000:]
    found = subprocess.run(["ssh-keygen", "-F", GUEST, "-f", str(own)], capture_output=True, text=True, check=False).stdout
    assert KEY_B in found and KEY_A not in found, "ssh finds only the new key: no 'REMOTE HOST IDENTIFICATION HAS CHANGED'"


def test_every_ssh_route_to_a_guest_names_the_platform_file():
    block = yaml.safe_load((ROLES / "platform_devmachine/tasks/main.yml").read_text(encoding="utf-8"))
    pin = next(t for t in block if t.get("name") == "DevMachine | Compose the ~/.ssh/config identity-pin block")
    assert "UserKnownHostsFile ~/.ssh/known_hosts.d/thepudding-{{ platform_index }}" in pin["ansible.builtin.set_fact"]["platform_devmachine_ssh_block"]
    gv = yaml.safe_load((REPO / "ansible/inventory/group_vars/all.yml").read_text(encoding="utf-8"))
    assert "UserKnownHostsFile=~/.ssh/known_hosts.d/thepudding-" in gv["ansible_ssh_common_args"]
    assert platform_ssh.known_hosts_options("root@10.1.20.10") == ["-o", "UserKnownHostsFile=~/.ssh/known_hosts.d/thepudding-1"]
    assert platform_ssh.known_hosts_options("192.168.0.69") == []


@pytest.mark.parametrize("host, expected", [("10.1.20.10", "-o UserKnownHostsFile=~/.ssh/known_hosts.d/thepudding-1"),
                                            ("10.0.100.11", "-o UserKnownHostsFile=~/.ssh/known_hosts.d/thepudding-0"),
                                            ("192.168.0.69", ""), ("localhost", "")])
def test_the_inventory_ssh_args_follow_the_address(tmp_path, host, expected):
    inv = tmp_path / "inventory"
    (inv / "group_vars").mkdir(parents=True)
    (inv / "group_vars" / "all.yml").write_text((REPO / "ansible/inventory/group_vars/all.yml").read_text(encoding="utf-8"))
    (inv / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": {"g": {"ansible_host": host}}}}), encoding="utf-8")
    out = subprocess.run([str(Path(sys.executable).with_name("ansible")), "-i", str(inv / "hosts.yml"), "g", "-m", "debug",
                          "-a", "msg={{ ansible_ssh_common_args }}", "-c", "local"],
                         capture_output=True, text=True, check=False, env={**os.environ, "ANSIBLE_NOCOLOR": "1"}).stdout
    assert f'"msg": "{expected}"' in out, out
def test_the_teardown_also_removes_the_backup_ssh_keygen_left_beside_the_platform_file(tmp_path):
    """`ssh-keygen -R` keeps the previous file as `<file>.old` (AC-12, 2026-12-16: `thepudding-1.old` with the old guest keys stayed after
    the platform teardown). The teardown removes it with the platform's file; another platform's files stay."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    own = home / ".ssh" / "known_hosts.d" / "thepudding-1"
    assert _refresh(tmp_path, KEY_A).returncode == 0
    assert _refresh(tmp_path, KEY_B).returncode == 0  # a changed host key: the role runs ssh-keygen -R, which writes the backup
    backup = own.with_name("thepudding-1.old")
    assert backup.exists() and KEY_A in backup.read_text(encoding="utf-8"), "the real role leaves the old key in the backup"
    other = own.with_name("thepudding-0")
    other.write_text(f"10.0.20.10 {KEY_A}\n", encoding="utf-8")
    other.with_name("thepudding-0.old").write_text(f"10.0.20.10 {KEY_A}\n", encoding="utf-8")
    proc = _teardown(tmp_path)
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert not own.exists() and not backup.exists()
    assert other.exists() and other.with_name("thepudding-0.old").exists(), "another platform's files stay"
