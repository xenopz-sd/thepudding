#!/usr/bin/env python3
"""Local mode, before the apply playbook: prerequisites, workstation route, registration, missing services (consumer-local-mode).

:func:`prepare` runs under the apply lock, in this order (design section 2):
0. **Workstation preflight** with ``--install-missing`` (:func:`workstation_preflight`, read-only): when the route is missing and
   neither NetworkManager nor the helper can add it, or the run takes the DNS step and this workstation cannot (systemd-resolved,
   the helper, the forwarder installed and running), apply stops with exit 2 ``workstation_route_missing`` or
   ``workstation_dns_missing`` (``context.step: preflight``) and the one-time setup as the command, before anything is installed.
   ``plan`` in local mode reports the same as warnings.

1. **Prerequisites** (``platform-foundation``): present when ``PROXMOX_API_TOKEN`` is set and the cluster lists VNet ``p20``. Missing
   without ``--install-missing``: exit 4. With it: ``platform-bootstrap.yml`` with ``bootstrap_scope=all``, the PVE identity only when
   the token is absent (minted over root SSH; an existing token of that id is rotated). Before it, with ``--install-missing``, the
   workstation's SSH pin (``workstation_network``, no sudo).
2. **Workstation route** to VLAN 20: checked as every installer's preflight does (``route_check``). Missing: with
   ``--install-missing`` ``workstation_network`` adds the one ``10.<N>.0.0/16`` route through NetworkManager or the root-owned helper;
   otherwise exit 2 ``workstation_route_missing`` with the one step (``workstation_route_not_applied`` when NetworkManager took the
   route but did not apply it within 30 s, with the cause and the diagnosis commands) (the one-time workstation setup, or ``--install-missing``). Never a
   password prompt (workstation-networking AC-6).
3. **Registration** in the working tree and the VLAN collision check (``consumer_local``), then the route to the project VLAN.
4. **Other missing services** with ``--install-missing``: ``consumer_local.install_plan`` in the proven order, recomputed after each
   install, SVC-08's re-runs, the commands from ``consumer_closure.install_command`` (the one place commands live). Without the flag
   the apply playbook reports them (exit 4), as in v0.19.0.

Each install has a time limit; on expiry its process group gets SIGTERM, never SIGKILL. A failure stops the run (exit 5) and the same
command resumes it: installed services are skipped by their evidence. No secret is put on an argv or in the result.
"""
from __future__ import annotations
import json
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
import service_adopt as sa
import workstation_network as wn

__all__ = ["InstallStop", "prepare", "default_installer", "default_route_probe", "DEFAULT_INSTALL_TIMEOUT"]
DEFAULT_INSTALL_TIMEOUT = 45 * 60.0


def platform_range(platform_index: int) -> str:
    """The platform's address block ``10.<N>.0.0/16``: the one workstation route (platform-address-plan R12)."""
    return route_check.derivation.platform_block(platform_index)


def route_remedy(vlan: int, lan: str, overlap: bool, platform_index: int) -> str:
    """The one command that adds the missing workstation route: the platform's /16, or the VLAN's /24 when another route overlaps the block."""
    target = route_check.derivation.subnet_cidr(vlan, platform_index) if overlap else platform_range(platform_index)
    return f"sudo ip route add {target} via {lan}"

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
    Ansible can ask for the sudo password once; otherwise the playbook runs in its own process group with stdin from ``/dev/null``, so
    nothing it might ask (a password, a host key, a passphrase) can block (fix-launcher-no-sudo-prompt R4)."""
    proc = subprocess.Popen(list(argv), env=dict(env), cwd=cwd, pass_fds=tuple(pass_fds), start_new_session=not interactive,  # noqa: S603
                            stdout=sys.stderr.fileno(), **({} if interactive else {"stdin": subprocess.DEVNULL}))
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


def route_target(env: Mapping[str, str], vlan: int) -> str:
    """The address whose route the probe checks: the VLAN's gateway ``10.<N>.<vlan>.1``."""
    return f"10.{cluster_env.resolve_platform_index(dict(env))}.{vlan}.1"
def default_route_probe(env: Mapping[str, str], vlan: int) -> tuple[bool, str]:
    lan = route_check.proxmox_lan_ip(dict(env))
    if not lan:
        return False, "cannot determine the Proxmox host LAN address: set PROXMOX_HOST_LAN_IP in the cluster env file"
    index = cluster_env.resolve_platform_index(dict(env))
    return route_check.check(vlan, lan, index)


