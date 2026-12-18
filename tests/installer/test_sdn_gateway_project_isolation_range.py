"""The cross-project DROP covers every project VLAN (platform-address-plan MR 1, security fix).

Before: the rule matched ``10.0.64.0/18`` (VLANs 64 to 127), while project VLANs go up to 254, so a project on VLAN 128 or above was not isolated from the
others. After: the rule's source and destination are the CIDRs that cover exactly VLANs 100 to 254, never VLAN 10 or 20; an existing rule with another
coverage is updated in place; ``plan`` and ``status`` show the change on an existing platform.

The role's real ``isolation.yml`` runs under ``ansible-playbook`` with fake ``sudo``, ``pvesh`` and ``pve-firewall`` on PATH that record every call.
Offline: nothing outside this machine is contacted.
"""
from __future__ import annotations
import importlib.util
import ipaddress
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "ansible" / "roles" / "sdn_gateway"
ANSIBLE = Path(sys.executable).with_name("ansible-playbook")
if not ANSIBLE.exists():
    ANSIBLE = Path.home() / "venv" / "devinfra" / "bin" / "ansible-playbook"
needs_ansible = pytest.mark.skipif(not ANSIBLE.exists(), reason="ansible-playbook is not available")
sys.path.insert(0, str(REPO / "scripts" / "installer"))

import platform_isolation as pi  # noqa: E402

XPROJ = "sdn_gateway: DENY cross-project VLAN -> VLAN (managed)"
MGMT = "sdn_gateway: DENY any -> management VLAN 10 (managed)"
OLD = "10.0.64.0/18"


