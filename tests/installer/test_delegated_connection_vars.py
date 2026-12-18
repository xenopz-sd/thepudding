"""A delegated task's connection vars are templated in the DELEGATED host's context (AC-12 run 1, 2026-12-15).
Ansible templates ``ansible_connection``, ``ansible_user``, ``ansible_python_interpreter`` (and the other connection
vars) of a ``delegate_to`` task with the delegated host's variables, where the inventory host's facts do not exist. The
module arguments and ``delegate_to`` itself are templated in the inventory host's context. So a connection var that
reaches a fact of ``localhost`` (here ``platform_net_prefix``, set by ``platform_address``) is undefined there. Before
``a1b9f32`` the fallback ``default('10.0')`` hid it; at N = 1 consumer STEP 2 then failed with
``'openbao_onboard_self_connection' is undefined``.

These tests run ansible-core for real (no golden): the real STEP 2 and STEP 3 tasks of ``consumer_bootstrap``, taken
verbatim from its task file, with the role defaults, at N = 1 read from a cluster env file (a fact, never ``-e
platform_index``, which would hide the defect). A stand-in ``ssh`` connection plugin refuses every connection and names
the host, so nothing leaves the machine. The run must reach that plugin for ``10.1.20.10``; an undefined variable in the
connection vars fails before it. A static check over every ``delegate_to`` task in the roles keeps any connection var
from reaching a fact.
"""
from __future__ import annotations
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
import pytest
import yaml
REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
# Skipped without ansible-playbook on a developer machine. The CI jobs that run the release gate set THEPUDDING_REQUIRE_ANSIBLE=1: there a
# missing ansible-playbook is a failure, never a silent skip (the gate must run the consumer path for real; test_release_export.py checks it).
needs_ansible = pytest.mark.skipif(
    os.environ.get("THEPUDDING_REQUIRE_ANSIBLE") != "1"
    and shutil.which("ansible-playbook") is None and not (Path(sys.executable).parent / "ansible-playbook").is_file(),
    reason="requires ansible-playbook")
STANDIN = '''
from ansible.errors import AnsibleConnectionFailure
from ansible.plugins.connection import ConnectionBase
DOCUMENTATION = """
name: ssh
short_description: offline stand-in for the ssh connection (tests only)
description: Refuses every connection and names the host it was asked for.
options: {}
"""
class Connection(ConnectionBase):
    transport = "ssh"
    def _connect(self):
        raise AnsibleConnectionFailure("DELEGATION-STANDIN host=%s" % self._play_context.remote_addr)
    def exec_command(self, *args, **kwargs):
        self._connect()
    def put_file(self, *args, **kwargs):
        self._connect()
    def fetch_file(self, *args, **kwargs):
        self._connect()
    def close(self):
        pass
'''
def _ansible_playbook() -> str:
    local = Path(sys.executable).parent / "ansible-playbook"
    return str(local) if local.is_file() else shutil.which("ansible-playbook")
def _bootstrap_task(name_prefix: str) -> dict:
    tasks = yaml.safe_load((ROLES / "consumer_bootstrap/tasks/main.yml").read_text(encoding="utf-8"))
    found = [t for t in tasks if isinstance(t, dict) and str(t.get("name", "")).startswith(name_prefix)]
    assert len(found) == 1, name_prefix
    task = dict(found[0])
    task.pop("when", None)  # the manifest gates; the test declares the block
    return task