REACH_PORT = 22
REACH_ATTEMPTS, REACH_TIMEOUT, REACH_PAUSE = 3, 5.0, 3.0


def reach_target(env: Mapping[str, str]) -> str:
    """The first guest of a platform, SVC-07's primary ``10.<N>.20.10``: the address PLATFORM_ROUTE_MODE=external is checked on."""
    return f"10.{cluster_env.resolve_platform_index(dict(env))}.20.10"


def default_reach_probe(host: str, port: int, *, attempts: int = REACH_ATTEMPTS, timeout: float = REACH_TIMEOUT,
                        pause: float = REACH_PAUSE, connect=None, sleep=time.sleep) -> tuple[bool, str]:
    """A TCP connect to ``host:port`` (read-only; nothing is sent), up to ``attempts`` times. ``(True, "")`` on the first connect,
    else ``(False, <the last error>)``."""
    import socket
    connect = connect or socket.create_connection
    detail = ""
    for attempt in range(attempts):
        try:
            connect((host, port), timeout).close()
            return True, ""
        except OSError as exc:
            detail = (exc.strerror or type(exc).__name__ if not isinstance(exc, TimeoutError) else "timed out") or str(exc)
        if attempt + 1 < attempts:
            sleep(pause)
    return False, str(detail)[:120]


DNS_UNRESOLVED_HINT = "route the platform domain to the platform DNS through your VPN or router"


def dns_expected_address(platform_index: int) -> str:
    """The address ``auth.<PLATFORM_DOMAIN>`` must resolve to: the platform's ingress (Traefik), ``10.<N>.20.12``."""
    return f"10.{platform_index}.20.12"


def dns_diagnosis(domain: str) -> str:
    """Read-only commands that show how this workstation resolves the platform name (PLATFORM_DNS_MODE=external)."""
    return f"getent ahostsv4 auth.{domain}; resolvectl query auth.{domain}"


def dns_unresolved_description(domain: str, platform_index: int) -> str:
    return (f"PLATFORM_DNS_MODE=external: {DNS_UNRESOLVED_HINT} (10.{platform_index}.20.25) so that auth.{domain} resolves to "
            f"{dns_expected_address(platform_index)}, then run apply again. Diagnosis: the command.")[:300]


def default_resolve_probe(name: str) -> list[str]:
    """The IPv4 addresses the workstation's normal resolver gives ``name`` (``socket.getaddrinfo``; read-only). ``[]`` when it does
    not resolve."""
    import socket
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(name, None, family=socket.AF_INET, type=socket.SOCK_STREAM)})
    except OSError:  # socket.gaierror is an OSError
        return []


def _argv(command: str) -> list[str]:
    parts = shlex.split(command)
    return [os.path.expanduser(parts[0]), *parts[1:]]


def _foundation_command(graph: Mapping[str, Any], cluster_env_rel: str, *, mint_identity: bool) -> str:
    """The graph's prerequisites command, adapted to local mode: all buckets, the PVE identity only when the API token is absent. The
    workstation's route and SSH pin are not part of it: ``workstation_network`` adds them (workstation-networking; the
    ``platform_devmachine`` role only prints them)."""
    words = cc.install_command(graph, cl.FOUNDATION, cluster_env_rel).split(" -e ")
    words = [w for w in words if not w.startswith("bootstrap_scope=") and not w.startswith("bootstrap_pve_identity=")]
    extra = ["bootstrap_scope=all", "platform_devmachine_route_scope=platform_range"]
    # No token in this clone's file: mint one, and rotate a token of that id that another clone holds (QS-ID-02, local mode only).
    extra += ["bootstrap_pve_identity=true", "bootstrap_pve_token_force=true"] if mint_identity else []
    return " -e ".join(words + extra)


def dns_step_expected(effective: Mapping[str, Any], graph: Mapping[str, Any], environment: str, repo_root: Path) -> bool:
    """Whether apply --install-missing takes the workstation DNS step for this manifest: SVC-10 is in its install plan (an
    ``expose`` or ``sso`` block), installed now or by this run."""
    root_ca = (repo_root / ".pki" / "platform-root-ca.pem").exists()
    return "SVC-10" in cl.install_plan(effective, graph, environment=environment, present=set(), root_ca_present=root_ca)
