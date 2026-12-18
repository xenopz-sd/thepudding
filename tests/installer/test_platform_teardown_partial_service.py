"""The platform teardown removes a half-installed service, and its empty-platform check counts every guest of the platform.

AC-12 run 6: SVC-06 stopped inside its backing-DB child (a start marker, the backing SVC-01 guest 1102, no generated
inventory). The platform clean-slate discovered services by their generated inventory only, so SVC-06's own clean-slate never
ran, 1102 stayed, and the gate (which counted only the discovered services' VMIDs) passed. Now a start marker also discovers a
service, and the gate counts every guest with the platform tag ``thepudding-n<N>`` plus, for guests created before the tag,
every guest with a VMID of one of the platform's catalog services. The real tasks run against a stub host.
"""
from __future__ import annotations
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_bin  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "ansible" / "roles" / "platform_clean_slate"
TASK_NAMES = (
    "Clean-Slate | Stat each catalog service's generated inventory",
    "Clean-Slate | Stat each catalog service's start marker",
    "Clean-Slate | Build the discovered-services set",
    "Clean-Slate | Invoke each discovered service's OWN clean-slate",
    "Clean-Slate | GATE — list every guest on the host with its tags",
    "Clean-Slate | GATE — compute the surviving guests",
    "Clean-Slate | GATE — assert an empty baseline",
)
ADHOC = r'''#!/usr/bin/env python3
import json, sys
args = " ".join(sys.argv[1:])
guests = json.load(open(%(state)r))
if "pvesh get /cluster/resources" in args:
    print("proxmox | CHANGED | rc=0 >>")
    print(json.dumps(guests))
else:
    print("proxmox | CHANGED | rc=0 >>")
'''
CHILD = r'''#!/usr/bin/env python3
import json, sys
state = %(state)r
removes = %(removes)r
open(%(log)r, "a").write(" ".join(sys.argv[1:]) + "\n")
playbook = next(a for a in sys.argv[1:] if a.endswith("-bootstrap.yml"))
guests = [g for g in json.load(open(state)) if g["vmid"] not in removes.get(playbook.rsplit("/", 1)[-1], [])]
json.dump(guests, open(state, "w"))
'''


def _tasks():
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text(encoding="utf-8"))
    out = []
    for prefix in TASK_NAMES:
        found = [t for t in tasks if isinstance(t, dict) and str(t.get("name", "")).startswith(prefix)]
        assert len(found) == 1, prefix
        out.append(found[0])
    return out


def _run(tmp_path, guests, marker=True, inventories=()):
    repo = tmp_path / "repo"
    (repo / "ansible" / "inventory").mkdir(parents=True)
    if marker:
        (repo / "ansible/inventory/svc-06-identity-provider.install-started.json").write_text('{"service": "SVC-06"}\n')
    for inv in inventories:
        (repo / inv).write_text("all: {}\n")
    state = tmp_path / "guests.json"
    state.write_text(json.dumps(guests))
    log = tmp_path / "children.log"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "ansible").write_text(ADHOC % {"state": str(state)})
    (bin_ / "ansible-playbook").write_text(CHILD % {"state": str(state), "log": str(log), "removes": {
        "svc-06-bootstrap.yml": [1103, 1102], "svc-07-bootstrap.yml": [1070, 1071], "svc-09-bootstrap.yml": [1090]}})
    for f in ("ansible", "ansible-playbook"):
        (bin_ / f).chmod(0o755)
    services = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))["platform_clean_slate_services"]
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": _tasks(), "vars": {
        "platform_repo_root": str(repo), "platform_clean_slate_services": services,
        "platform_venv_python": str(bin_ / "python"), "platform_localhost_inventory": "ansible/inventory/localhost.yml",
        "platform_clean_slate_proxmox_inventory": "ansible/inventory/proxmox-hosts.yml",
        "platform_clean_slate_proxmox_host": "192.0.2.10", "cluster_env_file": "cluster.env", "platform_index": 1,
        "platform_cs_surviving_state_addrs": [], "platform_cs_surviving_sdn": [], "platform_cs_surviving_zone": [],
        "platform_cs_unexpected_firewall_rules": []}}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    proc = subprocess.run([str(ansible_bin.path()), "-i", "localhost,", str(tmp_path / "play.yml")], capture_output=True,
                          text=True, timeout=300, env={**os.environ, "ANSIBLE_NOCOLOR": "1"})
    return proc, json.loads(state.read_text()), (log.read_text() if log.exists() else "")