def _run(tmp_path: Path, task: dict, index: int = 1):
    defaults = yaml.safe_load((ROLES / "consumer_bootstrap/defaults/main.yml").read_text(encoding="utf-8"))
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins/ssh.py").write_text(STANDIN, encoding="utf-8")
    (tmp_path / "projects.yaml").write_text("projects:\n  - slug: notes\n    vlan_id: 100\n    status: active\n", encoding="utf-8")
    env_file = tmp_path / "cluster.env"
    env_file.write_text(f'PLATFORM_INDEX="{index}"\n', encoding="utf-8")
    play = [{
        "hosts": "localhost", "connection": "local", "gather_facts": False,
        "vars": {**defaults,
                 "project_slug": "notes", "openbao_addr": "x", "consumer_openbao_admin_token": "sentinel-not-a-token",
                 "consumer_openbao_tls_self_signed": False, "consumer_workload_handoff": "file",
                 "consumer_workload_creds_dir": str(tmp_path / "creds"),
                 "consumer_manifest": {"slug": "notes", "secrets": {"workload_token_ttl": 3600, "workload_token_max_ttl": 86400,
                                                                     "secret_id_ttl": 86400, "secret_id_num_uses": 0}},
                 "openbao_projects_yaml_path": str(tmp_path / "projects.yaml")},
        "tasks": [{"name": "Resolve the platform index (a fact, as in the consumer run)",
                   "ansible.builtin.import_role": {"name": "platform_address"}}, task],
    }]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False), encoding="utf-8")
    argv = [_ansible_playbook(), "-i", "localhost,", str(tmp_path / "play.yml"),
            "-e", f"cluster_env_file={env_file}",
            "-e", f"platform_address_python={sys.executable}", "-e", f"platform_address_repo_root={REPO}"]
    env = {"ANSIBLE_ROLES_PATH": str(ROLES), "ANSIBLE_NOCOLOR": "1", "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
           "HOME": str(tmp_path), "ANSIBLE_LOCAL_TEMP": str(tmp_path / "tmp"), "ANSIBLE_REMOTE_TEMP": str(tmp_path / "rtmp"),
           "ANSIBLE_CONNECTION_PLUGINS": str(tmp_path / "plugins"), "ANSIBLE_HOST_KEY_CHECKING": "False",
           "ANSIBLE_RETRY_FILES_ENABLED": "False"}
    return subprocess.run(argv, capture_output=True, text=True, env=env, cwd=tmp_path, timeout=300)
@needs_ansible
@pytest.mark.parametrize("step", ["Bootstrap | STEP 2 — Compose openbao_project_onboard",
                                  "Bootstrap | STEP 3 — Compose openbao_workload_approle"], ids=["step2", "step3"])
def test_the_composed_onboarders_delegate_to_the_n1_primary_without_an_undefined_fact(tmp_path, step):
    proc = _run(tmp_path, _bootstrap_task(step))
    out = proc.stdout + proc.stderr
    assert "is undefined" not in out, out[-3000:]
    assert "localhost -> 10.1.20.10" in out and "DELEGATION-STANDIN host=10.1.20.10" in out, out[-3000:]
    assert "sentinel-not-a-token" not in out, "the token stays no_log"
@needs_ansible
def test_the_stand_in_only_answers_for_the_delegated_primary_at_n0_too(tmp_path):
    proc = _run(tmp_path, _bootstrap_task("Bootstrap | STEP 2 — Compose openbao_project_onboard"), index=0)
    out = proc.stdout + proc.stderr
    assert "is undefined" not in out and "DELEGATION-STANDIN host=10.0.20.10" in out, out[-3000:]
# --- static: no connection var of a delegated task reaches a fact -----------------------------------------------------------------------
_CONN = re.compile(r"^ansible_(connection|user|host|port|python_interpreter|ssh_\w+|become\w*|private_key_file|password|shell_\w+)$")
_JINJA = re.compile(r"{{(.*?)}}|{%(.*?)%}", re.S)
_NAME = re.compile(r"(?<![\w.'\"\]])([a-z_][a-z0-9_]*)\b")
_SELF = re.compile(r"^openbao_(onboard|workload)_self_(connection|user|python)$")  # read only when delegate_to is the host itself
def _names(value) -> set[str]:
    out = set()
    for a, b in _JINJA.findall(str(value)):
        expr = re.sub(r"'[^']*'|\"[^\"]*\"", "", a or b)
        expr = re.sub(r"hostvars\[[^\]]*\](\.\w+|\[[^\]]*\])*", "", expr)  # an explicit hostvars[...] read is visible everywhere
        out.update(_NAME.findall(expr))
    return out
def _walk(node, inherited, out):
    if isinstance(node, list):
        for item in node:
            _walk(item, inherited, out)
    elif isinstance(node, dict):
        merged = {**inherited, **{k: node[k] for k in ("delegate_to",) if k in node}}
        merged["vars"] = {**inherited.get("vars", {}), **(node.get("vars") if isinstance(node.get("vars"), dict) else {})}
        out.append({**node, **merged})
        for key in ("block", "rescue", "always"):
            if key in node:
                _walk(node[key], merged, out)
