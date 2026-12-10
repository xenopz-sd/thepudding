#!/usr/bin/env python3
"""Local mode, before the apply playbook: prerequisites, workstation route, registration, missing services (consumer-local-mode).

:func:`prepare` runs under the apply lock, in this order (design section 2):

1. **Prerequisites** (``platform-foundation``): present when ``PROXMOX_API_TOKEN`` is set and the cluster lists VNet ``p20``. Missing
   without ``--install-missing``: exit 4. With it: ``platform-bootstrap.yml`` with ``bootstrap_scope=all``, the PVE identity only when
   the token is absent (minted over root SSH; an existing token of that id is rotated), and the one ``10.0.0.0/16`` workstation route (``platform_devmachine_route_scope=platform_range``, D-1).
2. **Workstation route** to VLAN 20: checked as every installer's preflight does (``route_check``). Missing: the devmachine bucket adds
   it when sudo works without a password or a terminal can ask; otherwise exit 2 ``workstation_route_missing`` with the command.
3. **Registration** in the working tree and the VLAN collision check (``consumer_local``), then the route to the project VLAN.
4. **Other missing services** with ``--install-missing``: ``consumer_local.install_plan`` in the proven order, recomputed after each
   install, SVC-08's re-runs, the commands from ``consumer_closure.install_command`` (the one place commands live). Without the flag
   the apply playbook reports them (exit 4), as in v0.19.0.

Each install has a time limit; on expiry its process group gets SIGTERM, never SIGKILL. A failure stops the run (exit 5) and the same
command resumes it: installed services are skipped by their evidence. No secret is put on an argv or in the result.
"""
from __future__ import annotations
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import cluster_env
import consumer_closure as cc
import consumer_local as cl
import proxmox_read as pr
import route_check

__all__ = ["InstallStop", "prepare", "default_installer", "default_route_probe", "default_sudo_ok", "DEFAULT_INSTALL_TIMEOUT"]
DEFAULT_INSTALL_TIMEOUT = 45 * 60.0
PLATFORM_RANGE = "10.0.0.0/16"
# installer(argv, env, pass_fds, cwd, timeout, interactive) -> (return code or None, timed_out)
Installer = Callable[[Sequence[str], Mapping[str, str], Sequence[int], Path, float, bool], tuple[int | None, bool]]


class InstallStop(Exception):
    """The run stops before the apply playbook. ``installs`` are the installs made so far; ``command`` the remedy command, if any."""

    def __init__(self, code: str, message: str, exit_code: int, *, installs: list[dict[str, Any]], command: str | None = None,
                 description: str = "", retryable: bool = False, **context: Any):
        super().__init__(message)
        self.code, self.exit_code, self.installs, self.command = code, exit_code, installs, command
        self.description, self.retryable = description or message, retryable
        self.context = {k: str(v)[:200] for k, v in context.items()}


def default_installer(argv: Sequence[str], env: Mapping[str, str], pass_fds: Sequence[int], cwd: Path, timeout: float,
                      interactive: bool) -> tuple[int | None, bool]:
    """Run one install playbook. Its output goes to stderr (stdout carries only the result). ``interactive`` keeps the terminal so
    Ansible can ask for the sudo password once; otherwise the playbook runs in its own process group."""
    proc = subprocess.Popen(list(argv), env=dict(env), cwd=cwd, pass_fds=tuple(pass_fds), start_new_session=not interactive,  # noqa: S603
                            stdout=sys.stderr.fileno())
    try:
        return proc.wait(timeout=timeout), False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM) if not interactive else proc.terminate()
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            pass  # never SIGKILL (AP-EXIT-04): the playbook's own handlers clean up
        return None, True


def default_route_probe(env: Mapping[str, str], vlan: int) -> tuple[bool, str]:
    lan = route_check.proxmox_lan_ip(dict(env))
    if not lan:
        return False, "cannot determine the Proxmox host LAN address: set PROXMOX_HOST_LAN_IP in the cluster env file"
    return route_check.evaluate(route_check.route_get(route_check.gateway_address(vlan)), vlan, lan)