def workstation_preflight(workstation: Any, env: Mapping[str, str], *, dns_needed: bool,
                          route_probe: Callable[[Mapping[str, str], int], tuple[bool, str]] = default_route_probe) -> list[dict[str, Any]]:
    """Read-only, before any install: the workstation steps apply would stop on later. A route it cannot add (neither
    NetworkManager nor the helper) and, when the run takes the DNS step, DNS it cannot set up (systemd-resolved, the helper, the
    forwarder installed and running). Each problem carries the code apply stops with (``workstation_route_missing``,
    ``workstation_dns_missing``), a message, the remedy command (the one-time setup, or None) and its context
    (``step: preflight``). No Proxmox host address in the env file: no problem here, the route step reports it."""
    problems: list[dict[str, Any]] = []
    try:
        ok, message = route_probe(env, 20)
        if not ok:
            plan = workstation.route_preflight(env, 20, "overlaps" in message)
            if plan["path"] == "announced":
                problems.append({
                    "code": "workstation_route_missing",
                    "message": f"This workstation cannot add the platform route {plan['target']} itself: {plan['reason']}."[:300],
                    "command": plan["command"],
                    "description": (f"{message.rstrip('.')}. Run the one-time workstation setup (it needs your sudo password, once), "
                                    "then run apply again. Nothing was installed.")[:300],
                    "context": {"step": "preflight", "workstation_steps": "route: announced", "vlan_id": "20"}})
        if dns_needed and cluster_env.resolve_dns_mode(dict(env)) != "external":  # external: no workstation DNS step, no setup needed
            dns = workstation.dns_preflight(env)
            if dns["path"] == "announced":
                domain = cluster_env.resolve_platform_domain(dict(env))
                problems.append({
                    "code": "workstation_dns_missing",
                    "message": f"This workstation cannot resolve {domain} through the platform's DNS: {dns['reason']}."[:300],
                    "command": dns.get("command"),
                    "description": (("Run the one-time workstation setup (it needs your sudo password, once), then run apply again. "
                                     "Nothing was installed.") if dns.get("command") else
                                    ("The platform DNS needs systemd-resolved as this workstation's resolver; the setup cannot change "
                                     "that. Nothing was installed.")),
                    "context": {"step": "preflight", "workstation_steps": "dns"}})
    except ValueError:  # no Proxmox host address or platform domain: the later steps report it
        pass
    return problems
def prepare(**kwargs: Any) -> dict[str, Any]:
    """Steps 1 to 4 of the module docstring. Returns ``{"registration": ..., "installs": [...]}``; raises :class:`InstallStop` or
    ``consumer_local.LocalError``. Either exception carries ``installs`` (the installs that ran) and ``registration`` (the local
    registration written, or ``None``), so the result reports what changed before the stop."""
    installs: list[dict[str, Any]] = []
    state: dict[str, Any] = {"registration": None}
    try:
        return _prepare(installs=installs, state=state, **kwargs)
    except (cl.LocalError, InstallStop) as exc:
        exc.installs = installs  # type: ignore[attr-defined]
        exc.registration = state["registration"]  # type: ignore[attr-defined]
        raise