def _inventory():
    defs, facts, tasks = {}, set(), []
    for path in sorted((REPO / "ansible").rglob("*.yml")):
        if "tests" in path.parts:
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if path.parent.name in ("defaults", "vars") or "group_vars" in path.parts:
            for k, v in (data or {}).items() if isinstance(data, dict) else []:
                defs.setdefault(k, []).append(v)
            continue
        found: list[dict] = []
        for play in data if isinstance(data, list) else []:
            if isinstance(play, dict) and "hosts" in play:
                for k, v in (play.get("vars") or {}).items():
                    defs.setdefault(k, []).append(v)
                for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                    _walk(play.get(key) or [], {}, found)
            else:
                _walk(play, {}, found)
        for t in found:
            tasks.append((path, t))
            for mod in ("set_fact", "ansible.builtin.set_fact"):
                if isinstance(t.get(mod), dict):
                    facts.update(t[mod])
            if isinstance(t.get("register"), str):
                facts.add(t["register"])
            if any(m in t for m in ("include_role", "import_role", "ansible.builtin.include_role", "ansible.builtin.import_role")):
                for k, v in (t.get("vars") or {}).items():
                    defs.setdefault(k, []).append(v)
    return defs, facts, tasks
def _chain_to_fact(name, defs, facts, seen=()):
    if name in seen:
        return None
    if name in facts:
        return [name]
    for value in defs.get(name, []):
        for n in _names(value):
            chain = _chain_to_fact(n, defs, facts, seen + (name,))
            if chain:
                return [name] + chain
    return None
def test_no_connection_var_of_a_delegated_task_reaches_a_fact():
    defs, facts, tasks = _inventory()
    assert len([t for _p, t in tasks if "delegate_to" in t]) > 200, "the scan sees the roles"
    bad = []
    for path, t in tasks:
        if "delegate_to" not in t:
            continue
        for key, value in (t.get("vars") or {}).items():
            if not _CONN.match(key):
                continue
            for n in _names(value):
                if _SELF.match(n):
                    continue
                chain = _chain_to_fact(n, defs, facts)
                if chain:
                    bad.append(f"{path.relative_to(REPO)}: {t.get('name')}: {key} -> {' -> '.join(chain)}")
    assert bad == [], "\n".join(sorted(set(bad)))
def test_the_self_connection_facts_are_read_only_on_the_run_in_place_branch():
    """``openbao_*_self_*`` are facts of the inventory host. They are visible only when ``delegate_to`` is that host itself,
    so they may appear only as the else branch of the same condition that picks the delegate host."""
    for role, var in (("openbao_project_onboard", "openbao_onboard_delegate_host"), ("openbao_workload_approle", "openbao_workload_delegate_host")):
        text = (ROLES / role / "tasks/main.yml").read_text(encoding="utf-8")
        for use in re.finditer(r"else (openbao_\w+_self_\w+)", text):
            head = text[max(0, use.start() - 200):use.start()]
            assert f"if ({var} | default('') | trim | length > 0)" in head, (role, use.group(1))
@needs_ansible
@pytest.mark.parametrize("role, prefix", [("consumer_bootstrap", "Bootstrap | The OpenBao primary resolves"),
                                          ("consumer_clean_slate", "Clean-Slate | The OpenBao primary resolves")])
def test_without_the_controller_s_index_the_roles_stop_before_any_delegation(tmp_path, role, prefix):
    tasks = yaml.safe_load((ROLES / role / "tasks/main.yml").read_text(encoding="utf-8"))
    guard = [t for t in tasks if isinstance(t, dict) and str(t.get("name", "")).startswith(prefix)]
    assert len(guard) == 1 and tasks.index(guard[0]) <= 1, "the guard is the first task (after at most one other)"
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [guard[0]]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False), encoding="utf-8")
    env = {"ANSIBLE_NOCOLOR": "1", "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(tmp_path),
           "ANSIBLE_LOCAL_TEMP": str(tmp_path / "tmp")}
    proc = subprocess.run([_ansible_playbook(), "-i", "localhost,", str(tmp_path / "play.yml")], capture_output=True, text=True,
                          env=env, cwd=tmp_path, timeout=120)
    assert proc.returncode != 0 and "platform_index_unresolved" in proc.stdout, proc.stdout[-2000:]