def default_sudo_ok() -> bool:
    return subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False).returncode == 0  # noqa: S603, S607


def _argv(command: str) -> list[str]:
    parts = shlex.split(command)
    return [os.path.expanduser(parts[0]), *parts[1:]]


def _foundation_command(graph: Mapping[str, Any], cluster_env_rel: str, *, mint_identity: bool, apply_route: bool,
                        ask_become: bool) -> str:
    """The graph's prerequisites command, adapted to local mode: all buckets (the workstation route included), the PVE identity only
    when the API token is absent, and the one platform-range route."""
    words = cc.install_command(graph, cl.FOUNDATION, cluster_env_rel).split(" -e ")
    words = [w for w in words if not w.startswith("bootstrap_scope=") and not w.startswith("bootstrap_pve_identity=")]
    extra = ["bootstrap_scope=all", "platform_devmachine_route_scope=platform_range"]
    # No token in this clone's file: mint one, and rotate a token of that id that another clone holds (QS-ID-02, local mode only).
    extra += ["bootstrap_pve_identity=true", "bootstrap_pve_token_force=true"] if mint_identity else []
    extra += ["devmachine_apply=true"] if apply_route else []
    command = " -e ".join(words + extra)
    return command + (" --ask-become-pass" if ask_become else "")


def _route_command(graph: Mapping[str, Any], cluster_env_rel: str, ask_become: bool) -> str:
    words = cc.install_command(graph, cl.FOUNDATION, cluster_env_rel).split(" -e ")[:2]
    command = " -e ".join(words + ["bootstrap_scope=devmachine", "devmachine_apply=true", "platform_devmachine_route_scope=platform_range"])
    return command + (" --ask-become-pass" if ask_become else "")


