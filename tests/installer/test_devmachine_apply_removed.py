"""`-e devmachine_apply` was removed in v0.22.0: the platform playbook now refuses it and names the replacement.

The devmachine bucket only prints the route and the SSH pin since v0.22.0; `workstation_network.py` (run by `apply
--install-missing`) writes them. A script that still passed `-e devmachine_apply=true` changed nothing, in silence. The play no
longer defines the variable, and its first task stops a run that passes it, with `devmachine_removed` and the
`workstation_network.py` command, before any other task (the real playbook, under ansible-core).
"""
from __future__ import annotations
import subprocess
import sys
from pathlib import Path
import pytest
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_bin  # noqa: E402
REPO = Path(__file__).resolve().parents[2]
PLAYBOOK = REPO / "ansible" / "playbooks" / "platform-bootstrap.yml"


def _play():
    (play,) = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
    return play


def test_the_play_no_longer_defines_devmachine_apply():
    assert "devmachine_apply" not in (_play().get("vars") or {}), "a default would hide a passed value from the refusal"


def test_the_refusal_is_the_first_task_and_names_the_replacement():
    first = _play()["tasks"][0]
    assert first["when"] == "devmachine_apply is defined"
    msg = " ".join(first["ansible.builtin.fail"]["msg"].split())
    assert msg.startswith("devmachine_removed:") and "workstation_network.py" in msg and "nothing was changed" in msg


@ansible_bin.needs_ansible
@pytest.mark.parametrize("value", ["true", "false"])
def test_passing_it_stops_the_run_before_any_other_task(tmp_path, value):
    proc = subprocess.run([ansible_bin.path(), "-i", "localhost,", "-c", "local", str(PLAYBOOK), "-e", f"devmachine_apply={value}",
                           "-e", f"cluster_env_file={tmp_path / 'absent.env'}"],
                          cwd=REPO, capture_output=True, text=True, timeout=300)
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0 and "devmachine_removed" in out and "workstation_network.py" in out, out[-2000:]
    assert "Resolve PLATFORM_INDEX" not in out, "no task after the refusal ran"


@ansible_bin.needs_ansible
def test_without_it_the_refusal_is_skipped(tmp_path):
    proc = subprocess.run([ansible_bin.path(), "-i", "localhost,", "-c", "local", str(PLAYBOOK),
                           "-e", f"cluster_env_file={tmp_path / 'absent.env'}"],
                          cwd=REPO, capture_output=True, text=True, timeout=300)
    out = proc.stdout
    task = out.index("TASK [Refuse the removed variable devmachine_apply")
    assert out[task:].split("TASK [", 2)[1].count("skipping: [localhost]") == 1 and "devmachine_removed" not in out, out[-2000:]
    assert "TASK [platform_address" in out or "Resolve PLATFORM_INDEX" in out, "the run went on to the next task"
