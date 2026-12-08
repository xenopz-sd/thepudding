"""Offline tests for fix-consumer-expose-route-and-gateway-docs.

Spec: .kiro/specs/fix-consumer-expose-route-and-gateway-docs/ (bugfix.md 2.1-2.6, 3.1-3.6).

Three defects found by the 2026-11-24 live acceptance:

1. The manifest's ``expose`` block never reached the Traefik route: onboarding set the
   route facts in its own process, but the route is rendered by ``openbao-agent`` inside
   the separate ``hello-workload-deploy.yml`` run, which did not read the manifest.
2. The end-to-end route check ran in onboarding Phase 4 (before the workload exists) and
   probed ``/`` (which the reference workload does not serve).
3. The documented manual gateway command fed ``registry_status.py --json`` keys the
   ``sdn_gateway`` role does not read, so the role saw an empty active set.

Structural tests over the role YAML plus a Jinja render of the route-host expression;
no cluster, no secret. Run:
  ~/venv/devinfra/bin/pytest tests/installer/test_consumer_expose_route_wiring.py -q
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "scripts" / "installer"))

import consumer_manifest as cm  # noqa: E402

_DEPLOY_TASKS = _REPO_ROOT / "ansible" / "roles" / "hello_workload_deploy" / "tasks" / "main.yml"
_DEPLOY_DEFAULTS = _REPO_ROOT / "ansible" / "roles" / "hello_workload_deploy" / "defaults" / "main.yml"
_PROVISION_TASKS = _REPO_ROOT / "ansible" / "roles" / "consumer_provision" / "tasks" / "main.yml"
_HANDOFF_TASKS = _REPO_ROOT / "ansible" / "roles" / "consumer_handoff" / "tasks" / "main.yml"
_SDN_DEFAULTS = _REPO_ROOT / "ansible" / "roles" / "sdn_gateway" / "defaults" / "main.yml"
_REGISTRY_SCRIPTS = _REPO_ROOT / "infra" / "platform-foundation" / "scripts"

_ROUTE_KEYS = (
    "openbao_agent_workload_host_rule",
    "openbao_agent_workload_http_port",
    "openbao_agent_traefik_route_enabled",
)


def _iter_tasks(node):
    if isinstance(node, list):
        for item in node:
            yield from _iter_tasks(item)
    elif isinstance(node, dict):
        yield node
        for key in ("block", "rescue", "always"):
            if key in node:
                yield from _iter_tasks(node[key])


def _tasks(path: Path) -> list[dict]:
    return list(_iter_tasks(yaml.safe_load(path.read_text(encoding="utf-8"))))


def _index(tasks: list[dict], pred) -> int:
    for i, t in enumerate(tasks):
        if pred(t):
            return i
    return -1


def _is_agent_include(t: dict) -> bool:
    inc = t.get("ansible.builtin.include_role") or t.get("include_role")
    return isinstance(inc, dict) and inc.get("name") == "openbao-agent"


def _route_fact_task(tasks: list[dict]) -> dict | None:
    for t in tasks:
        sf = t.get("ansible.builtin.set_fact")
        if isinstance(sf, dict) and "openbao_agent_workload_host_rule" in sf:
            return t
    return None


# --------------------------------------------------------------------------- #
# Defect 1 — the route is derived from the manifest's expose block.
# manifest-apply-entrypoint S11 (AP-EXP-01, AP-EXP-02): the derivation moved from the reference deployer to the apply
# entry point's `consumer_expose` role, which is the route's only writer. These tests follow it there.
# --------------------------------------------------------------------------- #
_EXPOSE_TASKS = _REPO_ROOT / "ansible" / "roles" / "consumer_expose" / "tasks" / "main.yml"
_EXPOSE_DEFAULTS = _REPO_ROOT / "ansible" / "roles" / "consumer_expose" / "defaults" / "main.yml"
def _traefik_route_include(tasks: list[dict], state: str) -> dict:
    for t in tasks:
        inc = t.get("ansible.builtin.include_role") or {}
        if inc.get("name") == "traefik_route" and str((t.get("vars") or {}).get("traefik_route_state")) == state:
            return t
    raise AssertionError(f"no traefik_route include with state {state}")
def test_apply_registers_the_route_from_expose():
    tasks = _tasks(_EXPOSE_TASKS)
    include = _traefik_route_include(tasks, "present")
    v = include["vars"]
    for key in ("route_name", "route_host_rule", "route_backend_url", "route_entrypoint", "route_tls", "traefik_guest_host"):
        assert key in v, key
    assert "register" in str(include.get("when", ""))
def test_apply_route_host_renders_expose_host_dot_platform_domain():
    v = _traefik_route_include(_tasks(_EXPOSE_TASKS), "present")["vars"]
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    ctx = {
        "consumer_manifest": {"expose": {"enabled": True, "host": "moto", "port": 9000}},
        "consumer_platform_domain": "lab.example.test",
        "consumer_workload_guest_ip": "10.0.108.11",
        "project_slug": "x",
        "consumer_expose_route_name": "x-workload",
        "consumer_expose_entrypoint": "websecure",
        "consumer_expose_traefik_guest_host": "10.0.20.12",
    }
    render = lambda key: env.from_string(str(v[key])).render(ctx).strip()  # noqa: E731
    assert render("route_host_rule") == "moto.lab.example.test"
    assert render("route_backend_url") == "http://10.0.108.11:9000"
    assert render("route_name") == "x-workload" and render("route_entrypoint") == "websecure"
    assert v["route_tls"] is True
def test_deploy_step_keeps_only_the_port_and_never_writes_the_route():
    tasks = _tasks(_DEPLOY_TASKS)
    assert _route_fact_task(tasks) is None, "the deployer no longer derives the route host"
    port_tasks = [t for t in tasks if "openbao_agent_workload_http_port" in str(t.get("ansible.builtin.set_fact", ""))]
    assert port_tasks and "expose" in str(port_tasks[0].get("when", ""))
    include = tasks[_index(tasks, _is_agent_include)]
    inc_vars = include.get("vars", {}) or {}
    assert inc_vars["openbao_agent_traefik_route_enabled"] is False, "AP-EXP-02: one writer"
    for key in ("openbao_agent_workload_host_rule", "openbao_agent_mock_edge_network"):
        assert key not in inc_vars, f"the agent include must not hard-code {key}"
def test_deploy_step_validates_the_manifest_on_the_control_node_fail_closed():
    tasks = _tasks(_DEPLOY_TASKS)
    checks = [
        t for t in tasks
        if "consumer_manifest.py" in str(t.get("ansible.builtin.command", ""))
        and "--check" in str(t.get("ansible.builtin.command", ""))
    ]
    assert checks, "the deploy step must validate the manifest with consumer_manifest.py --check"
    assert checks[0].get("delegate_to") == "localhost", "the manifest is validated on the control node"
def test_the_platform_domain_is_resolved_once_by_the_orchestrator():
    play = yaml.safe_load((_REPO_ROOT / "ansible" / "playbooks" / "project-consumer-bootstrap.yml").read_text(encoding="utf-8"))[0]
    first = play["tasks"][0]
    assert first["ansible.builtin.import_role"]["name"] == "platform_domain"
    assert first["vars"]["platform_domain_var"] == "consumer_platform_domain"
    assert "consumer_platform_domain" in _EXPOSE_TASKS.read_text(encoding="utf-8")
    assert "cluster_env.py" not in _DEPLOY_TASKS.read_text(encoding="utf-8")
# --------------------------------------------------------------------------- #
# Defect 2 — the route check probes expose.health_path once, at apply.
# --------------------------------------------------------------------------- #
def test_apply_probes_the_route_once_against_the_health_path():  # AT-P04
    tasks = _tasks(_EXPOSE_TASKS)
    probes = [t for t in tasks if "ansible.builtin.uri" in t]
    assert len(probes) == 1, "one probe"
    probe = probes[0]
    uri = probe["ansible.builtin.uri"]
    assert "consumer_expose_ingress_host" in str(uri["url"]) and "health_path" in str(uri["url"])
    assert "expose.host" in str(uri.get("headers", {}).get("Host", ""))
    assert "register" in str(probe.get("when", ""))
    assert "until" not in probe and "retries" not in probe, "no retry loop: the app is normally not deployed yet"
    assert "consumer_expose_probe_timeout" in str(uri["timeout"])
    defaults = yaml.safe_load(_EXPOSE_DEFAULTS.read_text(encoding="utf-8"))
    assert defaults["consumer_expose_probe_timeout"] == 10
    assert defaults["consumer_expose_pending_statuses"] == [-1, 404, 502, 503, 504]
    assert probe.get("failed_when") is False, "a missing app never fails the run (pending)"
    assert tasks.index(probe) > _index(tasks, lambda t: (t.get("ansible.builtin.include_role") or {}).get("name") == "traefik_route")
def test_the_deployer_has_no_route_probe_any_more():
    tasks = _tasks(_DEPLOY_TASKS)
    assert not [t for t in tasks if "ansible.builtin.uri" in t]
def test_onboarding_handoff_no_longer_probes_the_route():
    """Operator decision Q1: the deploy step is the only owner of the route check."""
    tasks = _tasks(_HANDOFF_TASKS)
    assert not [t for t in tasks if "ansible.builtin.uri" in t and "expose" in str(t)], (
        "consumer_handoff must not probe the exposed route"
    )
    assert "hello-workload-deploy.yml" in _HANDOFF_TASKS.read_text(encoding="utf-8"), (
        "the handoff must say the deploy step verifies the route"
    )


def test_onboarding_provision_carries_no_dead_route_facts():
    text = _PROVISION_TASKS.read_text(encoding="utf-8")
    for key in _ROUTE_KEYS:
        assert key not in text, f"consumer_provision must not set the unused {key}"


@pytest.mark.parametrize("path", ["/", "/cgi-bin/healthz", "/health?x=1"])
def test_expose_health_path_valid(path):
    m = {"slug": "moto", "workload": {"enabled": True}, "expose": {"enabled": True, "host": "moto", "health_path": path}}
    assert cm.validate_manifest(m) is m


@pytest.mark.parametrize("path", ["healthz", "/a b", "", 7, "/" + "a" * 255])
def test_expose_health_path_invalid(path):
    m = {"slug": "moto", "workload": {"enabled": True}, "expose": {"enabled": True, "host": "moto", "health_path": path}}
    with pytest.raises(cm.ManifestValidationError, match="expose.health_path"):
        cm.validate_manifest(m)


def test_expose_without_health_path_still_valid():
    """Preservation 3.4 + operator decision Q2 (optional, default /)."""
    m = {"slug": "moto", "workload": {"enabled": True}, "expose": {"enabled": True, "host": "moto", "port": 8080}}
    assert cm.validate_manifest(m) is m


# --------------------------------------------------------------------------- #
# Defect 3 — documented gateway commands feed the role's own variable names.
# --------------------------------------------------------------------------- #
_GATEWAY_DOCS = (
    _REPO_ROOT / "docs" / "TESTING.md",
    _REPO_ROOT / "ansible" / "playbooks" / "sdn-gateway.yml",
    _REGISTRY_SCRIPTS / "registry_status.py",
)


def _emitter_commands(text: str) -> list[str]:
    """Each registry_status.py invocation, joined across backslash continuations."""
    lines = [re.sub(r"^\s*#\s?", "", ln) for ln in text.splitlines()]
    cmds = []
    for i, ln in enumerate(lines):
        if "registry_status.py" in ln and "--" in "".join(lines[i:i + 3]):
            cmd = ln
            j = i
            while cmd.rstrip().endswith("\\") and j + 1 < len(lines):
                j += 1
                cmd = cmd.rstrip()[:-1] + " " + lines[j].strip()
            if "--out" in cmd:
                cmds.append(cmd)
    return cmds


def test_documented_gateway_emitter_commands_use_ansible_vars():
    found = 0
    for doc in _GATEWAY_DOCS:
        for cmd in _emitter_commands(doc.read_text(encoding="utf-8")):
            found += 1
            assert "--ansible-vars" in cmd, (
                f"{doc.relative_to(_REPO_ROOT)}: a documented registry_status.py command that "
                f"writes a vars file for sdn-gateway.yml must pass --ansible-vars: {cmd.strip()}"
            )
    assert found >= 5, f"expected the documented emitter commands (non-vacuous), found {found}"


def test_ansible_vars_keys_are_sdn_gateway_inputs(tmp_path):
    out = tmp_path / "vlan-status.json"
    proc = subprocess.run(
        [sys.executable, str(_REGISTRY_SCRIPTS / "registry_status.py"), "--json", "--ansible-vars",
         "--out", str(out)],
        cwd=_REPO_ROOT, env={**os.environ, "PYTHONPATH": str(_REGISTRY_SCRIPTS)},
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    keys = set(json.loads(out.read_text(encoding="utf-8")))
    role_inputs = set(yaml.safe_load(_SDN_DEFAULTS.read_text(encoding="utf-8")))
    assert keys, "the --ansible-vars payload must not be empty"
    assert keys <= role_inputs, f"keys not read by sdn_gateway: {sorted(keys - role_inputs)}"