def prepare(*, repo_root: Path, effective: Mapping[str, Any], cluster_env_path: Path, cluster_env_rel: str, environment: str,
            install_missing: bool, retry: str, environ: Mapping[str, str], pass_fds: Sequence[int],
            proxmox: Callable[[Mapping[str, str]], Any] = pr.ProxmoxRead, installer: Installer = default_installer,
            route_probe: Callable[[Mapping[str, str], int], tuple[bool, str]] = default_route_probe,
            sudo_ok: Callable[[], bool] = default_sudo_ok, interactive: bool | None = None,
            timeout: float = DEFAULT_INSTALL_TIMEOUT, today=None, log=None) -> dict[str, Any]:
    """Steps 1 to 4 of the module docstring. Returns ``{"registration": ..., "installs": [...]}``; raises :class:`InstallStop` or
    ``consumer_local.LocalError``."""
    log = log or sys.stderr
    graph = cc.load_graph()
    installs: list[dict[str, Any]] = []
    install_env = {k: v for k, v in environ.items() if k != "OPENBAO_ADMIN_TOKEN"}  # a stale export would shadow the file
    interactive = sys.stdin.isatty() if interactive is None else interactive
    retry_install = f"{retry} --install-missing"

    def run(service: str, command: str, ask: bool) -> None:
        print(f"INSTALL {service}: {command}", file=log, flush=True)
        started = time.monotonic()
        rc, timed_out = installer(_argv(command), install_env, pass_fds, repo_root, timeout, ask)
        record = {"service": service, "command": command, "seconds": int(time.monotonic() - started),
                  "outcome": "timed_out" if timed_out else ("succeeded" if rc == 0 else "failed")}
        installs.append(record)
        if record["outcome"] != "succeeded":
            reason = "install_timeout" if timed_out else "install_failed"
            raise InstallStop("run_failed", f"The install of {service} {'timed out' if timed_out else 'failed'}.", 5, installs=installs,
                              command=retry_install, retryable=True, reason=reason, service=service,
                              description=(f"The install command was: {command}. Fix the cause shown above, then run apply with "
                                           "--install-missing again; installed services are skipped.")[:300])

    def env_now() -> dict[str, str]:
        return cluster_env.load_env_file(str(cluster_env_path))

    def become() -> tuple[bool, bool]:
        """(can add the route, must ask for the password)."""
        if sudo_ok():
            return True, False
        return (True, True) if interactive else (False, False)

    # --- 1. prerequisites ---
    env = env_now()
    has_token = bool((env.get("PROXMOX_API_TOKEN") or "").strip())
    foundation = False
    if has_token:
        try:
            foundation = "p20" in proxmox(env).vnets()
        except pr.ProxmoxReadError as exc:
            raise cl.LocalError("platform_service_unreachable", f"The cluster cannot be read: {exc}.", 8, service="proxmox-api") from None
    if not foundation:
        command = _foundation_command(graph, cluster_env_rel, mint_identity=not has_token, apply_route=False, ask_become=False)
        if not install_missing:
            raise InstallStop("missing_platform_service", "The platform prerequisites are not installed.", 4, installs=installs,
                              command=retry_install, service=cl.FOUNDATION, required_by="database,workload",
                              description="Run apply with --install-missing to install them, or run: " + command)
        can_route, ask = become()
        run(cl.FOUNDATION, _foundation_command(graph, cluster_env_rel, mint_identity=not has_token, apply_route=can_route, ask_become=ask),
            ask)
        env = env_now()
        try:
            if "p20" not in proxmox(env).vnets():
                raise InstallStop("run_failed", "The prerequisites ran but VNet p20 is still absent.", 5, installs=installs,
                                  command=retry_install, retryable=True, reason="install_failed", service=cl.FOUNDATION)
        except pr.ProxmoxReadError as exc:
            raise cl.LocalError("platform_service_unreachable", f"The cluster cannot be read: {exc}.", 8, service="proxmox-api") from None

    # --- 2. the workstation route to VLAN 20 ---
    def ensure_route(vlan: int) -> None:
        ok, message = route_probe(env, vlan)
        if ok:
            return
        lan = route_check.proxmox_lan_ip(dict(env)) or "<proxmox-lan-ip>"
        can_route, ask = become()
        if install_missing and can_route and not any(i["service"] == "workstation-route" for i in installs):
            run("workstation-route", _route_command(graph, cluster_env_rel, ask), ask)
            ok, message = route_probe(env, vlan)
            if ok:
                return
        # Another route that claims the platform range (often a VPN) ties with the /16: the more specific /24 wins (route_check).
        overlap = "overlaps" in message
        command = f"sudo ip route add 10.0.{vlan}.0/24 via {lan}" if overlap else f"sudo ip route add {PLATFORM_RANGE} via {lan}"
        raise InstallStop("workstation_route_missing", f"This workstation does not reach VLAN {vlan} through the Proxmox host.", 2,
                          installs=installs, command=command, vlan_id=vlan,
                          description=(f"{message} Run the command once (it needs sudo), then run apply again.")[:300])

    ensure_route(20)

    # --- 3. registration, the collision check, the project route ---
    cluster = cl.read_cluster(proxmox(env))
    plan = cl.plan_registration(repo_root, effective, cluster, today=today)
    registration = cl.apply_registration(repo_root, plan)
    registration["paths"] = list(cl.paths_written(plan))
    if effective.get("database") is not None or (effective.get("workload") or {}).get("enabled") is True:
        ensure_route(plan.vlan_id)

    # --- 4. the other missing services ---
    if install_missing:
        done: set[str] = set()
        reruns: list[str] = []
        rerun_done: set[str] = set()
        for _ in range(4 * len(graph["nodes"])):
            present = cl.present_nodes(graph, repo_root, foundation_present=True) | done
            root_ca = (repo_root / ".pki" / "platform-root-ca.pem").exists()
            if reruns:
                node = reruns.pop(0)
                rerun_done.add(node)
            else:
                pending = [n for n in cl.install_plan(effective, graph, environment=environment, present=present, root_ca_present=root_ca)
                           if n not in done]
                if not pending:
                    break
                node = pending[0]
            command = cc.install_command(graph, node, cluster_env_rel, environment=environment, root_ca_present=root_ca,
                                         present=sorted(present))
            if "<" in command:
                raise InstallStop("missing_platform_service", f"{graph['nodes'][node]['title']} needs an operator value to install.", 4,
                                  installs=installs, command=command, service=node,
                                  description="Replace the <placeholder> in the command with the real value and run it, then run apply again.")
            run(node, command, False)
            done.add(node)
            for again in graph["nodes"][node].get("rerun_after_install") or []:
                if again in present and again != node and again not in rerun_done and again not in reruns:
                    reruns.append(again)
    return {"registration": registration, "installs": installs}


