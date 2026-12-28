"""No secret on a command line: not in a task's ``cmd`` or ``argv``, and not in its ``environment:`` (owner decision 2026-12-16; a
release blocker for the next tag).
A value on a ``docker exec`` argv (``-e BAO_TOKEN=<value>``) is visible in the process list of the target host for the call's duration.
The earlier guard (WS-C62) allowed the name-only form ``-e BAO_TOKEN`` with the value in ``environment:``. That leaks too: Ansible runs
the module as ``/bin/sh -c 'BAO_TOKEN=<value> /usr/bin/python3 …/AnsiballZ_command.py'`` on the target (measured 2026-12-16 with
ansible-core 2.21.4, ``-vvvv``), so the value is on that shell's command line. The sanctioned channel is ``stdin:`` (the module payload),
read inside the container with ``sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; exec bao …'``.
This guard renders every task of every role and playbook with Ansible's templating: each secret-bearing variable is set to a sentinel,
and the rendered ``cmd``, ``argv``, free-form command string, ``shell`` and ``environment`` must not contain one. A value the offline
renderer cannot resolve falls back to the names it references, followed through defaults, include vars and play vars.
"""
from __future__ import annotations
import functools
import re
import sys
from pathlib import Path
import pytest
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_ansible_snapshot as snap  # noqa: E402
REPO = Path(__file__).resolve().parents[2]
ANSIBLE = REPO / "ansible"
#: A variable whose name says it holds a secret value (not a path, a field name, an env var name, a TTL or a flag).
_SECRET = re.compile(r"(token|secret|password|passwd|_pat$|_pat_|masterkey|unseal_key|private_key)", re.I)
_NOT_A_VALUE = re.compile(r"(_path|_paths|_field|_fields|_env|_env_var|_var|_file|_files|_dir|_ttl|_ttls|_num_uses|_name|_names|_mount|_role"
                          r"|_policy|_policies|_url|_addr|_host|_user|_id_dest|_dest|_mode|_owner|_length|_enabled|_strict|_present|_stored"
                          r"|_suffix|_prefix|_bin|_container|_args|_cmd|_check|_regex|_label|_kind|_type|_token_id|_period|_required|_tmpl|_arg|_days|_stat)$", re.I)
_SECRET_ENV = re.compile(r"lookup\(\s*['\"]ansible\.builtin\.env['\"]\s*,\s*['\"]([A-Z_]*(TOKEN|SECRET|PASSWORD)[A-Z_]*)['\"]")
_SHELL_VAR = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
_JINJA = re.compile(r"{{(.*?)}}|{%(.*?)%}", re.S)
_NAME = re.compile(r"(?<![\w.'\"\]])([a-z_][a-z0-9_]*)\b")
COMMAND_MODULES = ("ansible.builtin.command", "command", "ansible.builtin.shell", "shell", "ansible.builtin.raw", "raw",
                   "community.docker.docker_container_exec")
#: Variables whose name matches ``_SECRET`` but that hold an identifier, never a value, each with the reason.
NOT_A_SECRET = {
    "platform_cs_revoke_token": "the user!id part of PROXMOX_API_TOKEN, split before '=' (the value is dropped)",
}
#: An environment variable whose name says it carries a secret value (an access key ID is an identifier).
_SECRET_ENV_KEY = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|_KEY|_PAT)(_VALUE)?$", re.I)
_NOT_A_SECRET_ENV_KEY = re.compile(r"(_ID|_FILE|_PATH|_ENV|_NAME)$", re.I)
def _is_secret_name(name: str) -> bool:
    return name not in NOT_A_SECRET and bool(_SECRET.search(name)) and not _NOT_A_VALUE.search(name)
def _is_secret_env_key(key: str) -> bool:
    return bool(_SECRET_ENV_KEY.search(key)) and not _NOT_A_SECRET_ENV_KEY.search(key)
#: ``(x | default({})) is changed`` and the like give a boolean: the tested name is not a value on the command line.
_IS_TEST = re.compile(r"\(?\s*[a-z_][a-z0-9_]*\s*(?:\|\s*default\([^)]*\))?\s*\)?\s+is\s+(?:not\s+)?"
                      r"(?:changed|skipped|failed|succeeded|success|defined|undefined)\b")
def _names(value) -> set[str]:
    out = set()
    for a, b in _JINJA.findall(str(value)):
        expr = _IS_TEST.sub(" ", re.sub(r"'[^']*'|\"[^\"]*\"", "", a or b))
        out.update(_NAME.findall(expr))
    return out
