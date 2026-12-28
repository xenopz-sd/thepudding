"""The platform index in Ansible: plumbing and the gateway (spec: platform-address-plan, phase 3; R3, R5, R8, R9; AC-1, AC-2, AC-5, AC-7).

* The ``platform_address`` role sets ``platform_index`` and ``platform_net_prefix`` ("10.<N>") from
  ``PLATFORM_INDEX`` in the cluster env file; an explicit ``-e platform_index=`` wins; an invalid value stops the play.
* AC-5: every playbook that runs a role using the index imports ``platform_address`` before that role; every child
  ``ansible-playbook`` started by a role passes ``platform_index=`` when its playbook needs the index.
* ``sdn_gateway`` rendered with N absent or 0 equals the N = 0 golden taken from ``main`` (AC-1); with N = 1 every address
  moves to ``10.1`` and nothing else changes (AC-2); the isolation set covers VLANs 100 to 254 of the platform's block and
  never VLAN 10 or 20 (AC-7); no ``10.0`` literal is left in the role outside comments (R6, gateway part).
"""

from __future__ import annotations

import ipaddress
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_ansible_snapshot as snap  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
PLAYBOOKS = REPO / "ansible" / "playbooks"
sys.path.insert(0, str(REPO / "scripts" / "installer"))
import platform_isolation as pi  # noqa: E402

_TEN_ZERO = re.compile(r"(?<![\d.])10\.0\.(\d{1,3})")
_ADDRESS = re.compile(r"(?<![\d.])10\.0\.(?:\d{1,3}|<|\{|\$|['\"])")
_USES_INDEX = re.compile(r"\bplatform_(?:net_prefix|index)\b")

needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None and not
                                   (Path(sys.executable).parent / "ansible-playbook").is_file(),
                                   reason="requires ansible-playbook")


def _ansible_playbook() -> str:
    local = Path(sys.executable).parent / "ansible-playbook"
    return str(local) if local.is_file() else shutil.which("ansible-playbook")


# --- sdn_gateway: N = 0 golden, N = 1 -----------------------------------------------------------------------------------------------------------------

def _golden_text() -> str:
    return snap.golden_path("sdn_gateway").read_text(encoding="utf-8")


#: Defaults this phase adds (inputs, not outputs): role -> variable -> expected rendered value for prefix P.
NEW_DEFAULTS = {"sdn_gateway": {"sdn_gateway_platform_prefix": "{P}", "sdn_gateway_host_forwarding": "managed"}}


def _snapshot_without_new_defaults(roles: list[str], extra: dict | None, prefix: str) -> str:
    """The snapshot with the defaults added by this phase removed, after checking they are the only new keys and their values."""
    data = snap.snapshot(roles, extra)
    golden = json.loads(_golden_text())
    for role in roles:
        added = set(data[role]["defaults"]) - set(golden[role]["defaults"])
        assert added == set(NEW_DEFAULTS.get(role, {})), (role, sorted(added))
        for key, expected in NEW_DEFAULTS.get(role, {}).items():
            assert data[role]["defaults"].pop(key) == expected.format(P=prefix), (role, key)
    return snap.dumps(data)


def test_sdn_gateway_without_the_index_renders_no_n0_address():  # fail closed (AC-11): the prefix has no default('10.0') any more
    text = snap.dumps(snap.snapshot(["sdn_gateway"], None))
    assert re.search(r"(?<![\d.])10\.0\.(?!0\.0/8)\d", text) is None


def test_sdn_gateway_with_index_0_equals_the_n0_golden():
    got = _snapshot_without_new_defaults(["sdn_gateway"], {"platform_index": 0, "platform_net_prefix": "10.0"}, "10.0")
    assert got == _golden_text()


def test_sdn_gateway_with_index_1_moves_only_the_second_octet():
    got = _snapshot_without_new_defaults(["sdn_gateway"], {"platform_index": 1, "platform_net_prefix": "10.1"}, "10.1")
    assert got == _TEN_ZERO.sub(lambda m: f"10.1.{m.group(1)}", _golden_text())
    assert not _ADDRESS.search(got)


def test_the_gateway_isolation_set_covers_the_platform_s_project_vlans_only():
    for n in (0, 1, 255):
        prefix = f"10.{n}"
        cidrs = snap.render_role("sdn_gateway", {"platform_index": n, "platform_net_prefix": prefix})["defaults"][
            "sdn_gateway_project_vlan_cidrs"]
        assert cidrs == pi.project_vlan_cidrs(prefix)
        nets = [ipaddress.ip_network(c) for c in cidrs]
        covered = {int(str(a).split(".")[2]) for net in nets for a in (net.network_address, net.broadcast_address)}
        assert min(covered) == 100 and max(covered) == 254
        for vlan in (10, 20):
            assert not any(ipaddress.ip_network(f"{prefix}.{vlan}.0/24").overlaps(net) for net in nets)
        assert all(net.subnet_of(ipaddress.ip_network(f"{prefix}.0.0/16")) for net in nets)