def _filter_module():
    spec = importlib.util.spec_from_file_location("sdn_cidrs", ROLE / "filter_plugins" / "sdn_cidrs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- the coverage -------------------------------------------------------------------------------------------------------------------------------------


def test_the_desired_coverage_is_exactly_vlans_100_to_254():
    cidrs = [ipaddress.ip_network(c) for c in pi.project_vlan_cidrs(prefix="10.0")]
    covered = {int(a.packed[2]) for n in cidrs for a in (n.network_address, n.broadcast_address)}
    third = set()
    for n in cidrs:
        third.update(range(int(n.network_address.packed[2]), int(n.broadcast_address.packed[2]) + 1))
    assert third == set(range(100, 255)), sorted(third ^ set(range(100, 255)))
    assert all(str(n).startswith("10.0.") for n in cidrs) and covered


def test_vlan_10_and_20_are_never_covered():
    for vlan in (10, 20):
        address = ipaddress.ip_address(f"10.0.{vlan}.5")
        assert not any(address in ipaddress.ip_network(c) for c in pi.project_vlan_cidrs(prefix="10.0"))


def test_the_old_rule_left_vlans_128_to_254_open():  # the gap this change closes, pinned so it cannot come back
    old = ipaddress.ip_network(OLD)
    assert not any(ipaddress.ip_address(f"10.0.{v}.10") in old for v in range(128, 255))


def test_the_role_filter_and_the_python_module_agree():
    f = _filter_module().FilterModule().filters()["sdn_project_vlan_cidrs"]
    assert f("10.0", 100, 254) == pi.project_vlan_cidrs(prefix="10.0")
    assert f("10.1", 100, 254) == pi.project_vlan_cidrs(prefix="10.1")


@pytest.mark.parametrize("first,last", [(5, 254), (15, 30), (100, 255), (200, 100), ("x", 254)])
def test_the_filter_refuses_a_range_that_could_cover_vlan_10_or_20_or_is_not_a_range(first, last):
    f = _filter_module().FilterModule().filters()["sdn_project_vlan_cidrs"]
    with pytest.raises(Exception):
        f("10.0", first, last)


@pytest.mark.parametrize("current,state", [
    ({"source": OLD, "dest": OLD}, "update"),
    ({"source": ",".join(pi.project_vlan_cidrs(prefix="10.0")), "dest": ",".join(pi.project_vlan_cidrs(prefix="10.0"))}, "none"),
    ({"source": ",".join(reversed(pi.project_vlan_cidrs(prefix="10.0"))), "dest": ",".join(pi.project_vlan_cidrs(prefix="10.0"))}, "none"),  # order is not drift
    (None, "absent"),
])
def test_the_comparison_of_a_live_rule_set(current, state):
    rules = [{"pos": 0, "comment": MGMT, "type": "in", "action": "DROP", "dest": "10.0.10.0/24"}]
    if current is not None:
        rules.append({"pos": 1, "comment": XPROJ, "type": "forward", "action": "DROP", "enable": 1, **current})
    got = pi.isolation_state(rules, prefix="10.0")
    assert got["state"] == state
    if state == "update":
        assert got["current"] == [OLD] and got["desired"] == pi.project_vlan_cidrs(prefix="10.0")


def test_an_unreadable_rule_set_is_unknown():
    assert pi.isolation_state(None, prefix="10.0")["state"] == "unknown"


# --- the role, run for real against fakes --------------------------------------------------------------------------------------------------------


def _fakes(tmp: Path, rules: list[dict]) -> tuple[dict, Path]:
    bin_dir, log = tmp / "bin", tmp / "calls.log"
    bin_dir.mkdir()
    (tmp / "rules.json").write_text(json.dumps(rules), encoding="utf-8")
    (bin_dir / "sudo").write_text('#!/bin/sh\nexec "$@"\n', encoding="utf-8")
    (bin_dir / "pvesh").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "pvesh $*" >> "{log}"\n'
        f'if [ "$1" = "get" ]; then cat "{tmp / "rules.json"}"; fi\n', encoding="utf-8")
    (bin_dir / "pve-firewall").write_text(f'#!/bin/sh\nprintf "%s\\n" "pve-firewall $*" >> "{log}"\n', encoding="utf-8")
    for name in ("sudo", "pvesh", "pve-firewall"):
        (bin_dir / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "ANSIBLE_NOCOLOR": "1", "ANSIBLE_ROLES_PATH": str(REPO / "ansible" / "roles"),
           "ANSIBLE_CONFIG": str(tmp / "ansible.cfg")}
    (tmp / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    return env, log


def _run_isolation(tmp: Path, rules: list[dict]) -> tuple[subprocess.CompletedProcess, list[str]]:
    env, log = _fakes(tmp, rules)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "tasks": [{"ansible.builtin.import_role": {"name": "platform_address"}},  # the platform index first, as sdn-gateway.yml
                       {"ansible.builtin.include_role": {"name": "sdn_gateway", "tasks_from": "isolation"}}]}]
    (tmp / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    proc = subprocess.run([str(ANSIBLE), "-i", "localhost,", str(tmp / "play.yml")], capture_output=True, text=True, env=env, cwd=tmp, check=False)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return proc, calls


def _xproj(source: str, dest: str, pos: int = 1) -> dict:
    return {"pos": pos, "comment": XPROJ, "type": "forward", "action": "DROP", "enable": 1, "source": source, "dest": dest}


MGMT_RULE = {"pos": 0, "comment": MGMT, "type": "in", "action": "DROP", "enable": 1, "dest": "10.0.10.0/24"}


@needs_ansible
def test_an_existing_platform_s_rule_is_updated_in_place(tmp_path):
    proc, calls = _run_isolation(tmp_path, [MGMT_RULE, _xproj(OLD, OLD)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    desired = ",".join(pi.project_vlan_cidrs(prefix="10.0"))
    sets = [c for c in calls if c.startswith("pvesh set /cluster/firewall/rules/1 ")]
    assert len(sets) == 1, calls
    assert f"--source={desired}" in sets[0] and f"--dest={desired}" in sets[0]
    assert not [c for c in calls if c.startswith("pvesh create")], "no second rule is created"
    assert "pve-firewall restart" in calls


@needs_ansible
def test_a_converged_rule_is_left_alone(tmp_path):
    desired = ",".join(pi.project_vlan_cidrs(prefix="10.0"))
    proc, calls = _run_isolation(tmp_path, [MGMT_RULE, _xproj(desired, desired)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert [c for c in calls if not c.startswith("pvesh get")] == [], calls


@needs_ansible
def test_a_fresh_host_gets_the_full_range(tmp_path):
    proc, calls = _run_isolation(tmp_path, [])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    desired = ",".join(pi.project_vlan_cidrs(prefix="10.0"))
    creates = [c for c in calls if c.startswith("pvesh create /cluster/firewall/rules")]
    xproj = [c for c in creates if "--type=forward" in c]
    assert len(xproj) == 1 and f"--source={desired}" in xproj[0] and f"--dest={desired}" in xproj[0]
    assert any("--dest=10.0.10.0/24" in c for c in creates), "the management DROP is unchanged"


def test_the_isolation_task_no_longer_uses_a_fixed_supernet():
    def code(path):  # comments may tell the history; the code may not use it
        return "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#"))
    text = code(ROLE / "tasks" / "isolation.yml") + code(ROLE / "defaults" / "main.yml")
    assert "sdn_gateway_project_vlan_supernet" not in text
    assert OLD not in text