def _env_of(node) -> dict:
    """A node's ``environment:``: a dict as written, or a templated string kept under ``@`` (expanded in ``_expand_env``)."""
    env = node.get("environment") if isinstance(node, dict) else None
    if isinstance(env, dict):
        return dict(env)
    return {"@": env} if isinstance(env, str) else {}
def _walk(node, inherited_env, out, path):
    if isinstance(node, list):
        for item in node:
            _walk(item, inherited_env, out, path)
    elif isinstance(node, dict):
        env = {**inherited_env, **_env_of(node)}
        if any(k in node for k in ("block", "rescue", "always")):
            for key in ("block", "rescue", "always"):
                _walk(node.get(key) or [], env, out, path)
            return
        out.append((path, node, env))
def _tasks():
    defs: dict[str, list] = {}
    tasks = []
    for p in sorted(ANSIBLE.rglob("*.yml")):
        if "tests" in p.parts or "molecule" in p.parts:
            continue
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if p.parent.name in ("defaults", "vars") or "group_vars" in p.parts:
            for k, v in (data.items() if isinstance(data, dict) else []):
                defs.setdefault(k, []).append(v)
            continue
        for item in data if isinstance(data, list) else []:
            if isinstance(item, dict) and "hosts" in item:
                for k, v in (item.get("vars") or {}).items():
                    defs.setdefault(k, []).append(v)
                env = _env_of(item)
                for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                    _walk(item.get(key) or [], env, tasks, p)
            else:
                _walk(item, {}, tasks, p)
    for _p, t, _e in tasks:
        for mod in ("set_fact", "ansible.builtin.set_fact"):
            if isinstance(t.get(mod), dict):
                for k, v in t[mod].items():
                    defs.setdefault(k, []).append(v)
        if isinstance(t.get("vars"), dict):
            for k, v in t["vars"].items():
                defs.setdefault(k, []).append(v)
    return defs, tasks
DEFS, TASKS = _tasks()
#: Session cache (one per pytest process, so one per xdist worker): DEFS is fixed at import, so a top-level chain depends on the name
#: only. Without it every render walked every definition's chain again (216 of 256 s of this guard).
_CHAINS: dict[str, list[str] | None] = {}
def _secret_chain(name: str, seen=()) -> list[str] | None:
    """The chain by which ``name`` holds a secret value: a secret-named variable, or one defined from one, or an env lookup of a secret."""
    if not seen:
        if name not in _CHAINS:
            _CHAINS[name] = _secret_chain_walk(name, ())
        return _CHAINS[name]
    return _secret_chain_walk(name, seen)
def _secret_chain_walk(name: str, seen) -> list[str] | None:
    if name in seen:
        return None
    if _is_secret_name(name):
        return [name]
    for value in DEFS.get(name, []):
        m = _SECRET_ENV.search(str(value))
        if m:
            return [name, f"env {m.group(1)}"]
        for n in _names(value):
            chain = _secret_chain(n, seen + (name,))
            if chain:
                return [name] + chain
    return None
def _command_parts(task: dict) -> dict[str, object]:
    parts: dict[str, object] = {}
    for mod in COMMAND_MODULES:
        if mod in task:
            args = task[mod]
            if isinstance(args, dict):
                for key in ("cmd", "argv", "_raw_params", "command"):
                    if key in args:
                        parts[f"{mod}.{key}"] = args[key]
            else:
                parts[mod] = args
    if isinstance(task.get("args"), dict):
        for key in ("cmd", "argv"):
            if key in task["args"]:
                parts[f"args.{key}"] = task["args"][key]
    return parts
SENTINEL = "SENTINEL-SECRET-7f31"
@functools.cache
def _render_base():
    """The task-independent part of every render, built once per session: the secret variables over DEFS, the trusted DEFS
    defaults and the trusted common inputs (``_trust`` maps a dict value by value, so trusting the parts equals trusting the merge)."""
    from ansible.parsing.dataloader import DataLoader
    secret_vars = {n: SENTINEL for n in DEFS if _secret_chain(n)}
    defaults = snap._trust({k: v[0] for k, v in DEFS.items() if v and not isinstance(v[0], (dict, list))})
    return DataLoader(), secret_vars, defaults, snap._trust(dict(snap.COMMON_INPUTS))
def _render(value, task_vars: dict):
    """Render with every secret-bearing variable (by name, and every variable that holds one) set to the sentinel."""
    from ansible.template import Templar
    loader, base_secrets, defaults, common = _render_base()
    secret_vars = {**base_secrets, **{n: SENTINEL for n in _names(value) if _secret_chain(n)}}
    variables = {**defaults, **snap._trust(dict(task_vars)), **common, **secret_vars,
                 "platform_index": 0, "platform_net_prefix": "10.0", "hostvars": {"localhost": {"platform_net_prefix": "10.0"}}}
    try:
        return str(Templar(loader=loader, variables=variables).template(snap._trust(value)))
    except Exception:  # noqa: BLE001 - offline: a registered result or a fact; fall back to the names it references
        return None