def preview(*, repo_root: Path, effective: Mapping[str, Any], cluster_env_path: Path, cluster_env_rel: str, environment: str,
            proxmox: Callable[[Mapping[str, str]], Any] = pr.ProxmoxRead, today=None) -> dict[str, Any]:
    """What ``apply --install-missing`` would do first, read-only (LM-PLAN-01): the registration and the installs, in order.

    The installs are the first pass of the plan: SVC-08's re-runs of services that are already installed are not listed. When the
    prerequisites are absent the cluster cannot be read, so the VLAN id is unknown (null). Raises ``consumer_local.LocalError`` for a
    decommissioned slug, an exhausted space or a VLAN in use, as apply would.
    """
    graph = cc.load_graph()
    env = cluster_env.load_env_file(str(cluster_env_path))
    has_token = bool((env.get("PROXMOX_API_TOKEN") or "").strip())
    cluster, foundation = None, False
    if has_token:
        reader = proxmox(env)
        try:
            vnets = reader.vnets()
            cluster = cl.Cluster(tuple(pr.project_vlans(vnets)), tuple(reader.guests()))
        except pr.ProxmoxReadError as exc:
            raise cl.LocalError("platform_service_unreachable", f"The cluster cannot be read: {exc}.", 8, service="proxmox-api") from None
        foundation = "p20" in vnets
    registration: dict[str, Any] = {"would_register": None, "vlan_id": None, "ledger_rows": None}
    if cluster is not None:
        plan = cl.plan_registration(repo_root, effective, cluster, today=today)
        registration = {"would_register": plan.new_row is not None, "vlan_id": plan.vlan_id, "ledger_rows": len(plan.ledger_rows)}
    else:
        registered = any(isinstance(r, dict) and r.get("slug") == effective.get("slug")
                         for r in (cl._registry(repo_root).get("projects") or []))
        registration["would_register"] = not registered
    present = cl.present_nodes(graph, repo_root, foundation_present=foundation)
    root_ca = (repo_root / ".pki" / "platform-root-ca.pem").exists()
    installs = []
    for node in cl.install_plan(effective, graph, environment=environment, present=present, root_ca_present=root_ca):
        if node == cl.FOUNDATION:
            command = _foundation_command(graph, cluster_env_rel, mint_identity=not has_token, apply_route=True, ask_become=False)
        else:
            command = cc.install_command(graph, node, cluster_env_rel, environment=environment, root_ca_present=root_ca,
                                         present=sorted(present | {n["service"] for n in installs}))
        installs.append({"service": node, "command": command})
        if node == "SVC-08":
            root_ca = True  # what the later commands will see
    return {"registration": registration, "installs": installs}


def absent_observation(effective: Mapping[str, Any], vlan_id: int | None) -> dict[str, Any]:
    """What the readers would report for a project that does not exist yet: every declared resource absent. ``plan`` uses it in
    local mode when apply would still register or install first, so the readers cannot run (LM-PLAN-01)."""
    buckets = {p: False for p in ((effective.get("object_storage") or {}).get("buckets") or [])}
    oidc = {a["name"]: False for a in ((effective.get("sso") or {}).get("app_registrations") or []) if isinstance(a, Mapping) and "name" in a}
    observed: dict[str, Any] = {"database": {"guest": False, "bridge": False}, "sso": {"org": False, "oidc": oidc},
                                "secrets": {"policy": False, "approle": False}, "object_storage": {"s3_bridge": False, "buckets": buckets},
                                "workload": {"guest": False}, "expose": {"route": False, "probe_status": -1}}
    if vlan_id is not None:
        observed["vlan_id"] = vlan_id
    return observed