def _code_lines(path: Path):
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith(("#", "{#")):
            continue
        yield number, line.split(" #", 1)[0]


#: The one place a role may still name 10.0: the default of its prefix variable, for a run without platform_address.
_PREFIX_DEFAULT = re.compile(r"platform_net_prefix \| default\('10\.0'\)")


def _role_literal_hits(role: str) -> list[str]:
    hits = []
    for path in sorted((ROLES / role).rglob("*")):
        if path.suffix not in (".yml", ".yaml", ".j2") or "/tests/" in path.as_posix():
            continue
        for number, code in _code_lines(path):
            if _ADDRESS.search(_PREFIX_DEFAULT.sub("", code)):
                hits.append(f"{path.relative_to(REPO)}:{number}")
    return hits


def test_sdn_gateway_names_no_10_0_address_outside_comments():
    assert _role_literal_hits("sdn_gateway") == []


def test_the_role_guard_catches_a_seeded_literal(tmp_path, monkeypatch):
    role = tmp_path / "seeded" / "defaults"
    role.mkdir(parents=True)
    (role / "main.yml").write_text(
        "# 10.0.20.10 in a comment is fine\n"
        "a: \"{{ platform_net_prefix | default('10.0') }}.20.10\"\n"
        "b: \"10.0.20.10\"\n"
        "c: \"{{ x }}\"  # trailing 10.0.20.10 is fine\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys.modules[__name__], "ROLES", tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "REPO", tmp_path)
    assert _role_literal_hits("seeded") == ["seeded/defaults/main.yml:3"]


# --- the platform_address role ---------------------------------------------------------------------------------------------------------------------------

_PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - name: Resolve the platform index
      ansible.builtin.import_role:
        name: platform_address
    - name: Record the result
      ansible.builtin.copy:
        content: "{{ {'index': platform_index | int, 'prefix': platform_net_prefix} | to_json }}"
        dest: "{{ out_file }}"
        mode: "0600"
"""


def _run_platform_address(tmp_path: Path, env_text: str | None, *extra: str):
    play = tmp_path / "play.yml"
    play.write_text(_PLAY, encoding="utf-8")
    out = tmp_path / "out.json"
    argv = [_ansible_playbook(), "-i", "localhost,", str(play),
            "-e", f"out_file={out}",
            "-e", f"platform_address_python={sys.executable}",
            "-e", f"platform_address_repo_root={REPO}"]
    if env_text is not None:
        env_file = tmp_path / "cluster.env"
        env_file.write_text(env_text, encoding="utf-8")
        argv += ["-e", f"cluster_env_file={env_file}"]
    argv += list(extra)
    env = {"ANSIBLE_ROLES_PATH": str(ROLES), "ANSIBLE_NOCOLOR": "1", "PATH": "/usr/bin:/bin",
           "HOME": str(Path.home()), "ANSIBLE_LOCAL_TEMP": str(tmp_path / "tmp")}
    proc = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=tmp_path)
    result = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else None
    return proc, result


@needs_ansible
def test_platform_address_absent_key_is_index_0(tmp_path):
    proc, result = _run_platform_address(tmp_path, 'PROXMOX_ENDPOINT="https://x:8006"\n')
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert result == {"index": 0, "prefix": "10.0"}


@needs_ansible
def test_platform_address_reads_the_cluster_env_file(tmp_path):
    proc, result = _run_platform_address(tmp_path, 'PLATFORM_INDEX="7"\n')
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert result == {"index": 7, "prefix": "10.7"}


@needs_ansible
def test_an_explicit_index_wins_over_the_env_file(tmp_path):
    proc, result = _run_platform_address(tmp_path, 'PLATFORM_INDEX="7"\n', "-e", "platform_index=3")
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert result == {"index": 3, "prefix": "10.3"}


@needs_ansible
def test_without_an_env_file_the_index_is_0(tmp_path):
    proc, result = _run_platform_address(tmp_path, None)
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert result == {"index": 0, "prefix": "10.0"}


@needs_ansible
@pytest.mark.parametrize("env_text, extra", [('PLATFORM_INDEX="256"\n', ()), ('PLATFORM_INDEX="x"\n', ()),
                                             ("", ("-e", "platform_index=300")), ("", ("-e", "platform_index=-1"))])
def test_an_invalid_index_stops_the_play(tmp_path, env_text, extra):
    proc, result = _run_platform_address(tmp_path, env_text, *extra)
    assert proc.returncode != 0 and result is None
    assert "PLATFORM_INDEX must be an integer from 0 to 255" in proc.stdout


# --- AC-5: imports and child argv ------------------------------------------------------------------------------------------------------------------------

_ROLE_REF_KEYS = ("ansible.builtin.import_role", "ansible.builtin.include_role", "import_role", "include_role")


def _role_uses_index(role: str) -> bool:
    if role == "platform_address":
        return False
    base = ROLES / role
    for path in base.rglob("*"):
        if path.is_file() and path.suffix in (".yml", ".yaml", ".j2") and "/tests/" not in path.as_posix():
            if _USES_INDEX.search(path.read_text(encoding="utf-8")):
                return True
    return False


def _task_role_refs(tasks, base_dir: Path) -> list[str]:
    """Role names a task list runs, in order (static names only), descending into blocks and task includes."""
    refs: list[str] = []
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        for nested in ("block", "rescue", "always"):
            refs += _task_role_refs(task.get(nested), base_dir)
        for key in _ROLE_REF_KEYS:
            spec = task.get(key)
            if isinstance(spec, dict) and isinstance(spec.get("name"), str) and "{{" not in spec["name"]:
                refs.append(spec["name"])
        for key in ("ansible.builtin.include_tasks", "ansible.builtin.import_tasks", "include_tasks", "import_tasks"):
            spec = task.get(key)
            name = spec.get("file") if isinstance(spec, dict) else spec
            if isinstance(name, str) and "{{" not in name and (base_dir / name).is_file():
                refs += _task_role_refs(yaml.safe_load((base_dir / name).read_text(encoding="utf-8")), base_dir)
    return refs


def _role_closure(role: str, seen: set[str] | None = None) -> set[str]:
    seen = set() if seen is None else seen
    if role in seen or not (ROLES / role).is_dir():
        return seen
    seen.add(role)
    meta = ROLES / role / "meta" / "main.yml"
    if meta.is_file():
        for dep in (yaml.safe_load(meta.read_text(encoding="utf-8")) or {}).get("dependencies") or []:
            name = dep.get("role", dep.get("name")) if isinstance(dep, dict) else dep
            if isinstance(name, str):
                _role_closure(name, seen)
    for tasks in (ROLES / role / "tasks").glob("*.yml"):
        for ref in _task_role_refs(yaml.safe_load(tasks.read_text(encoding="utf-8")), ROLES / role / "tasks"):
            _role_closure(ref, seen)
    return seen


def _play_sequence(play: dict, base_dir: Path) -> list[str]:
    seq = _task_role_refs(play.get("pre_tasks"), base_dir)
    for entry in play.get("roles") or []:
        name = entry if isinstance(entry, str) else (entry.get("role") or entry.get("name"))
        if isinstance(name, str):
            seq.append(name)
    seq += _task_role_refs(play.get("tasks"), base_dir)
    seq += _task_role_refs(play.get("post_tasks"), base_dir)
    return seq


def _import_violations(playbook: Path) -> list[str]:
    """Plays that run a role using the index without importing platform_address before it."""
    out = []
    plays = yaml.safe_load(playbook.read_text(encoding="utf-8")) or []
    for number, play in enumerate(plays):
        if not isinstance(play, dict) or "hosts" not in play:
            continue
        imported = False
        sequence = _play_sequence(play, playbook.parent)
        for role in sequence:
            if role == "platform_address":
                imported = True
            elif not imported and any(_role_uses_index(r) for r in _role_closure(role)):
                out.append(f"{playbook.name} play {number}: {role} before platform_address")
                break
        # The play's own vars and task arguments may name the prefix too (lazy, so the import may come anywhere in it).
        if _play_names_index(play) and "platform_address" not in sequence:
            out.append(f"{playbook.name} play {number}: names the index without importing platform_address")
    return out


def _play_names_index(play: dict) -> bool:
    """The play's own vars or tasks name the index (the platform_address import itself excepted)."""
    text = yaml.safe_dump({k: v for k, v in play.items() if k != "name"})
    return bool(_USES_INDEX.search(text.replace("name: platform_address", "")))


def _playbook_needs_index(playbook: Path) -> bool:
    plays = yaml.safe_load(playbook.read_text(encoding="utf-8")) or []
    return any(_play_names_index(p) or
               any(_role_uses_index(r) for role in _play_sequence(p, playbook.parent) for r in _role_closure(role))
               for p in plays if isinstance(p, dict) and "hosts" in p)


def _playbooks() -> list[Path]:
    return sorted(PLAYBOOKS.glob("*.yml"))


def test_every_playbook_imports_platform_address_before_a_role_that_uses_the_index():
    violations = [v for pb in _playbooks() for v in _import_violations(pb)]
    assert violations == []


def test_the_playbooks_that_need_the_index_are_the_known_set():
    names = sorted(pb.name for pb in _playbooks() if _playbook_needs_index(pb))
    assert names == sorted([
        # phase 3: Terraform and the gateway
        "mailcatcher-bootstrap.yml", "platform-bootstrap.yml", "project-consumer-bootstrap.yml", "sdn-gateway.yml",
        "svc-01-bootstrap.yml", "svc-03-bootstrap.yml", "svc-06-bootstrap.yml", "svc-07-bootstrap.yml", "svc-09-bootstrap.yml",
        "svc-10-bootstrap.yml", "svc-17-18-bootstrap.yml",
        # phase 4: the service configurators and their health gates
        "consumer-workload-ready.yml", "garage-bucket-provision.yml", "garage.yml", "hello-workload-deploy.yml", "mailcatcher.yml",
        "observability.yml", "openbao.yml", "pdns.yml", "postgres.yml", "svc-08-bootstrap.yml", "svc10-health.yml", "traefik.yml",
        "zitadel-org-provision.yml", "zitadel-smtp.yml", "zitadel-user-provision.yml", "zitadel.yml",
    ])


def _child_launches():
    """(role, task file, task text, target playbook names) for every task that runs ansible-playbook."""
    names = {pb.name for pb in _playbooks()}
    for role_dir in sorted(ROLES.iterdir()):
        defaults_file = role_dir / "defaults" / "main.yml"
        defaults = (yaml.safe_load(defaults_file.read_text(encoding="utf-8")) or {}) if defaults_file.is_file() else {}
        for tasks_file in sorted((role_dir / "tasks").glob("*.yml")) if (role_dir / "tasks").is_dir() else []:
            stack = list(yaml.safe_load(tasks_file.read_text(encoding="utf-8")) or [])
            while stack:
                task = stack.pop(0)
                if not isinstance(task, dict):
                    continue
                for nested in ("block", "rescue", "always"):
                    stack += list(task.get(nested) or [])
                # A command that runs ansible-playbook, or a set_fact that builds such an argv (a Jinja list expression)
                # for a later command. A set_fact holding a plain command string is a hint printed for the operator.
                cmd = task.get("ansible.builtin.command") or task.get("command") or task.get("ansible.builtin.shell")
                facts = task.get("ansible.builtin.set_fact") or task.get("set_fact")
                if cmd is None and isinstance(facts, dict):
                    cmd = {k: v for k, v in facts.items()
                           if isinstance(v, str) and v.lstrip().startswith("{{") and "ansible-playbook" in v} or None
                text = yaml.safe_dump(task, sort_keys=True)
                if cmd is None or "ansible-playbook" not in yaml.safe_dump(cmd):
                    continue
                referenced = text + "".join(yaml.safe_dump(v) for k, v in defaults.items() if k in text)
                targets = sorted(n for n in names if re.search(rf"(?<![\w-]){re.escape(n)}", referenced))
                yield role_dir.name, tasks_file.name, text, targets


def test_every_child_playbook_that_needs_the_index_receives_it():
    needs = {pb.name for pb in _playbooks() if _playbook_needs_index(pb)}
    missing = [f"{role}/{tf} -> {', '.join(t for t in targets if t in needs)}"
               for role, tf, text, targets in _child_launches()
               if any(t in needs for t in targets) and "platform_index=" not in text]
    assert missing == []


def test_the_child_launch_scan_finds_the_known_orchestrators():
    found = {(role, tf) for role, tf, _text, targets in _child_launches()
             if {"sdn-gateway.yml", "svc-01-bootstrap.yml"} & set(targets) or "svc-07-bootstrap.yml" in targets}
    assert {("platform_gateway", "main.yml"), ("platform_clean_slate", "main.yml"), ("svc06_provision", "main.yml"),
            ("consumer_provision", "main.yml"), ("consumer_clean_slate", "main.yml"), ("svc06_clean_slate", "main.yml")} <= found


def test_the_import_check_catches_a_missing_import(tmp_path):
    pb = tmp_path / "x.yml"
    pb.write_text("- hosts: localhost\n  tasks:\n    - ansible.builtin.import_role:\n        name: sdn_gateway\n", encoding="utf-8")
    assert _import_violations(pb) == ["x.yml play 0: sdn_gateway before platform_address"]
    pb.write_text("- hosts: localhost\n  tasks:\n    - ansible.builtin.import_role:\n        name: platform_address\n"
                  "    - ansible.builtin.import_role:\n        name: sdn_gateway\n", encoding="utf-8")
    assert _import_violations(pb) == []
