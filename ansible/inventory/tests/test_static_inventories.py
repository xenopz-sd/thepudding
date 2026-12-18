"""The two hand-maintained inventories (spec: fix-inventory-defaults, F-TP-22, F-TP-23; AC-1 to AC-3).

* F-TP-22: the Proxmox host is a neutral label, ``pve-host``, not the maintainer's node; the group stays ``proxmox``.
* F-TP-23: ``localhost`` runs under the interpreter that runs ``ansible-playbook`` (``ansible_playbook_python``), not the first
  ``python3`` on ``PATH`` (a project's virtualenv, in the CITADEL run).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

INVENTORY = Path(__file__).resolve().parents[1]
REPO = INVENTORY.parents[1]


def _load(name: str) -> dict:
    return yaml.safe_load((INVENTORY / name).read_text(encoding="utf-8"))


def test_the_proxmox_host_is_a_neutral_label():  # AC-1
    hosts = _load("proxmox-hosts.yml")["proxmox"]["hosts"]
    assert list(hosts) == ["pve-host"]
    assert hosts["pve-host"]["ansible_user"] == "root" and hosts["pve-host"]["ansible_host"] == "<proxmox-lan-ip>"


def _private_names() -> list[str]:
    """The release export's private names (a private file: absent in the public release, where there is nothing to check)."""
    path = REPO / "scripts" / "release" / "private-names.txt"
    if not path.is_file():
        return []
    return [n.strip().lower() for n in path.read_text(encoding="utf-8").splitlines() if n.strip() and not n.startswith("#")]


def test_no_inventory_names_a_private_machine():  # AC-1
    for path in INVENTORY.glob("*.yml"):
        text = path.read_text(encoding="utf-8").lower()
        for name in _private_names():
            assert name not in text, path.name


def test_localhost_runs_under_the_controller_s_interpreter():  # AC-2
    local = _load("localhost.yml")["all"]["hosts"]["localhost"]
    assert local["ansible_connection"] == "local"
    assert local["ansible_python_interpreter"] == "{{ ansible_playbook_python }}"


def _ansible() -> str | None:
    candidate = Path(sys.executable).parent / "ansible"
    return str(candidate) if candidate.is_file() else shutil.which("ansible")


@pytest.mark.skipif(_ansible() is None, reason="Ansible is not installed next to this interpreter")
def test_a_decoy_python3_first_on_path_is_not_used(tmp_path):  # AC-3
    decoy = tmp_path / "bin"
    decoy.mkdir()
    (decoy / "python3").write_text("#!/bin/sh\necho DECOY-PYTHON-RAN >&2\nexit 3\n", encoding="utf-8")
    (decoy / "python3").chmod(0o755)
    # The default ad-hoc output (`localhost | SUCCESS => {...}`): no callback plugin from a collection is needed.
    env = {**os.environ, "PATH": f"{decoy}{os.pathsep}{os.environ.get('PATH', '')}", "ANSIBLE_NOCOLOR": "1",
           "ANSIBLE_LOCAL_TEMP": str(tmp_path / "tmp")}
    for key in ("ANSIBLE_STDOUT_CALLBACK", "ANSIBLE_LOAD_CALLBACK_PLUGINS"):
        env.pop(key, None)
    proc = subprocess.run([_ansible(), "localhost", "-i", str(INVENTORY / "localhost.yml"), "-m", "ansible.builtin.setup",
                           "-a", "filter=ansible_python"], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120)
    text = proc.stdout + proc.stderr
    assert proc.returncode == 0, text[-2000:]
    assert "DECOY-PYTHON-RAN" not in text and "discovered Python interpreter" not in text
    body = proc.stdout[proc.stdout.index("=>") + 2:]
    facts = json.loads(body[body.index("{"):body.rindex("}") + 1])
    executable = facts["ansible_facts"]["ansible_python"]["executable"]
    assert Path(executable).resolve() == Path(sys.executable).resolve()
