"""No role falls back to the N = 0 addresses (fail closed; AC-11 of platform-address-plan).

The unsealer of an N = 1 platform bound ``10.0.20.11`` because the play skipped ``platform_address`` and every
``platform_net_prefix | default('10.0')`` filled in index 0. The fallbacks are gone; every role that uses the prefix or the index
depends on ``platform_address_required``, which stops with ``platform_index_unresolved`` and a remedy when the play did not set
the index. A lint keeps new fallbacks out. The N = 1 render (no ``10.0.`` outside the ``10.0.0.0/8`` ACL) is pinned in
``test_address_plan_services.py::test_with_index_1_no_service_names_a_10_0_address``. Offline: YAML and ``ansible-playbook`` on
localhost in check mode.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
_USES = re.compile(r"platform_net_prefix|platform_index")
#: An Ansible fallback of the prefix or the index: default('10.0'), default("10.0"), platform_index | default(...).
_FALLBACK = re.compile(r"""default\(\s*['"]10\.0['"]|platform_index\s*\|\s*default\(|platform_net_prefix\s*\|\s*default\(""")
#: The resolver itself: an absent PLATFORM_INDEX is 0 by the spec (R4); it is the one place that may say so.
_RESOLVER = ROLES / "platform_address"


def _using_roles() -> list[str]:
    out = []
    for role in sorted(p for p in ROLES.iterdir() if p.is_dir() and p.name not in ("platform_address", "platform_address_required")):
        files = [f for f in role.rglob("*") if f.is_file() and f.suffix in (".yml", ".j2") and "meta" not in f.parts]
        if any(_USES.search(f.read_text(encoding="utf-8")) for f in files):
            out.append(role.name)
    return out


def test_no_ansible_file_falls_back_to_index_0():
    hits = []
    for path in sorted((REPO / "ansible").rglob("*")):
        if path.is_file() and path.suffix in (".yml", ".yaml", ".j2") and _RESOLVER not in path.parents and "tests" not in path.parts:
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _FALLBACK.search(line):
                    hits.append(f"{path.relative_to(REPO)}:{n}: {line.strip()[:120]}")
    assert not hits, "a platform fallback is back (use the platform_address role instead):\n" + "\n".join(hits)


_PYTHON_ROOTS = ("scripts", "infra/platform-foundation/scripts", "examples")


def _python_sources():
    for base in _PYTHON_ROOTS:
        for path in sorted((REPO / base).rglob("*.py")):
            if "tests" not in path.relative_to(REPO).parts and "__pycache__" not in path.parts:
                yield path


def _is_ten_zero(node) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and re.match(r"^10\.0(\.|$)", node.value) is not None


def test_no_python_default_falls_back_to_index_0():  # AC-11: the handoff's platform section got the N = 0 addresses by default
    hits = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(REPO)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                a = node.args
                positional = [*a.posonlyargs, *a.args]
                pairs = list(zip(positional[len(positional) - len(a.defaults):], a.defaults))
                pairs += [(arg, d) for arg, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
                for arg, default in pairs:
                    unset = isinstance(default, ast.Constant) and default.value is None  # "not given": the caller decides
                    if ("platform_index" in arg.arg and not unset) or _is_ten_zero(default):
                        hits.append(f"{rel}:{default.lineno}: parameter {arg.arg} has a default")
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
                  and any(isinstance(x, ast.Constant) and x.value == "--platform-index" for x in node.args)):
                for kw in node.keywords:
                    if kw.arg == "default" and not (isinstance(kw.value, ast.Constant) and kw.value.value is None):
                        hits.append(f"{rel}:{node.lineno}: --platform-index has a default")
    assert not hits, "a Python fallback to index 0 is back (the caller must pass its platform's index):\n" + "\n".join(hits)


#: The functions that take the platform index (position of the index argument). A literal 0 there is a fallback to N = 0.
_INDEX_ARG = {"platform_prefix": 0, "platform_block": 0, "subnet_cidr": 1, "gateway_ip": 1, "host_ip": 2, "gateway_address": 1,
              "platform_range": 0, "route_remedy": 3, "endpoints": 0, "consumer_db_host_ip": 2, "check": 2, "evaluate": 3}


def _mentions_index(node) -> bool:
    return "index" in ast.unparse(node).lower()


def test_no_python_code_falls_back_to_index_0():  # AC-11 fix MR, round 2: openbao_primary(env_file=None), platform_block_of
    """The index comes from the cluster env file (absent = 0 there, legacy), never from code: no literal 0 as the index argument of an
    address function, no `... else 0` or `... or 0` that stands in for an index, no parameter whose None default becomes index 0."""
    hits = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(REPO)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                pos = _INDEX_ARG.get(name)
                literal = [k.value for k in node.keywords if k.arg == "platform_index"]
                if pos is not None and len(node.args) > pos:
                    literal.append(node.args[pos])
                if any(isinstance(v, ast.Constant) and v.value == 0 for v in literal):
                    hits.append(f"{rel}:{node.lineno}: {name}(...) with index 0")
            elif isinstance(node, ast.IfExp) and isinstance(node.orelse, ast.Constant) and node.orelse.value == 0 and _mentions_index(node):
                hits.append(f"{rel}:{node.lineno}: `... else 0` for an index")
            elif (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and isinstance(node.values[-1], ast.Constant)
                  and node.values[-1].value == 0 and _mentions_index(node)):
                hits.append(f"{rel}:{node.lineno}: `... or 0` for an index")
    assert not hits, "a code fallback to index 0 (take it from the cluster env file):\n" + "\n".join(hits)


@pytest.mark.parametrize("role", _using_roles())
def test_every_role_that_uses_the_index_requires_it(role):
    meta = yaml.safe_load((ROLES / role / "meta" / "main.yml").read_text(encoding="utf-8")) or {}
    deps = [d.get("role") if isinstance(d, dict) else d for d in meta.get("dependencies") or []]
    assert "platform_address_required" in deps, f"{role} uses the platform index but does not depend on platform_address_required"


def _run(tmp_path: Path, tasks: list[dict], *extra: str) -> subprocess.CompletedProcess:
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}]),
                    encoding="utf-8")
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(ROLES), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False"}
    return subprocess.run([str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "--check", str(play), *extra],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def test_a_role_without_the_import_stops_on_the_assert_instead_of_rendering_n0(tmp_path):
    proc = _run(tmp_path, [{"ansible.builtin.import_role": {"name": "pdns_install"}}])
    assert proc.returncode != 0
    assert "platform_index_unresolved: pdns_install builds" in proc.stdout and "import the platform_address role" in proc.stdout, proc.stdout[-2000:]
    assert "Require the platform index" in proc.stdout and "TASK [pdns_install" not in proc.stdout, "nothing of the role ran"


def test_the_same_role_passes_the_check_after_the_import(tmp_path):
    proc = _run(tmp_path, [{"ansible.builtin.import_role": {"name": "platform_address"}},
                           {"ansible.builtin.import_role": {"name": "platform_address_required"}}], "-e", "platform_index=1")
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert "platform_index = 1, platform_net_prefix = 10.1" in proc.stdout


def test_the_check_runs_under_tags(tmp_path):
    proc = _run(tmp_path, [{"ansible.builtin.import_role": {"name": "pdns_install"}, "tags": ["install"]}], "--tags", "install")
    assert proc.returncode != 0 and "platform_index_unresolved" in proc.stdout