HALF_SVC06 = [{"vmid": 1102, "tags": "proj-shared-zitadel-postgres;thepudding-n1"}]


@ansible_bin.needs_ansible
def test_a_half_installed_svc06_is_torn_down_and_the_platform_is_empty(tmp_path):
    proc, guests, children = _run(tmp_path, HALF_SVC06)
    assert proc.returncode == 0, proc.stdout[-3000:]
    assert "svc-06-bootstrap.yml" in children and "svc06_zitadel_vmid" in children, children
    assert guests == [] and "no guest of this platform left on the host" in proc.stdout


@ansible_bin.needs_ansible
def test_a_guest_with_the_platform_tag_that_remains_fails_the_check(tmp_path):
    left = {"vmid": 4242, "tags": "proj-notes-workload;thepudding-n1"}  # not a known service VMID: found by the tag only
    proc, guests, _ = _run(tmp_path, HALF_SVC06 + [left])
    assert proc.returncode != 0 and guests == [left]
    assert "did NOT reach an empty baseline" in proc.stdout and "4242" in proc.stdout


@ansible_bin.needs_ansible
def test_an_untagged_guest_with_a_known_service_vmid_fails_the_check(tmp_path):  # the transition: guests made before the tag
    proc, _, _ = _run(tmp_path, [{"vmid": 1090}], marker=False)
    assert proc.returncode != 0 and "1090" in proc.stdout


@ansible_bin.needs_ansible
def test_without_the_start_marker_the_guest_is_left_and_the_check_catches_it(tmp_path):  # the run-6 defect, now visible
    proc, guests, children = _run(tmp_path, HALF_SVC06, marker=False)
    assert "svc-06-bootstrap.yml" not in children and guests == HALF_SVC06
    assert proc.returncode != 0 and "1102" in proc.stdout


@ansible_bin.needs_ansible
def test_another_platforms_guests_are_not_counted(tmp_path):
    other = [{"vmid": 7001, "tags": "proj-x-workload;thepudding-n0"}, {"vmid": 7002, "tags": "unrelated"}, {"vmid": 7003}]
    proc, guests, _ = _run(tmp_path, other, marker=False)
    assert proc.returncode == 0, proc.stdout[-3000:]
    assert guests == other


def test_every_guest_the_module_creates_carries_the_platform_tag():
    locals_tf = (REPO / "infra" / "modules" / "proxmox-compute" / "locals.tf").read_text(encoding="utf-8")
    assert 'platform_tag = "thepudding-n${var.platform_index}"' in locals_tf
    assert "tags         = [local.proxmox_tag, local.platform_tag]" in locals_tf
    roots = [p for p in (REPO / "infra" / "projects").rglob("main.tf")
             if "proxmox_virtual_environment_container" in p.read_text(encoding="utf-8")]
    assert roots
    for root in roots:
        text = root.read_text(encoding="utf-8")
        assert text.count("proxmox_virtual_environment_container\"") <= text.count(".tags"), f"{root}: a container without the module tags"


@pytest.mark.parametrize("prefix", TASK_NAMES)
def test_the_tasks_this_test_runs_are_the_roles_own(prefix):
    assert any(str(t.get("name", "")).startswith(prefix) for t in _tasks())


def test_the_python_derivation_names_the_same_platform_tag():
    sys.path.insert(0, str(REPO / "infra" / "platform-foundation" / "scripts"))
    from netfoundation import platform_tag
    assert platform_tag(0) == "thepudding-n0" and platform_tag(1) == "thepudding-n1"
    with pytest.raises(ValueError):
        platform_tag(256)