def _prepare(*, installs: list[dict[str, Any]], state: dict[str, Any], repo_root: Path, effective: Mapping[str, Any],
             cluster_env_path: Path, cluster_env_rel: str, environment: str, install_missing: bool, retry: str,
             environ: Mapping[str, str], pass_fds: Sequence[int], proxmox: Callable[[Mapping[str, str]], Any] = pr.ProxmoxRead,
             installer: Installer = default_installer,
             route_probe: Callable[[Mapping[str, str], int], tuple[bool, str]] = default_route_probe,
             workstation: Any = None, timeout: float = DEFAULT_INSTALL_TIMEOUT, today=None, log=None,
             reach_probe: Callable[[str, int], tuple[bool, str]] = default_reach_probe,
             resolve_probe: Callable[[str], list[str]] = default_resolve_probe) -> dict[str, Any]:
    log = log or sys.stderr
    graph = cc.load_graph()
    install_env = {k: v for k, v in environ.items() if k != "OPENBAO_ADMIN_TOKEN"}  # a stale export would shadow the file
    retry_install = f"{retry} --install-missing"
    workstation = workstation if workstation is not None else wn.Workstation()

    def run(service: str, command: str, ask: bool, rerun_after: str | None = None) -> None:
        print(f"INSTALL {service}{f' (re-run after {rerun_after})' if rerun_after else ''}: {command}", file=log, flush=True)
        evidence = (graph["nodes"].get(service) or {}).get("evidence") or {}
        if evidence.get("type") == "file":  # the start marker: an unfinished install of this clone is resumed, never adopted
            marker = repo_root / sa.started_marker(evidence["path"])
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(json.dumps({"service": service, "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n",
                              encoding="utf-8")
        started = time.monotonic()
        rc, timed_out = installer(_argv(command), install_env, pass_fds, repo_root, timeout, ask)
        record = {"service": service, "command": command, "seconds": int(time.monotonic() - started),
                  "outcome": "timed_out" if timed_out else ("succeeded" if rc == 0 else "failed")}
        if rerun_after:  # the graph's rerun_after_install: an installed service run again once, not a second install
            record["rerun_after"] = rerun_after
        installs.append(record)
        if record["outcome"] != "succeeded":
            reason = "install_timeout" if timed_out else "install_failed"
            raise InstallStop("run_failed", f"The install of {service} {'timed out' if timed_out else 'failed'}.", 5, installs=installs,
                              command=retry_install, retryable=True, reason=reason, service=service,
                              description=("Fix the cause shown above, then run apply with --install-missing again: installed "
                                           f"services are skipped, a partly installed one ({service}) is finished on its existing "
                                           f"guests. The install command was: {command}")[:300])

    def env_now() -> dict[str, str]:
        return cluster_env.load_env_file(str(cluster_env_path))

    env = env_now()
    # --- preflight: the workstation steps this run would stop on, before anything is installed or written ---
    if install_missing:
        problems = workstation_preflight(workstation, env, route_probe=route_probe,
                                         dns_needed=dns_step_expected(effective, graph, environment, repo_root))
        if problems:
            first = problems[0]
            raise InstallStop(first["code"], first["message"], 2, installs=installs, command=first["command"],
                              description=first["description"], **first["context"])
    # --- 0. the workstation's SSH pin: no sudo, before anything connects to the host or a guest (workstation-networking R8) ---
    if install_missing:
        try:
            workstation.ensure_pin(env)
        except ValueError:  # no Proxmox host address: the route step below reports it
            pass

    # --- 1. prerequisites ---
    has_token = bool((env.get("PROXMOX_API_TOKEN") or "").strip())
    foundation = False
    if has_token:
        try:
            foundation = "p20" in proxmox(env).vnets()
        except pr.ProxmoxReadError as exc:
            raise cl.LocalError("platform_service_unreachable", f"The cluster cannot be read: {exc}.", 8, service="proxmox-api") from None
    if not foundation:
        command = _foundation_command(graph, cluster_env_rel, mint_identity=not has_token)
        if not install_missing:
            raise InstallStop("missing_platform_service", "The platform prerequisites are not installed.", 4, installs=installs,
                              command=retry_install, service=cl.FOUNDATION, required_by="database,workload",
                              description="Run apply with --install-missing to install them, or run: " + command)
        run(cl.FOUNDATION, _foundation_command(graph, cluster_env_rel, mint_identity=not has_token), False)
        env = env_now()
        try:
            if "p20" not in proxmox(env).vnets():
                raise InstallStop("run_failed", "The prerequisites ran but VNet p20 is still absent.", 5, installs=installs,
                                  command=retry_install, retryable=True, reason="install_failed", service=cl.FOUNDATION)
        except pr.ProxmoxReadError as exc:
            raise cl.LocalError("platform_service_unreachable", f"The cluster cannot be read: {exc}.", 8, service="proxmox-api") from None

    # --- 2. the workstation route to VLAN 20 (workstation_network: NetworkManager, else the helper, else the one setup step) ---
    route_mode = cluster_env.resolve_route_mode(dict(env))
    def ensure_route(vlan: int) -> None:
        if route_mode == "external":  # managed outside thepudding: add nothing, stop on nothing; ensure_reachable checks it
            try:
                workstation.ensure_route(env, vlan, False)  # records the `external` route report, changes nothing
            except ValueError:
                pass
            return
        ok, message = route_probe(env, vlan)
        if ok:
            return
        # route_check names an overlap only for a genuine one (a covering route other than the default and the Proxmox host's, often
        # a VPN); that route ties with or beats the /16, so the more specific /24 is needed. Otherwise the platform's /16 is missing.
        overlap = "overlaps" in message
        try:
            plan = workstation.ensure_route(env, vlan, overlap) if install_missing else workstation.route_plan(env, vlan, overlap)
        except ValueError as exc:  # no Proxmox host address in the env file
            raise InstallStop("workstation_route_missing", f"This workstation does not reach VLAN {vlan} through the Proxmox host.", 2,
                              installs=installs, command=None, vlan_id=vlan, description=str(exc)[:300]) from None
        if install_missing and plan.get("changed") and plan.get("applied") is False:  # NM took the route but did not apply it in time
            raise InstallStop("workstation_route_not_applied", f"NetworkManager has not applied this workstation's route to VLAN {vlan}.", 2,
                              installs=installs, command=plan.get("diagnosis"), vlan_id=vlan, workstation_steps=f"route: {plan['path']}",
                              retryable=True,
                              description=(f"{plan.get('reason', '').rstrip('.')}. Run the diagnosis commands, then apply again; the "
                                           "route stays in the profile.")[:300])
        if install_missing and plan.get("changed"):
            ok, message = route_probe(env, vlan)
            if ok:
                return
        if plan["path"] == "announced":
            command, why = plan["command"], (f"{message} The workstation cannot add the route itself: {plan['reason']}. Run the one-time "
                                             "workstation setup (it needs your sudo password, once), then run apply again.")
        elif not install_missing:
            command, why = retry_install, f"{message} apply --install-missing adds it ({plan['path']}: {plan['reason']})."
        elif plan["path"] in ("nm", "helper"):  # added and applied, yet the probe still fails: another route wins; the setup cannot help
            command = plan.get("diagnosis") or (f"ip route show {plan['target']}; ip route get {route_target(env, vlan)}; ip -j route show")
            why = (f"{message} The route {plan['target']} was added ({plan['path']}) and is in the table, but another route still wins "
                   "(a more specific one, often a VPN, or a lower metric). Run the diagnosis commands.")
        else:
            command, why = plan.get("command") or wn.setup_command(), f"{message} The route was added ({plan['path']}) but is not used yet."
        raise InstallStop("workstation_route_missing", f"This workstation does not reach VLAN {vlan} through the Proxmox host.", 2,
                          installs=installs, command=command, vlan_id=vlan, workstation_steps=f"route: {plan['path']}",
                          description=why[:300])

    ensure_route(20)
    # PLATFORM_ROUTE_MODE=external: once the platform's first guest (SVC-07's primary) is up, a TCP connect to its SSH port proves
    # the route managed outside thepudding carries the platform; before that there is nothing to reach.
    reach = {"checked": False}
    def ensure_reachable() -> None:
        if route_mode != "external" or reach["checked"]:
            return
        reach["checked"] = True
        host = reach_target(env_now())
        ok, detail = reach_probe(host, REACH_PORT)
        if ok:
            return
        block = f"10.{cluster_env.resolve_platform_index(dict(env))}.0.0/16"
        raise InstallStop(
            "workstation_route_unreachable", f"This workstation does not reach the platform: {host}:{REACH_PORT} does not answer ({detail}).",
            2, installs=installs, command=f"ip route get {host}; timeout 5 bash -c '</dev/tcp/{host}/{REACH_PORT}' && echo open",
            retryable=True, vlan_id=20, workstation_steps="route: external", reason=detail or "no answer",
            description=(f"PLATFORM_ROUTE_MODE=external: the route to {block} is managed outside thepudding. Route {block} through "
                         "your VPN or router to the Proxmox host (for example the VPN's allowed IPs, or a static route on the "
                         f"router) and allow SSH from this workstation, then run apply again. Diagnosis: the command.")[:300])
    if "SVC-07" in cl.present_nodes(graph, repo_root, foundation_present=True):
        ensure_reachable()

    # --- 3. registration, the collision check, the project route ---
    cluster = cl.read_cluster(proxmox(env))
    plan = cl.plan_registration(repo_root, effective, cluster, today=today)
    registration = cl.apply_registration(repo_root, plan)
    registration["paths"] = list(cl.paths_written(plan))
    state["registration"] = registration
    if effective.get("database") is not None or (effective.get("workload") or {}).get("enabled") is True:
        ensure_route(plan.vlan_id)

    # --- 4. the other missing services ---
    if install_missing:
        done: set[str] = set()
        reruns: list[str] = []
        rerun_done: set[str] = set()
        trigger: dict[str, str] = {}  # re-run node -> the node whose install asked for it
        for _ in range(4 * len(graph["nodes"])):
            present = cl.present_nodes(graph, repo_root, foundation_present=True) | done
            root_ca = (repo_root / ".pki" / "platform-root-ca.pem").exists()
            rerun_after = None
            if reruns:
                node = reruns.pop(0)
                rerun_done.add(node)
                rerun_after = trigger[node]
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
            run(node, command, False, rerun_after)
            done.add(node)
            if node == "SVC-07":
                ensure_reachable()
            for again in graph["nodes"][node].get("rerun_after_install") or []:
                if again in present and again != node and again not in rerun_done and again not in reruns:
                    reruns.append(again)
                    trigger[again] = node

    # --- 5. the workstation's DNS for this platform, once its SVC-10 serves it (workstation-networking R11 to R15) ---
    # PLATFORM_DNS_MODE=external: no workstation DNS files and no one-time setup; once SVC-10 answers, the platform name must resolve
    # through the workstation's normal resolver (checked also without --install-missing, it changes nothing).
    if install_missing or cluster_env.resolve_dns_mode(dict(env_now())) == "external":
        root_ca = (repo_root / ".pki" / "platform-root-ca.pem").exists()
        needed = cl.install_plan(effective, graph, environment=environment, present=set(), root_ca_present=root_ca)
        if "SVC-10" in needed and "SVC-10" in cl.present_nodes(graph, repo_root, foundation_present=True):
            env = env_now()
            dns = workstation.ensure_dns(env)
            if dns["path"] == "external":
                domain = cluster_env.resolve_platform_domain(dict(env))
                index = cluster_env.resolve_platform_index(dict(env))
                name, expected = f"auth.{domain}", dns_expected_address(index)
                got = resolve_probe(name)
                if expected not in got:
                    seen = ("resolves to " + ", ".join(got)[:60]) if got else "does not resolve"
                    raise InstallStop("workstation_dns_unresolved", f"This workstation {seen}: {name} must resolve to {expected}.", 2,
                                      installs=installs, command=dns_diagnosis(domain), retryable=True, workstation_steps="dns: external",
                                      check=name, description=dns_unresolved_description(domain, index))
            elif dns["path"] == "announced":
                domain = cluster_env.resolve_platform_domain(dict(env))
                raise InstallStop("workstation_dns_missing", f"This workstation does not resolve {domain} through the platform's DNS yet.",
                                  2, installs=installs, command=dns.get("command"), workstation_steps="dns",
                                  description=(f"{dns['reason']}. " + ("Run the one-time workstation setup (it needs your sudo password, "
                                               "once), then run apply again." if dns.get("command") else
                                               "Point this workstation's resolver at the platform's DNS server by hand "
                                               "(SVC-10 runbook A.5)."))[:300])
    return {"registration": registration, "installs": installs}


def preview(*, repo_root: Path, effective: Mapping[str, Any], cluster_env_path: Path, cluster_env_rel: str, environment: str,
            proxmox: Callable[[Mapping[str, str]], Any] = pr.ProxmoxRead, today=None,
            assume_present: Iterable[str] = ()) -> dict[str, Any]:
    """What ``apply --install-missing`` would do first, read-only (LM-PLAN-01): the registration and the installs, in order.

    ``assume_present``: services apply never installs in this run although they have no completion marker (the adoption preview's
    adopt and unadoptable decisions: apply adopts them or stops on them).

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
    present = cl.present_nodes(graph, repo_root, foundation_present=foundation) | set(assume_present)
    root_ca = (repo_root / ".pki" / "platform-root-ca.pem").exists()
    installs = []
    for node in cl.install_plan(effective, graph, environment=environment, present=present, root_ca_present=root_ca):
        if node == cl.FOUNDATION:
            command = _foundation_command(graph, cluster_env_rel, mint_identity=not has_token)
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