def _expand_env(env: dict) -> dict:
    """Replace a templated ``environment: "{{ name }}"`` by the entries of every dict ``name`` is defined as."""
    out = {k: v for k, v in env.items() if k != "@"}
    if "@" in env:
        m = re.fullmatch(r"\s*{{\s*([a-z_][a-z0-9_]*)\s*}}\s*", str(env["@"]))
        dicts = [d for d in DEFS.get(m.group(1), []) if isinstance(d, dict)] if m else []
        for d in dicts:
            out.update(d)
        if not dicts:
            out["<templated>"] = env["@"]
    return out
def _findings() -> list[str]:
    out = []
    for path, task, env in TASKS:
        rel = path.relative_to(REPO)
        name = task.get("name", "?")
        task_vars = task.get("vars") if isinstance(task.get("vars"), dict) else {}
        env = _expand_env(env)
        checks = {**_command_parts(task), **{f"environment.{k}": v for k, v in env.items()}}
        for key, value in env.items():
            if _is_secret_env_key(key) and str(value or "").strip():
                out.append(f"{rel}: {name}: environment.{key} is named as a secret")
        for where, value in checks.items():
            m = _SECRET_ENV.search(str(value))
            if m:  # offline the lookup renders empty, so name it directly
                out.append(f"{rel}: {name}: {where} -> env {m.group(1)}")
                continue
            expanded = [n for n in _SHELL_VAR.findall(str(value)) if _is_secret_env_key(n)]
            if expanded and not where.startswith("environment."):
                # a shell in the command (`sh -c '... k="$SECRET"'`) expands the value onto the argv of what it starts
                out.append(f"{rel}: {name}: {where} expands ${expanded[0]} onto a command line")
                continue
            rendered = _render(value, task_vars)
            if rendered is not None and SENTINEL in rendered:
                out.append(f"{rel}: {name}: {where} carries a secret value")
                continue
            if rendered is None:
                for n in sorted(_names(value)):
                    chain = _secret_chain(n)
                    if chain:
                        out.append(f"{rel}: {name}: {where} -> {' -> '.join(chain)}")
                        break
    return sorted(set(out))
def test_the_guard_sees_the_tasks_and_the_secret_variables():
    assert len(TASKS) > 1500, len(TASKS)
    assert _secret_chain("openbao_admin_token") and _secret_chain("openbao_root_token") and not _secret_chain("openbao_admin_token_env_var")
    assert not _secret_chain("platform_pve_identity_token_id")
    assert _is_secret_env_key("TF_VAR_proxmox_api_token") and _is_secret_env_key("ZITADEL_PROVISION_TOKEN_VALUE")
    assert not _is_secret_env_key("S3_ACCESS_KEY_ID") and not _is_secret_env_key("OPENBAO_ADMIN_TOKEN_FILE")
    tf = _expand_env({"@": "{{ svc01_tf_env }}"})
    assert "TF_VAR_platform_index" in tf and "TF_VAR_proxmox_api_token" not in tf, sorted(tf)
def test_no_task_puts_a_secret_on_a_command_line_or_in_environment():
    findings = _findings()
    assert findings == [], f"{len(findings)} tasks put a secret on a command line:\n" + "\n".join(findings)
def test_the_sentinel_is_found_in_a_task_that_leaks_it(tmp_path):
    """Non-vacuity: the renderer finds a secret on the argv and in environment."""
    leaky = {"name": "x", "ansible.builtin.command": {"argv": ["docker", "exec", "-e", "BAO_TOKEN={{ openbao_admin_token }}", "c"]},
             "environment": {"BAO_TOKEN": "{{ openbao_admin_token }}"}}
    assert SENTINEL in _render(leaky["ansible.builtin.command"]["argv"], {})
    assert SENTINEL in _render(leaky["environment"]["BAO_TOKEN"], {})
    safe = {"argv": ["docker", "exec", "-i", "c", "sh", "-c", "read -r BAO_TOKEN; export BAO_TOKEN; exec bao status"],
            "stdin": "{{ openbao_admin_token }}"}
    assert SENTINEL not in _render(safe["argv"], {})
    assert [n for n in _SHELL_VAR.findall("bao kv put p api_key=\"$PDNS_API_KEY\"") if _is_secret_env_key(n)]
    assert not [n for n in _SHELL_VAR.findall(safe["argv"][-1]) if _is_secret_env_key(n)]
