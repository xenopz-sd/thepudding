"""The clean-slate skips `terraform state rm` on a root this clone never initialised (AC-12 run 6).

SVC-06 stopped inside its backing-DB child, so its own Terraform root was never initialised: no ``.terraform/``, no state file.
The platform teardown then ran SVC-06's clean-slate (it is discovered by its start marker), and ``terraform state rm`` failed with
"Backend initialization required", which stopped the teardown. Such a root holds nothing this clone created: the state removal is
skipped with its reason. A root with ``.terraform/`` or a local state file is still cleaned. The role's real tasks run with a stub
``terraform``.
"""
from __future__ import annotations
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_bin  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
RESET = REPO / "ansible" / "roles" / "terraform_clean_slate" / "tasks" / "reset_target.yml"
NAMES = ("Clean-slate | Does this clone hold Terraform state for the root",
         "Clean-slate | INFO — the root was never initialised on this clone",
         "Clean-slate | terraform state rm")


def _tasks():
    tasks = yaml.safe_load(RESET.read_text(encoding="utf-8"))
    out = []
    for prefix in NAMES:
        found = [t for t in tasks if str(t.get("name", "")).startswith(prefix)]
        assert len(found) == 1, prefix
        out.append(found[0])
    return out


def _run(tmp_path, *present):
    root = tmp_path / "root"
    root.mkdir()
    for name in present:
        (root / name).mkdir() if name == ".terraform" else (root / name).write_text("{}")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "terraform.log"
    (bin_ / "terraform").write_text(f"#!/bin/sh\necho \"$@\" >> {log}\necho 'Removed proxmox_virtual_environment_container.x'\n")
    (bin_ / "terraform").chmod(0o755)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": _tasks(), "vars": {
        "clean_slate_tf_root_abs": str(root),
        "clean_slate_target": {"terraform_root": "infra/projects/x", "resource_address": "proxmox_virtual_environment_container.x"}}}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    proc = subprocess.run([str(ansible_bin.path()), "-i", "localhost,", str(tmp_path / "play.yml")], capture_output=True, text=True,
                          timeout=120, env={**os.environ, "ANSIBLE_NOCOLOR": "1", "PATH": f"{bin_}:{os.environ['PATH']}"})
    return proc, (log.read_text() if log.exists() else "")


@ansible_bin.needs_ansible
def test_a_root_this_clone_never_initialised_is_skipped_with_its_reason(tmp_path):
    proc, calls = _run(tmp_path)
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert calls == "" and "never initialised on this clone" in proc.stdout


@ansible_bin.needs_ansible
@pytest.mark.parametrize("present", [(".terraform",), ("terraform.tfstate",), (".terraform", "terraform.tfstate")])
def test_a_root_with_state_on_this_clone_is_still_cleaned(tmp_path, present):
    proc, calls = _run(tmp_path, *present)
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert "state rm proxmox_virtual_environment_container.x" in calls
