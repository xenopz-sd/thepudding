#!/usr/bin/env python3
"""The consumer apply entry point (manifest-apply-entrypoint AP-ENT-01 to AP-ENT-04, AP-IN, AP-EXIT, AP-RES, AP-LOCK).

    ~/venv/devinfra/bin/python scripts/installer/consumer_apply.py apply --manifest infra/projects/<slug>/consumer-manifest.yml \\
        --cluster-env cluster.dev.env [--format text|json] [--lock-timeout SECONDS]

A thin launcher (AP-ENT-02). It parses arguments, runs the offline validator, takes and releases the lock, starts the ONE orchestrator
playbook with a fixed argument list, reads the facts file the playbook wrote, prints the result and returns the exit code. It does not
sequence provisioning, probe a platform service or mutate anything itself. The one thing it writes is the handoff file of a run that
stopped before the playbook could (exit 4 and 8), through the same builder and writer as the playbook (HO-FILE-03).

``apply``, ``plan``, ``status``, ``register`` and ``refresh-credential`` exist (AP-ENT-01). ``plan`` and ``status`` never
take the lock and never write (``applied: false``); ``status --update-handoff`` takes the lock and rewrites only the ``expose`` status.

No token is passed on any argv (AT-SEC03): the playbook argv holds the PATH of the cluster env file and no value from it.
"""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import yaml
import cluster_env
import consumer_apply_lock as lock_mod
import consumer_apply_result as res
import consumer_closure as cc
import consumer_handoff as ch
import consumer_handoff_facts as chf
import consumer_install as ci
import workstation_network as wn
import consumer_local as cl
import consumer_manifest as cm
import consumer_manifest_location as mloc
import consumer_plan as cp
import consumer_policy
import consumer_register as creg
import address_plan_check as apc
import service_adopt as sa
import platform_isolation as pisol
import proxmox_read as pr
__all__ = ["main", "run_apply", "run_read", "run_register", "run_refresh", "playbook_argv", "REPO_ROOT"]  # deploy: consumer_deploy.py
REPO_ROOT = Path(__file__).resolve().parents[2]
PLAYBOOK = "ansible/playbooks/project-consumer-bootstrap.yml"
INVENTORY = "ansible/inventory/localhost.yml"
STATE_DIR = REPO_ROOT / ".apply-state"
DEFAULT_LOCK_TIMEOUT = 900.0
Runner = Callable[[Sequence[str], Mapping[str, str], Sequence[int], Path], int]


def venv_python() -> str:
    return str(Path.home() / "venv" / "devinfra" / "bin" / "python")


class _Where:
    """Where the manifest is and how commands name it (agent-skill AS-MAN-01, 04, 05).

    ``playbook_manifest`` and ``cluster_env_arg`` are what the playbook receives (paths inside the clone, or absolute); ``cmd_manifest``,
    ``cmd_env`` and ``launch`` are what a command in the result names (relative inside the clone, absolute with ``~`` for an external one).
    """

    def __init__(self, manifest: Path, cluster_env_path: Path, repo_root: Path, slug: str):
        self.loc = mloc.locate(manifest, repo_root, slug)
        try:
            env_rel = str(cluster_env_path.relative_to(repo_root.resolve()))
        except ValueError:
            env_rel = str(cluster_env_path)
        self.playbook_manifest = self.loc.clone_rel
        if not self.loc.external:
            self.cluster_env_arg, self.cmd_manifest, self.cmd_env, self.launch = env_rel, self.loc.clone_rel, env_rel, res.LAUNCHER
            return
        self.cmd_env = mloc.display(cluster_env_path)
        if not mloc.SAFE_PATH.match(self.cmd_env):
            raise mloc.LocationError("manifest_path_unsupported",
                                     "The cluster env path may hold only letters, digits and _ . / - (AS-MAN-02a).", {"reason": "cluster_env"})
        # The playbooks and installs join cluster_env_file onto the clone, so they get the v0.19.0 form (relative inside the clone);
        # only the commands shown to the user name absolute paths (found live at A7).
        self.cluster_env_arg, self.cmd_manifest, self.launch = env_rel, mloc.display(self.loc.source), mloc.launcher(repo_root, True)

    def retry(self, action: str = "apply") -> str:
        return res.retry_command(self.cmd_manifest, self.cmd_env, self.launch, action)

    def register(self) -> str:
        return res.register_command(self.cmd_manifest, self.cmd_env, self.launch)


def _copy_handoff(location: "mloc.Location", repo_root: Path) -> bool:
    try:
        return mloc.copy_handoff(location, repo_root)
    except OSError:
        return False


def _registered(repo_root: Path, slug: str) -> bool:
    """Whether the clone's registry lists the slug (any status). GitLab mode, external manifest: no clone copy for an absent slug."""
    try:
        rows = (yaml.safe_load((repo_root / "infra/platform-foundation/projects.yaml").read_text(encoding="utf-8")) or {}).get("projects") or []
    except (OSError, yaml.YAMLError):
        return False
    return any(isinstance(r, dict) and r.get("slug") == slug for r in rows)


def playbook_argv(slug: str, manifest_rel: str, cluster_env: str, facts_out: str, retry: str, action: str = "apply",
                  observed_out: str = "", extra_vars: Mapping[str, str] | None = None, handoff_failure_out: str = "") -> list[str]:
    """The fixed playbook argument list (AP-IN-01). Paths and names only. `clean_slate=false` is explicit (AP-CS-01)."""
    extra = ["-e", f"consumer_observed_out={observed_out}"] if observed_out else []
    extra += ["-e", f"consumer_handoff_failure_out={handoff_failure_out}"] if handoff_failure_out else []
    for key, value in (extra_vars or {}).items():
        extra += ["-e", f"{key}={value}"]
    return [
        str(Path.home() / "venv" / "devinfra" / "bin" / "ansible-playbook"), "-i", INVENTORY, PLAYBOOK,
        "-e", f"consumer_action={action}", "-e", "clean_slate=false", *extra,
        "-e", f"project_slug={slug}", "-e", f"consumer_manifest_path={manifest_rel}",
        "-e", f"cluster_env_file={cluster_env}", "-e", f"consumer_facts_out={facts_out}",
        "-e", f"consumer_retry_command={retry}", "-e", "consumer_via_launcher=true",
    ]


def default_runner(argv: Sequence[str], env: Mapping[str, str], pass_fds: Sequence[int], cwd: Path) -> int:
    """Start the playbook in its own process group, forward SIGINT and SIGTERM, and wait. Never SIGKILL (AP-EXIT-04).

    The playbook's stdout goes to the launcher's stderr: stdout carries only the result document (AP-RES-01).
    """
    proc = subprocess.Popen(list(argv), env=dict(env), cwd=cwd, pass_fds=tuple(pass_fds), start_new_session=True,  # noqa: S603
                            stdout=sys.stderr.fileno())
    previous = {}

    def forward(signum, _frame):
        try:
            os.killpg(proc.pid, signum)
        except OSError:
            pass
        default_runner.interrupted = True  # type: ignore[attr-defined]

    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, forward)
    try:
        return proc.wait()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


default_runner.interrupted = False  # type: ignore[attr-defined]


def _validate(manifest: Path, cluster_env_path: Path) -> tuple[int, dict[str, Any]]:
    """Run the offline validator exactly as the CLI does (AP-IN-03). Returns (exit code, the JSON result)."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cm.main(["--check", str(manifest), "--format", "json", "--cluster-env-file", str(cluster_env_path)])
    try:
        return code, json.loads(buffer.getvalue())
    except ValueError:
        return 2, {"valid": False, "errors": [{"code": "usage_error", "path": "", "message": "The validator printed no result."}], "warnings": []}


def _finish(result: dict[str, Any], fmt: str, out) -> int:
    """Validate the result against its schema (a violation is exit 9), print it, and return the exit code."""
    problems = res.validate_result(result)
    if problems:
        result = res.build_result(registration_mode=result.get("registration_mode"), slug=None, environment=None, exit_code=9, validation=None, facts=None, handoff_path=None, handoff_written=False,
                                  handoff_result=None, errors=[res.error_object("internal_error", "The result failed its schema.", retryable=False,
                                                                                context={"reason": problems[0][:150]})])
    if fmt == "json":
        print(json.dumps(result, indent=2, sort_keys=False), file=out)
    else:
        print(res.render_text(result), file=out)
    return result["exit_code"]


def _cannot_run(code: str, message: str, fmt: str, out, slug: str | None = None, environment: str | None = None, mode: str | None = None) -> int:
    err = res.error_object(code, message, retryable=False, remedy_kind="operator", description=message)
    return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=2, validation=None, facts=None, handoff_path=None,
                                    handoff_written=False, handoff_result=None, errors=[err]), fmt, out)


def _read_handoff_failure(path: Path) -> dict[str, str] | None:
    """The marker the handoff writer leaves when it cannot write the file (``reason`` schema or io, the schema ``path``), or None."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("reason") not in ("schema", "io", "platform_index_missing"):
        return None
    return {"reason": str(data["reason"]), "path": str(data.get("path") or "")[:200]}
def _read_facts(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if res.facts_are_valid(data) else None


def _write_preflight_handoff(*, slug: str, effective: Mapping[str, Any], facts: Mapping[str, Any], exit_code: int, environment: str,
                             domain: str, manifest_rel: str, manifest_abs: Path, handoff_path: Path, retry: str, cluster_env_rel: str,
                             probe: Callable[..., Any], platform_index: int) -> bool:
    """Write the handoff of a run that stopped before the playbook mutated anything: exit 4 or 8 (HO-ERR-06, AP-DEG-03)."""
    try:
        sha = hashlib.sha256(manifest_abs.read_bytes()).hexdigest()
        record = {
            "slug": slug, "vlan_id": facts.get("vlan_id") or 0, "environment": environment, "platform_domain": domain,
            "manifest": {"path": manifest_rel, "schema_version": effective.get("schema_version", 1), "sha256": sha},
            "effective": dict(effective), "preflight_errors": facts.get("preflight_errors") or {}, "exit_code": exit_code,
            "retry_command": retry, "cluster_env_file": cluster_env_rel, "recorded": {}, "failed_phase": "preflight",
            "platform_probes": probe(environment, (REPO_ROOT / ".pki" / "platform-root-ca.pem").exists(), platform_index=platform_index),
            "platform_index": platform_index,
            "root_published": (REPO_ROOT / ".pki" / "platform-root-ca.pem").exists(),
        }
        document = ch.build(chf.assemble(record), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        ch.write_atomic(handoff_path, document)
        return True
    except (ch.HandoffWriteError, ch.HandoffError, KeyError, ValueError, OSError):
        return False


def _closure_from(facts: Mapping[str, Any] | None, exit_code: int) -> dict[str, Any] | None:
    if exit_code not in (4, 8) or not facts:
        return None
    entries: dict[str, dict[str, Any]] = {}
    for block, errors in (facts.get("preflight_errors") or {}).items():
        for err in errors:
            service = (err.get("context") or {}).get("service", "unknown")
            entry = entries.setdefault(service, {"service": service, "required_by": [], "remedy": err["remedy"]})
            if block not in entry["required_by"]:
                entry["required_by"].append(block)
    listed = sorted(entries.values(), key=lambda e: e["service"])
    return {"required": [e["service"] for e in listed], "missing": listed if exit_code == 4 else [], "unreachable": listed if exit_code == 8 else []}


def _local_error(exc: "cl.LocalError", slug: str, register_cmd: str, retry: str, repo_root: Path) -> dict[str, Any]:
    if exc.code == "slug_not_registered":
        return _not_registered_error(slug, register_cmd, repo_root)
    if exc.code == "vlan_in_use":
        return res.error_object("vlan_in_use", str(exc), retryable=False, remedy_kind="operator", context=exc.context,
                                description="The VLAN this clone's registry gives the project already holds another project's guests on the "
                                            "cluster, so this clone's projects.yaml is behind the cluster (for example a fresh clone). Restore "
                                            "projects.yaml from the clone that created those guests. Nothing was changed.")
    if exc.code == "registry_unreadable":
        path = exc.context.get("path", "infra/platform-foundation/projects.yaml")
        return res.error_object("registry_unreadable", str(exc), retryable=False, remedy_kind="operator", context=exc.context,
                                description=f"Repair {path}: it must be valid YAML that the registry tools can read (for the project "
                                            "registry, a mapping with a projects list; `projects: []` is the empty form). Restore it "
                                            "from git if unsure, then run this command again. Nothing was changed.")
    if exc.code == "platform_service_unreachable":
        return res.error_object("platform_service_unreachable", str(exc), retryable=True, remedy_kind="retry", command=retry,
                                context=exc.context, description="Check that the Proxmox API answers with the token of the cluster env "
                                                                 "file, then run this command again. Nothing was changed.")
    return res.error_object(exc.code, str(exc), retryable=False, remedy_kind="operator", context=exc.context,
                            description="No VLAN id is left for a new project. Ask the platform operator.")


def _adopt_legacy(repo_root: Path, effective: Mapping[str, Any], environment: str, env: Mapping[str, str],
                  run: Callable[..., Any] | None) -> dict[str, Any]:
    """Adopt every legacy service (``service_adopt``). ``blocking``: the unadoptable ones this manifest needs (apply stops on them);
    ``report``: the ``adoption`` object of the result, or ``None`` when there was nothing to adopt."""
    import service_adopt as sa

    graph = cc.load_graph()
    legacy = cl.legacy_nodes(graph, repo_root)
    if not legacy:
        return {"blocking": [], "report": None}
    result = sa.adopt(graph, repo_root, env, legacy, **({"run": run} if run is not None else {}))
    root_ca = (repo_root / ".pki" / "platform-root-ca.pem").exists()
    needed = set(cl.install_plan(effective, graph, environment=environment, present=set(), root_ca_present=root_ca))
    blocking = [u for u in result["unadoptable"] if u["service"] in needed]
    return {"blocking": blocking, "report": {"adopted": result["adopted"], "unadoptable": result["unadoptable"]}}


def _adoption_preview(repo_root: Path, effective: Mapping[str, Any], environment: str, env: Mapping[str, str],
                      run: Callable[..., Any]) -> dict[str, Any] | None:
    """``plan``'s adoption preview (before an upgrade): per unfinished service, what apply would do, from the same health checks
    (``service_adopt.preview``). Writes nothing. ``None`` when every service is installed or absent."""
    import service_adopt as sa

    graph = cc.load_graph()
    services = sa.preview(graph, repo_root, env, run=run)
    if not services:
        return None
    root_ca = (repo_root / ".pki" / "platform-root-ca.pem").exists()
    needed = set(cl.install_plan(effective, graph, environment=environment, present=set(), root_ca_present=root_ca))
    for entry in services:
        entry["needed"] = entry["service"] in needed
        entry["blocks_apply"] = entry["decision"] == "unadoptable" and entry["needed"]
    return {"services": services}


def _unadoptable_warning(entry: Mapping[str, Any], cluster_env_rel: str) -> dict[str, Any]:
    """plan: the warning for a needed service the preview finds unadoptable (apply would stop on it with exit 8)."""
    graph = cc.load_graph()
    install = cc.install_command(graph, entry["service"], cluster_env_rel) if (graph["nodes"].get(entry["service"]) or {}).get("install") else None
    return {"code": "platform_service_unadoptable",
            "message": (f"{entry['service']} fails its health check, so apply stops on it (exit 8); apply never reinstalls it itself. "
                        "Fix the service, or reinstall it knowingly with the command in context.")[:300],
            "context": {"service": entry["service"], "inventory": entry["inventory"], "check": str(entry["reason"])[:200], "command": install}}


def _unadoptable_error(entry: Mapping[str, Any], retry: str, cluster_env_rel: str) -> dict[str, Any]:
    """exit 8: a service of an earlier release fails its health check, so it is not adopted, and apply never reinstalls it itself."""
    graph = cc.load_graph()
    install = cc.install_command(graph, entry["service"], cluster_env_rel) if (graph["nodes"].get(entry["service"]) or {}).get("install") else None
    return res.error_object("platform_service_unadoptable",
                            f"{entry['service']} was installed without a completion marker and fails its health check ({entry['reason']}).",
                            retryable=True, remedy_kind="operator", command=install,
                            description=("It is not adopted and not reinstalled automatically. Fix the service (it may only be down), then run "
                                         "apply again; to reinstall it knowingly, run its bootstrap (the command) on its existing guests."),
                            context={"service": entry["service"], "path": entry["inventory"], "check": str(entry["reason"])[:200]})


def _workstation_steps(workstation: Mapping[str, Any] | None) -> list[dict[str, Any]] | None:
    """The workstation step this run left announced: the DNS step when the workstation could not set up this platform's DNS itself
    (workstation-networking R18; the one-time setup). ``None`` when there is none."""
    dns = (workstation or {}).get("dns") or {}
    if dns.get("path") != "announced" or not dns.get("command"):
        return None
    return [{"step": "dns", "command": dns["command"], "path": dns["files"][-1], "description": str(dns["reason"])[:300]}]


def _workstation_dns_error(domain: str, platform_index: int, plan: Mapping[str, Any], retry: str) -> dict[str, Any]:
    """exit 2: the platform answers through its ingress but this workstation does not resolve its domain (AC-11). The remedy is the
    workstation's own DNS step (workstation-networking): apply --install-missing when the helper and the forwarder are set up, else
    the one-time workstation setup."""
    path = f"/etc/systemd/resolved.conf.d/thepudding-{platform_index}.conf"
    command = plan.get("command") or (f"{retry} --install-missing" if plan.get("path") == "helper" else None)
    return res.error_object("workstation_dns_missing", f"This workstation does not resolve auth.{domain}, but the platform answers through its ingress.",
                            retryable=False, remedy_kind="operator", command=command,
                            description=(f"{plan.get('reason', '')}. Run the command, then run apply again: this platform's DNS goes through the "
                                         f"local forwarder ({path} and /etc/thepudding/dnsmasq.d/thepudding-{platform_index}.conf)."
                                         )[:300],
                            context={"workstation_steps": "dns", "check": f"auth.{domain}", "path": path})


def _error_from_facts(facts: Mapping[str, Any] | None, exit_code: int, retry: str) -> dict[str, Any]:
    """The error of a non-zero exit that no specific branch named: the first preflight error the playbook recorded (exit 4 or 8 carry
    them per block), else the exit's own outcome."""
    for block_errors in ((facts or {}).get("preflight_errors") or {}).values():
        for err in block_errors or []:
            if isinstance(err, dict) and err.get("code") and isinstance(err.get("remedy"), dict):
                remedy = err["remedy"]
                return res.error_object(err["code"], str(err.get("message") or err["code"])[:300], retryable=bool(err.get("retryable")),
                                        remedy_kind=remedy.get("kind") or "retry", command=remedy.get("command"),
                                        description=str(remedy.get("description") or "")[:300],
                                        context={k: str(v)[:200] for k, v in (err.get("context") or {}).items()
                                                 if k in ("service", "required_by", "check", "step", "path", "reason")})
    code = {4: "missing_platform_service", 8: "platform_service_unreachable", 7: "slug_not_registered"}.get(exit_code, "run_failed")
    return res.error_object(code, f"The run ended with exit {exit_code} ({res.EXIT_OUTCOMES[exit_code]}).", retryable=exit_code in (5, 8),
                            remedy_kind="retry", command=retry, description="See the playbook output above for the step that stopped.")


def _ledger_rows_missing_error(register_cmd: str) -> dict[str, Any]:
    """exit 7: the slug is registered but its ledger lacks rows the manifest now needs (item 3). `register` opens the ledger merge request."""
    return res.error_object("ledger_rows_missing", "The manifest needs host-index rows that the ledger does not have yet.", retryable=False,
                            remedy_kind="retry", command=register_cmd,
                            description="Run register with --wait: it opens a ledger merge request for the missing rows. After the merge, run apply again.",
                            context={"reason": "ledger_rows_missing"})


def _not_registered_error(slug: str, register_cmd: str, repo_root: Path) -> dict[str, Any]:
    """exit 7 (AP-REG-10): `register` for an absent slug; the operator for a decommissioned one (no automated way back, ADR-0005)."""
    try:
        rows = (yaml.safe_load((repo_root / "infra/platform-foundation/projects.yaml").read_text(encoding="utf-8")) or {}).get("projects") or []
    except (OSError, yaml.YAMLError):
        rows = []
    if any(r.get("slug") == slug and r.get("status") == "decommissioned" for r in rows):
        return res.error_object("slug_not_registered", f"The slug '{slug}' is decommissioned.", retryable=False, remedy_kind="operator",
                                description="A decommissioned slug cannot be applied again. Ask the platform operator.",
                                context={"reason": "decommissioned"})
    return res.error_object("slug_not_registered", f"The slug '{slug}' is not registered.", retryable=False, remedy_kind="retry",
                            command=register_cmd,
                            description="Register the slug, wait for the merge, then run apply again.")


#: register in local mode (REGISTRATION_MODE=local or absent): nothing to do, apply registers the slug in the working tree.
LOCAL_REGISTER_MESSAGE = ("register is for GitLab mode only. In local mode apply registers the slug in this clone's working tree; "
                          "nothing was changed. Run apply.")


def run_register(manifest_arg: str, cluster_env_arg: str, fmt: str = "text", wait: float = 0, lock_timeout: float = DEFAULT_LOCK_TIMEOUT, *,
                 out=None, gitlab: "creg.GitLab | None" = None, state_dir: Path = STATE_DIR, repo_root: Path = REPO_ROOT,
                 environ: Mapping[str, str] | None = None, today=None, sleep=time.sleep, clock=time.monotonic,
                 update_checkout=None) -> int:
    """``register`` (AP-REG-01 to AP-REG-09). GitLab mode: contacts GitLab only, and takes the lock only for the final checkout update.
    Local mode: validates the manifest and exits 0 without contacting the platform or writing anything (``registered_locally: false``,
    ``mutated: false``); apply registers the slug there."""
    mode: str | None = None
    out = out or sys.stdout
    environ = dict(os.environ if environ is None else environ)
    manifest = mloc.resolve_arg(manifest_arg, repo_root)
    cluster_env_path = mloc.resolve_arg(cluster_env_arg, repo_root)

    def finish(exit_code, *, slug=None, env=None, validation=None, errors=(), registration=None):
        return _finish(res.build_result(registration_mode=mode, slug=slug, environment=env, exit_code=exit_code, validation=validation, facts=None, handoff_path=None,
                                        handoff_written=False, handoff_result=None, errors=list(errors), action="register",
                                        registration=registration), fmt, out)

    if not manifest.is_file():
        return finish(2, errors=[res.error_object("file_unreadable", "The manifest file cannot be read.", retryable=False)])
    try:
        env = cluster_env.load_env_file(str(cluster_env_path))
        environment = cluster_env.resolve_platform_environment(env)
        mode = cluster_env.resolve_registration_mode(env)
    except (cluster_env.EnvFileNotFoundError, cluster_env.ValidationError):
        return finish(2, errors=[res.error_object("cluster_env_invalid", "The cluster env file cannot be read or is not valid.", retryable=False)])
    code, validation = _validate(manifest, cluster_env_path)
    effective = validation.get("effective") or {}
    slug = effective.get("slug") if isinstance(effective.get("slug"), str) else None
    if code in (1, 2, 3):
        return finish(code, slug=slug, env=environment, validation=validation)
    try:
        where = _Where(manifest, cluster_env_path, repo_root, slug)
    except mloc.LocationError as exc:
        return finish(2, slug=slug, env=environment, validation=validation,
                      errors=[res.error_object(exc.code, str(exc), retryable=False, context=exc.context)])
    if mode == "local":  # fix-register-local-noop: register is GitLab mode only; in local mode apply registers the slug itself
        return finish(0, slug=slug, env=environment, validation=validation,
                      registration={"slug": slug, "registered_locally": False, "message": LOCAL_REGISTER_MESSAGE})
    try:
        policy = consumer_policy.load_policy(repo_root / "infra/platform-foundation/consumer-policy.yaml")
        gl = gitlab or creg.GitLab(environ)
        target = environ.get("CI_DEFAULT_BRANCH", "main")

        def checkout():
            lock = lock_mod.ApplyLock(state_dir, slug, "register")
            try:
                lock.acquire(lock_timeout)
            except lock_mod.LockError:
                return False, f"git fetch origin {target} && git merge --ff-only origin/{target}"
            try:
                return (update_checkout or creg.update_checkout)(repo_root, target)
            finally:
                lock.release()

        outcome = creg.register(effective, manifest.read_bytes(), policy, gl, target=target, wait=wait, today=today, sleep=sleep, clock=clock,
                                on_merged=checkout)
    except creg.RegistrationError as exc:
        return finish(exc.exit_code, slug=slug, env=environment, validation=validation,
                      errors=[res.error_object(exc.code, str(exc), retryable=exc.exit_code in (9,), remedy_kind="operator" if exc.exit_code != 9 else "retry",
                                               description=str(exc), context=exc.context)])
    except consumer_policy.PolicyError:
        return finish(2, slug=slug, env=environment, validation=validation,
                      errors=[res.error_object("policy_unavailable", "The policy file is missing or invalid.", retryable=False)])
    registration = {k: outcome[k] for k in ("slug", "vlan_id", "merge_request", "merged", "checkout_current") if k in outcome}
    if outcome.get("already_registered"):
        registration["already_registered"] = True
        registration["ledger_rows_added"] = int(outcome.get("ledger_rows_added", 0))
    if not outcome["merged"]:
        return finish(10, slug=slug, env=environment, validation=validation, registration=registration,
                      errors=[res.error_object("registration_pending", "The merge request is open and not merged yet.", retryable=True,
                                               remedy_kind="retry", command=where.register(),
                                               description="Wait for the registry:gate job and the merge, then run register --wait again.",
                                               context={"merge_request": outcome.get("merge_request") or ""})])
    if outcome.get("checkout_current") is False:
        return finish(10, slug=slug, env=environment, validation=validation, registration=registration,
                      errors=[res.error_object("checkout_not_current", "The registration is merged but this checkout is behind.", retryable=True,
                                               remedy_kind="retry", command=f"git fetch origin {target} && git merge --ff-only origin/{target}",
                                               description="Commit or stash local changes, switch to the target branch, then run the command.")])
    return finish(0, slug=slug, env=environment, validation=validation, registration=registration)


def run_apply(manifest_arg: str, cluster_env_arg: str, fmt: str = "text", lock_timeout: float = DEFAULT_LOCK_TIMEOUT, *, out=None,
              runner: Runner = default_runner, state_dir: Path = STATE_DIR, repo_root: Path = REPO_ROOT,
              probe: Callable[..., Any] = chf.probe_platform, environ: Mapping[str, str] | None = None,
              proxmox: Callable[[Mapping[str, str]], Any] = pr.ProxmoxRead, today=None, install_missing: bool = False,
              install_timeout: float = ci.DEFAULT_INSTALL_TIMEOUT, installer: Any = ci.default_installer, route_probe: Any = ci.default_route_probe,
              workstation: Any = None, no_prompt: bool = False, adopt_run: Callable[..., Any] | None = None,
              reach_probe: Any = ci.default_reach_probe, resolve_probe: Any = ci.default_resolve_probe,
              stop_after: str | None = None,
              collections_probe: Any = None,
              soa_probe: Any = None) -> int:
    """The whole ``apply`` action. Returns the process exit code. Every collaborator is injectable for the offline tests.

    Apply never asks for a password (fix-launcher-no-sudo-prompt; workstation-networking AC-6): the workstation's route and SSH pin go
    through ``workstation`` (``workstation_network.Workstation``: NetworkManager, else the root-owned helper, else the one announced
    setup step). ``no_prompt`` (``--no-prompt``, ``PUDDING_NONINTERACTIVE=1``) is accepted and changes nothing any more."""
    del no_prompt
    mode: str | None = None
    out = out or sys.stdout
    environ = dict(os.environ if environ is None else environ)
    workstation = workstation if workstation is not None else wn.Workstation()
    manifest = mloc.resolve_arg(manifest_arg, repo_root)
    cluster_env_path = mloc.resolve_arg(cluster_env_arg, repo_root)
    if not manifest.is_file():
        return _cannot_run("file_unreadable", "The manifest file cannot be read.", fmt, out)
    # --- the cluster env file, read through the one parser (AP-IN-02). Only the two keys are used; no value is printed. ---
    try:
        env = cluster_env.load_env_file(str(cluster_env_path))
        mode = cluster_env.resolve_registration_mode(env)
        # Local mode, first run: the prerequisites install mints PROXMOX_API_TOKEN, so it may be absent here (LM-INS-02).
        first_run = mode == "local" and install_missing and not (env.get("PROXMOX_API_TOKEN") or "").strip()
        cluster_env.validate({**env, "PROXMOX_API_TOKEN": "minted-by-the-prerequisites"} if first_run else env)
        domain = cluster_env.resolve_platform_domain(env)
        environment = cluster_env.resolve_platform_environment(env)
        platform_index = cluster_env.resolve_platform_index(env)
        cluster_env.resolve_route_mode(env)  # PLATFORM_ROUTE_MODE: an invalid value stops here (cluster_env_invalid)
        dns_mode = cluster_env.resolve_dns_mode(env)  # PLATFORM_DNS_MODE: likewise
    except cluster_env.EnvFileNotFoundError:
        return _cannot_run("cluster_env_invalid", "The cluster env file cannot be read.", fmt, out)
    except cluster_env.ValidationError as exc:
        text = str(exc)
        code = "platform_domain_invalid" if "PLATFORM_DOMAIN" in text else "cluster_env_invalid"
        return _cannot_run(code, text.splitlines()[0][:200] if code == "platform_domain_invalid" else "The cluster env file is not valid.", fmt, out)
    if platform_index not in SUPPORTED_PLATFORM_INDEXES:
        return _cannot_run("cluster_env_invalid", "This PLATFORM_INDEX is not supported by this release: the infrastructure cannot build its addresses.", fmt, out, mode=mode)
    if stop_after is not None:  # --stop-after <name>: local mode and --install-missing only, a known stop point; before anything runs
        if stop_after not in ci.STOP_POINTS:
            return _cannot_run("usage_error", f"--stop-after must be one of {', '.join(ci.STOP_POINTS)}.", fmt, out, mode=mode)
        if not install_missing or mode != "local":
            return _cannot_run("usage_error", "--stop-after needs --install-missing in local mode.", fmt, out, mode=mode)
    # --- apply --install-missing: the workstation's Ansible collections, before any host contact (fix-workstation-collections-preflight) ---
    if install_missing and mode == "local":
        problem = ci.collections_preflight(repo_root, collections_probe)
        if problem is not None:
            error = res.error_object(problem["code"], problem["message"], retryable=False, remedy_kind="operator",
                                     command=problem["command"], description=problem["description"], context=problem["context"])
            return _finish(res.build_result(registration_mode=mode, slug=None, environment=environment, exit_code=2, validation=None,
                                            facts=None, handoff_path=None, handoff_written=False, handoff_result=None, errors=[error]),
                           fmt, out)
    check = index_check(env, proxmox, platform_index)
    if check is not None:
        if check["state"] == "mismatch":
            message, remedy = _mismatch_text(check)
            error = res.error_object("platform_index_mismatch", message, retryable=False, remedy_kind="operator", description=remedy,
                                     context={"installed_subnet": check["installed_subnet"], "expected_subnet": check["expected_subnet"]})
            exit_code = 2
        else:
            error = res.error_object("platform_index_unverified", _UNVERIFIED.format(reason=check["reason"]), retryable=True,
                                     remedy_kind="retry", description=_UNVERIFIED_REMEDY, context={"reason": check["reason"]})
            exit_code = 8
        return _finish(res.build_result(registration_mode=mode, slug=None, environment=environment, exit_code=exit_code, validation=None,
                                        facts=None, handoff_path=None, handoff_written=False, handoff_result=None, errors=[error]), fmt, out)
    if domain is None:
        return _cannot_run("platform_domain_missing", "PLATFORM_DOMAIN is not set in the cluster env file.", fmt, out, mode=mode)
    if install_missing and mode != "local":
        return _cannot_run("usage_error", "--install-missing is a local-mode option; this cluster is in gitlab mode.", fmt, out, mode=mode)
    # --- validation (AP-IN-03): the same validator, the same inputs. Exit 1, 2, 3 stop here: no lock, no registry, no playbook. ---
    code, validation = _validate(manifest, cluster_env_path)
    effective = validation.get("effective") or {}
    slug = effective.get("slug") if isinstance(effective.get("slug"), str) else None
    if code in (1, 2, 3):
        return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=code, validation=validation, facts=None, handoff_path=None,
                                        handoff_written=False, handoff_result=None, errors=[]), fmt, out)
    try:
        where = _Where(manifest, cluster_env_path, repo_root, slug)
    except mloc.LocationError as exc:
        return _cannot_run(exc.code, str(exc), fmt, out, slug, environment, mode)
    manifest_rel, cluster_env_rel, retry = where.playbook_manifest, where.cluster_env_arg, where.retry()
    handoff_rel = where.loc.handoff_rel
    handoff_path = repo_root / handoff_rel
    # --- the lock (AP-LOCK-07: after validation, before the registry is read) ---
    lock = lock_mod.ApplyLock(state_dir, slug, "apply")
    try:
        lock.acquire(lock_timeout)
    except lock_mod.LockError as exc:
        err = res.error_object(exc.code, f"Another apply holds the lock ({exc.context['holder_slug']}).", retryable=True, remedy_kind="retry",
                               command=retry, description="Wait for the other run to finish, then run this command again.", context=exc.context)
        return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=6, validation=validation, facts=None, handoff_path=None,
                                        handoff_written=False, handoff_result=None, errors=[err]), fmt, out)
    started = time.time()
    try:
        registration, installs = None, None
        if where.loc.external:  # AS-MAN-02: refuse a conflicting clone copy before anything changes; write it after the registration
            target = repo_root / where.loc.clone_rel
            decision = mloc.sync_decision(manifest.read_bytes(), target.read_bytes() if target.is_file() else None,
                                          mloc.handoff_sha(repo_root / handoff_rel))
            if decision == "conflict":
                err = res.error_object("manifest_source_conflict", f"The clone's copy {where.loc.clone_rel} was changed after the last apply.",
                                       retryable=False, remedy_kind="operator",
                                       description=f"Merge the changes of {where.loc.clone_rel} into {where.cmd_manifest}, or delete the clone's "
                                                   "copy, then run this command again. Nothing was changed.",
                                       context={"path": where.loc.clone_rel, "reason": "clone_copy_changed"})
                return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=2, validation=validation,
                                                facts=None, handoff_path=None, handoff_written=False, handoff_result=None, errors=[err]), fmt, out)
            if mode != "local" and not _registered(repo_root, slug):  # AS-MAN-02: no untracked copy for the registration merge to meet
                return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=7, validation=validation,
                                                facts=None, handoff_path=None, handoff_written=False, handoff_result=None,
                                                errors=[_not_registered_error(slug, where.register(), repo_root)]), fmt, out)
        # Services of an earlier release (an inventory, no marker): adopt the healthy ones, never reinstall (fix MR !264).
        adoption = _adopt_legacy(repo_root, effective, environment, env, adopt_run)
        if adoption.get("blocking"):
            return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=8, validation=validation,
                                            facts=None, handoff_path=None, handoff_written=False, handoff_result=None,
                                            errors=[_unadoptable_error(adoption["blocking"][0], retry, cluster_env_rel)],
                                            adoption=adoption["report"]), fmt, out)
        if mode == "local":  # consumer-local-mode: prerequisites, route, registration, installs; under the lock, before the playbook
            try:
                prepared = ci.prepare(repo_root=repo_root, effective=effective, cluster_env_path=cluster_env_path,
                                      cluster_env_rel=cluster_env_rel, environment=environment, install_missing=install_missing, retry=retry,
                                      environ=environ, pass_fds=[lock.fileno()], proxmox=proxmox, installer=installer,
                                      route_probe=route_probe, workstation=workstation, timeout=install_timeout, today=today,
                                      reach_probe=reach_probe, resolve_probe=resolve_probe, stop_after=stop_after, soa_probe=soa_probe)
                registration, installs = prepared["registration"], prepared["installs"]
                if prepared.get("stopped_after"):  # --stop-after: the installs up to the stop point ran; no playbook, no handoff
                    return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=0,
                                                    validation=validation, facts=None, handoff_path=None, handoff_written=False,
                                                    handoff_result=None, errors=[], installs=installs, outcome="stopped_after_install",
                                                    stopped_after=prepared["stopped_after"], adoption=adoption.get("report"),
                                                    workstation=workstation.report()), fmt, out)
            except cl.LocalError as exc:
                return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=exc.exit_code,
                                                validation=validation, facts=None, handoff_path=None, handoff_written=False,
                                                handoff_result=None, errors=[_local_error(exc, slug, where.register(), retry,
                                                                                          repo_root)],
                                                registration=getattr(exc, "registration", None),
                                                installs=getattr(exc, "installs", None) or None,
                                                workstation=workstation.report(),
                                                workstation_steps=_workstation_steps(workstation.report())), fmt, out)
            except ci.InstallStop as exc:
                err = res.error_object(exc.code, str(exc), retryable=exc.retryable,
                                       remedy_kind="retry" if exc.code in ("run_failed", "missing_platform_service") and exc.command
                                       and "--install-missing" in exc.command else "operator",
                                       command=exc.command, description=exc.description, context=exc.context)
                return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=exc.exit_code,
                                                validation=validation, facts=None, handoff_path=None,
                                                handoff_written=False, handoff_result=None, errors=[err], installs=exc.installs,
                                                registration=getattr(exc, "registration", None),
                                                workstation=workstation.report(),
                                                workstation_steps=_workstation_steps(workstation.report())), fmt, out)
        if where.loc.external:  # AS-MAN-02: after the local registration (its _TEMPLATE/ copy needs the slug directory absent)
            mloc.write_clone_copy(where.loc, repo_root)
        facts_dir = state_dir / "facts"
        facts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, facts_name = tempfile.mkstemp(prefix="facts-", suffix=".json", dir=facts_dir)
        os.close(fd)
        os.unlink(facts_name)  # the playbook creates it (mode 0600, atomic); an absent file at the end means no readable result
        facts_path = Path(facts_name)
        failure_path = facts_path.with_suffix(".handoff-failure.json")
        default_runner.interrupted = False  # type: ignore[attr-defined]
        rc = runner(playbook_argv(slug, manifest_rel, cluster_env_rel, str(facts_path), retry, handoff_failure_out=str(failure_path)),
                    environ, [lock.fileno()], repo_root)
        interrupted = bool(getattr(default_runner, "interrupted", False))
        facts = _read_facts(facts_path)
        handoff_failure = _read_handoff_failure(failure_path)
        with contextlib.suppress(OSError):
            facts_path.unlink()  # the facts file is deleted after the launcher reads it
        with contextlib.suppress(OSError):
            failure_path.unlink()
        exit_code = res.map_exit(facts=facts, ansible_rc=rc, interrupted=interrupted)
        errors: list[dict[str, Any]] = []
        written = False
        handoff_summary = None
        if exit_code == 2 and facts and facts.get("outcome_hint") == "workstation_dns_missing" and dns_mode == "external":
            # PLATFORM_DNS_MODE=external: there is no workstation DNS step to run; the platform domain must be routed outside thepudding
            errors.append(res.error_object("workstation_dns_unresolved", f"This workstation does not resolve auth.{domain} to "
                                           f"{ci.dns_expected_address(platform_index)}, but the platform answers through its ingress.",
                                           retryable=True, remedy_kind="operator", command=ci.dns_diagnosis(domain),
                                           description=ci.dns_unresolved_description(domain, platform_index),
                                           context={"workstation_steps": "dns: external", "check": f"auth.{domain}"}))
        elif exit_code == 2 and facts and facts.get("outcome_hint") == "workstation_dns_missing":
            try:
                dns_plan = workstation.dns_plan(cluster_env.load_env_file(str(cluster_env_path)))
            except ValueError:
                dns_plan = {"path": "announced", "reason": "the cluster env file names no Proxmox host", "command": None}
            errors.append(_workstation_dns_error(domain, platform_index, dns_plan, retry))
        if exit_code == 4 and mode == "local":  # LM-INS-08: the per-service commands stay in `closure`; one remedy for all of them
            errors.append(res.error_object("missing_platform_service", "The manifest needs platform services that are not installed.",
                                           retryable=False, remedy_kind="retry", command=f"{retry} --install-missing",
                                           description="Run apply with --install-missing: it installs them in order, then applies. The "
                                                       "closure lists each service and its own install command."))
        if exit_code in (4, 8) and facts is not None:
            written = _write_preflight_handoff(slug=slug, effective=effective, facts=facts, exit_code=exit_code, environment=environment, domain=domain,
                                               manifest_rel=manifest_rel, manifest_abs=manifest, handoff_path=handoff_path, retry=retry,
                                               cluster_env_rel=cluster_env_rel, probe=probe, platform_index=platform_index)
            if not written:
                errors.append(res.error_object("handoff_write_failed", "The handoff file could not be written.", retryable=True, remedy_kind="retry",
                                               command=retry, description="Run this command again.", context={"reason": "io"}))
        elif exit_code == 7 and facts and facts.get("outcome_hint") == "ledger_rows_missing":
            errors.append(_ledger_rows_missing_error(where.register()))
        elif exit_code == 7:
            errors.append(_not_registered_error(slug, where.register(), repo_root))
        elif exit_code == 5 and rc == res.ANSIBLE_UNREACHABLE:
            errors.append(res.error_object("run_failed", "The run did not finish: a host could not be reached over SSH.", retryable=True,
                                           remedy_kind="retry", command=retry,
                                           description="A guest or the control node's SSH access was unavailable. Run this command again; "
                                                       "apply completes the rest. If it fails the same way, report it to the operator.",
                                           context={"reason": "host_unreachable"}))
        elif exit_code == 5 and handoff_failure is not None:
            # The run finished but the handoff could not be written. A schema failure repeats on every retry (F-TP-25): not retryable.
            if handoff_failure["reason"] == "schema":
                errors.append(res.error_object("handoff_write_failed", "The run finished but the handoff does not match its schema.", retryable=False,
                                               remedy_kind="operator",
                                               description="The platform produced a handoff its own schema rejects. Running apply again fails the same way. "
                                                           "Report the schema path to the platform maintainers.",
                                               context={"reason": "schema", "path": handoff_failure["path"]}))
            elif handoff_failure["reason"] == "platform_index_missing":
                errors.append(res.error_object("handoff_write_failed", "The handoff was not written: the run record has no platform index.",
                                               retryable=False, remedy_kind="operator",
                                               description="The handoff names the platform's services at 10.<N>.x.x and has no default "
                                                           "index. The playbook must import platform_address and pass platform_index; "
                                                           "report this to the platform maintainers. Running apply again fails the same way.",
                                               context={"reason": "platform_index_missing", "path": ""}))
            else:
                errors.append(res.error_object("handoff_write_failed", "The handoff file could not be written.", retryable=True, remedy_kind="retry",
                                               command=retry, description="Run this command again.", context={"reason": "io", "path": ""}))
        elif exit_code in (5, 9):
            errors.append(res.error_object("run_failed" if exit_code == 5 else "internal_error",
                                           "The run did not finish." if exit_code == 5 else "The playbook ended without a readable result.",
                                           retryable=True, remedy_kind="retry", command=retry,
                                           description="Fix the cause shown above, then run this command again.",
                                           context={"step": "see handoff"} if exit_code == 5 else {}))
        if exit_code in (0, 5) and handoff_path.exists() and handoff_path.stat().st_mtime >= started - 1:
            written = True
        if written and handoff_path.exists():
            try:
                handoff_summary = (yaml.safe_load(handoff_path.read_text(encoding="utf-8")) or {}).get("result")
            except (OSError, yaml.YAMLError):
                handoff_summary = None
        if handoff_summary is not None and handoff_summary.get("exit_code") != exit_code:
            exit_code, written = 9, False  # the file and the process must agree (AP-EXIT-03)
            errors = [res.error_object("internal_error", "The handoff and the process disagree on the exit code.", retryable=False)]
        if exit_code in res.NO_HANDOFF:
            written = False
        if written and where.loc.external and not _copy_handoff(where.loc, repo_root):  # AS-MAN-03
            errors.append(res.error_object("handoff_write_failed", "The handoff copy beside the manifest could not be written.", retryable=True,
                                           remedy_kind="retry", command=retry, description="Run this command again.", context={"reason": "io"}))
        if exit_code != 0 and not errors:  # every non-zero exit names its cause (AC-11: exit 8 came with `errors: []`)
            errors.append(_error_from_facts(facts, exit_code, retry))
        result = res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=exit_code, validation=validation, facts=facts,
                                  handoff_path=handoff_rel if written else None, handoff_written=written, handoff_result=handoff_summary,
                                  errors=errors, closure=_closure_from(facts, exit_code), registration=registration, installs=installs,
                                  workstation=workstation.report(), workstation_steps=_workstation_steps(workstation.report()),
                                  adoption=adoption["report"])
        return _finish(result, fmt, out)
    finally:
        lock.release()


def _plan_result(operation: str, slug: str | None, environment: str | None, exit_code: int, validation: Mapping[str, Any] | None,
                 computed: Mapping[str, Any] | None, warnings: list[dict[str, Any]], errors: list[dict[str, Any]]) -> dict[str, Any]:
    return {"result_schema_version": 1, "operation": operation, "slug": slug, "environment": environment, "exit_code": exit_code,
            "validation": validation, "changes": list((computed or {}).get("changes") or []), "orphaned": list((computed or {}).get("orphaned") or []),
            "blocks": list((computed or {}).get("blocks") or []), "applied": False, "warnings": warnings, "errors": errors}


#: The platform indexes apply and plan accept: every index the cluster env parser accepts (0 to 255). Every layer builds 10.<N> addresses
#: (platform-address-plan phases 1b to 4), and an installed platform's index is checked against the env file first (platform_index_mismatch,
#: R7). Owner decision: the gate is open only together with that check.
SUPPORTED_PLATFORM_INDEXES = tuple(range(256))


def index_check(env: Mapping[str, str], proxmox: Callable[[Mapping[str, str]], Any], platform_index: int) -> dict[str, Any] | None:
    """The installed platform's index against the env file's (platform-address-plan R7). The cluster is the authority: ``p20``'s subnet is
    ``10.<N>.20.0/24`` for the index it was installed with.

    ``None``: they agree, or a fresh platform (no API token yet, or no ``p20``). ``{"state": "mismatch", ...}``: the two subnets and the
    installed index. ``{"state": "unverified", "reason": ...}``: a token is there but the subnet cannot be read and the VNet list does not
    show the host to be bare; fail closed (AGENTS.md, owner decision): ``apply`` stops, ``plan`` and ``status`` warn."""
    if not (env.get("PROXMOX_API_TOKEN") or "").strip():
        return None
    try:
        reader = proxmox(env)
    except Exception as exc:  # noqa: BLE001 (a reader that cannot even be built cannot verify the index)
        return {"state": "unverified", "reason": f"the Proxmox API reader could not be built ({type(exc).__name__})"}
    read = getattr(reader, "vnet_subnets", None)
    if read is None:
        return None
    try:
        installed = read("p20")
    except pr.ProxmoxReadError as exc:
        try:
            if "p20" not in reader.vnets():
                return None  # a bare host: no shared-services VNet yet, a fresh platform
        except pr.ProxmoxReadError:
            pass
        return {"state": "unverified", "reason": str(exc)[:200]}
    expected = chf.derivation.subnet_cidr(20, platform_index)
    if not installed or expected in installed:
        return None
    first = installed[0]
    octets = first.split(".")
    index = int(octets[1]) if len(octets) == 4 and octets[0] == "10" and octets[2] == "20" and octets[1].isdigit() else None
    return {"state": "mismatch", "installed_subnet": first, "expected_subnet": expected, "installed_index": index, "index": platform_index}


_UNVERIFIED = ("The installed platform's index cannot be checked: the shared-services subnet (p20) could not be read from the Proxmox API "
               "({reason}).")
_UNVERIFIED_REMEDY = ("Check that the Proxmox API answers with the token in the cluster env file, then run again; apply does not change an "
                      "installed platform whose index it cannot check.")


def _mismatch_text(m: dict[str, Any]) -> tuple[str, str]:
    """The message and the operator remedy of ``platform_index_mismatch``."""
    message = (f"The installed platform's shared-services subnet is {m['installed_subnet']}, but PLATFORM_INDEX in the cluster env file "
               f"({m['index']}) gives {m['expected_subnet']}. An installed platform keeps its index.")
    remedy = (f"Set PLATFORM_INDEX={m['installed_index']} in the cluster env file (changing the index is a reinstall)."
              if m["installed_index"] is not None else
              "Set PLATFORM_INDEX in the cluster env file to the installed platform's index (changing the index is a reinstall).")
    return message, remedy


def _platform_view(env: Mapping[str, str], proxmox: Callable[[Mapping[str, str]], Any]) -> dict[str, Any] | None:
    """The platform's cross-project isolation rule as ``plan`` and ``status`` report it (platform-address-plan R9a), or None when there is no API
    token yet (a bare host) or the reader cannot read firewall rules. A failed read is ``unknown``, never ``absent``."""
    if not (env.get("PROXMOX_API_TOKEN") or "").strip():
        return None
    try:
        reader = proxmox(env)
    except Exception:  # noqa: BLE001 (the reader's own errors come later, from the calls that need it)
        return None
    read = getattr(reader, "firewall_rules", None)
    if read is None:
        return None
    try:
        rules = read()
    except pr.ProxmoxReadError:
        rules = None
    try:
        index = cluster_env.resolve_platform_index(dict(env))
    except cluster_env.ValidationError:
        return None
    return {"isolation": pisol.isolation_state(rules, prefix=f"10.{index}")}


def _finish_plan(result: dict[str, Any], fmt: str, out) -> int:
    problems = cp.validate_plan(result)
    if problems:
        result = _plan_result(result["operation"], None, None, 9, None, None, [],
                              [{"code": "internal_error", "message": "The result failed its schema.", "context": {"reason": problems[0][:150]}}])
    if fmt == "json":
        print(json.dumps(result, indent=2), file=out)
    else:
        lines = [f"{c['action'].upper()} {c['block']} {c['resource']}" + (" (destructive)" if c["destructive"] else "") for c in result["changes"]]
        lines += [f"ORPHANED {o['block']} {o['resource']}" for o in result["orphaned"]]
        lines += [f"BLOCK {b['block']} {b['state']}: {b['detail']}" for b in result["blocks"]]
        lines += [f"ADOPTION {s['service']} {s['decision']}" + (f": {s['reason']}" if s["reason"] else "")
                  + (" (apply stops on it)" if s["blocks_apply"] else "") for s in (result.get("adoption_preview") or {}).get("services", [])]
        iso = (result.get("platform") or {}).get("isolation")
        if iso:
            lines.append(f"PLATFORM isolation {iso['state']}: " + (",".join(iso["current"] or []) or "-") + " -> " + ",".join(iso["desired"]))
        lines += [f"WARNING {w['code']}: {w['message']}" for w in result["warnings"]]
        lines += [f"ERROR {e['code']}: {e['message']}" for e in result["errors"]]
        lines.append(f"OUTCOME: {res.EXIT_OUTCOMES[result['exit_code']]} (exit {result['exit_code']}, applied: false)")
        print("\n".join(lines), file=out)
    return result["exit_code"]


def run_read(operation: str, manifest_arg: str, cluster_env_arg: str, fmt: str = "text", update_handoff: bool = False,
             lock_timeout: float = DEFAULT_LOCK_TIMEOUT, *, out=None, runner: Runner = default_runner, state_dir: Path = STATE_DIR,
             repo_root: Path = REPO_ROOT, environ: Mapping[str, str] | None = None, clock=None,
             proxmox: Callable[[Mapping[str, str]], Any] = pr.ProxmoxRead, today=None,
             address_check: Callable[[Mapping[str, str], int], dict[str, Any]] | None = None,
             adopt_check: Callable[..., Any] | None = None,
             workstation_check: Callable[[Mapping[str, str]], dict[str, Any]] | None = None,
             workstation_preflight: Any = None,
             route_probe: Callable[[Mapping[str, str], int], tuple[bool, str]] | None = None) -> int:
    """``plan`` and ``status`` (MC-LIFE-04, MC-LIFE-05). Read-only; ``status --update-handoff`` rewrites only the expose status.

    ``address_check`` (``status`` only, platform-address-plan R14): the duplicate-gateway check over root SSH; the CLI passes
    :func:`address_plan_check.check`, a library call without it runs none. It never changes the exit code.

    ``adopt_check`` (``plan`` only): the runner of the adoption health checks (``service_adopt.default_run`` from the CLI; a library call
    without it runs none). With it, ``plan`` adds ``adoption_preview``: adopt / reinstall / unadoptable per unfinished service, the same
    decision apply makes, and writes nothing. It never changes the exit code.

    ``workstation_check`` (``status`` only, workstation-networking R19): this workstation's state for the platform, read-only
    (``workstation_network.Workstation.status``; the CLI passes it, a library call runs none). It never changes the exit code.
    ``workstation_preflight`` (``plan`` in local mode): a ``workstation_network.Workstation``; the workstation steps apply
    --install-missing would stop on before any install, as warnings (``workstation_route_missing``, ``workstation_dns_missing``,
    ``context.step: preflight``, ``context.command`` the one-time setup). Read-only; the CLI passes it, a library call runs none.
    ``route_probe``: the preflight's route check (default: the one apply uses, ``consumer_install.default_route_probe``)."""
    out = out or sys.stdout
    environ = dict(os.environ if environ is None else environ)
    manifest = mloc.resolve_arg(manifest_arg, repo_root)
    cluster_env_path = mloc.resolve_arg(cluster_env_arg, repo_root)

    def fail(code: str, message: str, exit_code: int = 2, slug=None, env=None, validation=None):
        return _finish_plan(_plan_result(operation, slug, env, exit_code, validation, None, [], [{"code": code, "message": message}]), fmt, out)

    if not manifest.is_file():
        return fail("file_unreadable", "The manifest file cannot be read.")
    try:
        env = cluster_env.load_env_file(str(cluster_env_path))
        mode = cluster_env.resolve_registration_mode(env)
        # Local mode, plan, first run: the prerequisites are not installed, so there is no API token yet (LM-PLAN-01).
        first_run = mode == "local" and operation == "plan" and not (env.get("PROXMOX_API_TOKEN") or "").strip()
        cluster_env.validate({**env, "PROXMOX_API_TOKEN": "minted-by-the-prerequisites"} if first_run else env)
        domain = cluster_env.resolve_platform_domain(env)
        environment = cluster_env.resolve_platform_environment(env)
        platform_index = cluster_env.resolve_platform_index(env)
        cluster_env.resolve_route_mode(env)
        cluster_env.resolve_dns_mode(env)
    except cluster_env.EnvFileNotFoundError:
        return fail("cluster_env_invalid", "The cluster env file cannot be read.")
    except cluster_env.ValidationError as exc:
        return fail("platform_domain_invalid" if "PLATFORM_DOMAIN" in str(exc) else "cluster_env_invalid", "The cluster env file is not valid.")
    if platform_index not in SUPPORTED_PLATFORM_INDEXES:
        return fail("cluster_env_invalid", "This PLATFORM_INDEX is not supported by this release: the infrastructure cannot build its addresses.")
    check = index_check(env, proxmox, platform_index)
    if check is not None and check["state"] == "mismatch":
        message, remedy = _mismatch_text(check)
        return fail("platform_index_mismatch", f"{message} {remedy}")
    unverified = ([{"code": "platform_index_unverified", "message": _UNVERIFIED.format(reason=check["reason"])}]
                  if check is not None else [])
    if domain is None:
        return fail("platform_domain_missing", "PLATFORM_DOMAIN is not set in the cluster env file.")
    code, validation = _validate(manifest, cluster_env_path)
    effective = validation.get("effective") or {}
    slug = effective.get("slug") if isinstance(effective.get("slug"), str) else None
    if code in (1, 2, 3):
        return _finish_plan(_plan_result(operation, slug, environment, code, validation, None, [], []), fmt, out)
    try:
        where = _Where(manifest, cluster_env_path, repo_root, slug)
    except mloc.LocationError as exc:
        return fail(exc.code, str(exc), 2, slug, environment, validation)
    manifest_rel, cluster_env_rel = where.playbook_manifest, where.cluster_env_arg
    warnings: list[dict[str, Any]] = []
    platform = _platform_view(env, proxmox)
    adoption = (_adoption_preview(repo_root, effective, environment, env, adopt_check)
                if operation == "plan" and adopt_check is not None else None)
    # apply adopts a legacy service or stops on it; it never installs it, so the local preview does not list it as an install
    decided = {s["service"] for s in (adoption or {}).get("services", []) if s["decision"] in ("adopt", "unadoptable")}

    def finish(result: dict[str, Any]) -> int:
        if adoption is not None:
            result["adoption_preview"] = adoption
            for entry in adoption["services"]:
                if entry["blocks_apply"] and not any(w.get("code") == "platform_service_unadoptable"
                                                     and (w.get("context") or {}).get("service") == entry["service"] for w in result["warnings"]):
                    result["warnings"] = [*result["warnings"], _unadoptable_warning(entry, cluster_env_rel)]
        for warning in unverified:
            if not any(w.get("code") == warning["code"] for w in result["warnings"]):
                result["warnings"] = [*result["warnings"], warning]
        for node, inventory in cl.partial_nodes(cc.load_graph(), repo_root):  # an install that started and did not finish
            if not any(w.get("code") == "platform_service_partial" and (w.get("context") or {}).get("service") == node
                       for w in result["warnings"]):
                result["warnings"] = [*result["warnings"], {
                    "code": "platform_service_partial",
                    "message": (f"{node} is partly installed: {inventory} exists but its completion marker does not, so its install did "
                                "not finish. apply --install-missing finishes it on its existing guests."),
                    "context": {"service": node, "inventory": inventory}}]
        for node, inventory in cl.legacy_nodes(cc.load_graph(), repo_root):  # an earlier release's install: apply adopts it if healthy
            if not any(w.get("code") == "platform_service_legacy" and (w.get("context") or {}).get("service") == node
                       for w in result["warnings"]):
                result["warnings"] = [*result["warnings"], {
                    "code": "platform_service_legacy",
                    "message": (f"{node} was installed without a completion marker ({inventory}; an earlier release, or by hand). apply "
                                "adopts it after its health checks, without reinstalling it."),
                    "context": {"service": node, "inventory": inventory}}]
        if platform is not None:
            result["platform"] = platform
            iso = platform["isolation"]
            if iso["state"] == "update" and not any(w.get("code") == "isolation_rule_update" for w in result["warnings"]):
                result["warnings"] = [*result["warnings"], {
                    "code": "isolation_rule_update",
                    "message": ("The cross-project isolation rule covers less than every project VLAN (100 to 254); apply updates it in place "
                                "(security fix: VLANs 128 to 254 were not isolated)."),
                    "context": {"current": ",".join(iso["current"] or [])[:150]}}]
        if operation == "plan" and mode == "local" and workstation_preflight is not None:
            dns_needed = ci.dns_step_expected(effective, cc.load_graph(), environment, repo_root)
            for problem in ci.workstation_preflight(workstation_preflight, env, dns_needed=dns_needed,
                                                    route_probe=route_probe or ci.default_route_probe):
                if not any(w.get("code") == problem["code"] for w in result["warnings"]):
                    result["warnings"] = [*result["warnings"], {
                        "code": problem["code"], "message": problem["message"],
                        "context": {**problem["context"], "command": problem["command"]}}]
        if operation == "status" and workstation_check is not None:
            try:
                view = workstation_check(env)
                result["workstation"] = {"route": view["route"], "ssh_pin": view["ssh_pin"], "dns": view["dns"], "helper": view["helper"]}
            except ValueError as exc:  # no Proxmox host address in the env file
                result["workstation"] = {"error": str(exc)[:300]}
        if operation == "status" and address_check is not None:
            plan_view = address_check(env, platform_index)
            result["platform"] = {**(result.get("platform") or {}), "address_plan": plan_view}
            if plan_view.get("duplicate_gateway") == "found":
                result["warnings"] = [*result["warnings"], {
                    "code": "address_plan_collision",
                    "message": (f"Another device answers for this platform's gateway {chf.derivation.gateway_ip(20, platform_index)} on VLAN 20 "
                                f"({', '.join(plan_view.get('macs') or [])[:120]}): most likely another platform with the same PLATFORM_INDEX on a "
                                "shared VLAN 20. Give each platform its own index (and domain).")}]
        return _finish_plan(result, fmt, out)
    held = lock_mod.probe(state_dir)
    lock = None
    if operation == "status" and update_handoff:
        lock = lock_mod.ApplyLock(state_dir, slug, "status")
        try:
            lock.acquire(lock_timeout)
        except lock_mod.LockError as exc:
            return finish(_plan_result(operation, slug, environment, 2, validation, None, [],
                                             [{"code": "usage_error", "message": f"{exc.code}: another apply holds the lock; --update-handoff needs it.",
                                               "context": {k: str(v) for k, v in exc.context.items()}}]))
    elif held is not None:
        warnings.append({"code": "apply_in_progress", "message": "An apply holds the lock; what this reads may be changing.",
                         "context": {k: str(v) for k, v in held.items()}})
    snapshot = None
    try:
        handoff_path = repo_root / where.loc.handoff_rel
        local = None
        if operation == "plan" and mode == "local":  # LM-PLAN-01: what apply --install-missing would do first, read-only
            try:
                local = ci.preview(repo_root=repo_root, effective=effective, cluster_env_path=cluster_env_path, cluster_env_rel=cluster_env_rel,
                                   environment=environment, proxmox=proxmox, today=today, assume_present=decided)
            except cl.LocalError as exc:
                return finish(_plan_result(operation, slug, environment, exc.exit_code, validation, None, warnings,
                                                 [{"code": exc.code, "message": str(exc)[:300], "context": dict(exc.context)}]))
            if local["installs"] or local["registration"]["would_register"]:
                observed = ci.absent_observation(effective, local["registration"]["vlan_id"])
                result = _plan_result(operation, slug, environment, 0, validation, cp.compute(effective, observed, slug, operation), warnings, [])
                return finish({**result, "local": local, "registration_mode": mode})
        if update_handoff:
            try:
                existing = yaml.safe_load(handoff_path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                return fail("handoff_unreadable", "There is no readable handoff file to update; run apply first.", 2, slug, environment, validation)
            if ch.validate(existing):
                return fail("handoff_unreadable", "The handoff file does not match its schema; run apply again.", 2, slug, environment, validation)
            if existing["manifest"]["sha256"] != hashlib.sha256(manifest.read_bytes()).hexdigest():
                return fail("handoff_stale", "The manifest changed after the handoff was written; run apply.", 2, slug, environment, validation)
        facts_dir = state_dir / "facts"
        facts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        facts_path = Path(tempfile.mkstemp(prefix="facts-", suffix=".json", dir=facts_dir)[1])
        observed_path = Path(tempfile.mkstemp(prefix="observed-", suffix=".json", dir=facts_dir)[1])
        facts_path.unlink()
        observed_path.unlink()
        retry = where.retry()
        snapshot = mloc.snapshot(where.loc, repo_root)  # an external manifest: the playbook reads a snapshot, never the clone copy
        rc = runner(playbook_argv(slug, snapshot, cluster_env_rel, str(facts_path), retry, action=operation, observed_out=str(observed_path)),
                    environ, [], repo_root)
        facts = _read_facts(facts_path)
        try:
            observed = json.loads(observed_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            observed = None
        for path in (facts_path, observed_path):
            with contextlib.suppress(OSError):
                path.unlink()
        exit_code = res.map_exit(facts=facts, ansible_rc=rc)
        errors: list[dict[str, Any]] = []
        if exit_code == 7:
            return fail("slug_not_registered", f"The slug '{slug}' is not registered.", 7, slug, environment, validation)
        if exit_code in (4, 8):
            for block, items in (facts.get("preflight_errors") or {}).items():
                for item in items:
                    errors.append({"code": item["code"], "message": item["message"][:300], "context": {"service": str((item.get("context") or {}).get("service")),
                                                                                                    "required_by": block}})
            if operation == "status":  # drift is data: the blocks that need the service are unknown, status still exits 0 (AP-DEG-03)
                computed = cp.compute(effective, {}, slug, operation)
                for b in computed["blocks"]:
                    b["state"], b["detail"] = "unknown", f"{errors[0]['code']}: {errors[0]['context']['service']}" if errors else "unknown"
                return finish(_plan_result(operation, slug, environment, 0, validation, computed, warnings, errors))
            return finish(_plan_result(operation, slug, environment, exit_code, validation, None, warnings, errors))
        if exit_code != 0 or observed is None:
            return fail("internal_error", "The readers ended without a readable result.", 9, slug, environment, validation)
        computed = cp.compute(effective, observed, slug, operation)
        if update_handoff:
            probe_status = (observed.get("expose") or {}).get("probe_status")
            if probe_status is None:
                return fail("handoff_unreadable", "The expose route could not be probed; nothing was changed.", 2, slug, environment, validation)
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            try:
                promoted = ch.promote_expose(existing, int(probe_status), now, now)
                ch.write_atomic(handoff_path, promoted)
            except (ch.HandoffError, ch.HandoffWriteError) as exc:
                return fail("handoff_unreadable", str(exc)[:300], 2, slug, environment, validation)
            if where.loc.external and not _copy_handoff(where.loc, repo_root):  # AS-MAN-03
                return fail("handoff_unreadable", "The handoff copy beside the manifest could not be written.", 2, slug, environment, validation)
        result = _plan_result(operation, slug, environment, 0, validation, computed, warnings, errors)
        return finish({**result, "local": local, "registration_mode": mode} if local is not None else result)
    finally:
        mloc.discard(snapshot, repo_root)
        if lock is not None:
            lock.release()


def run_refresh(manifest_arg: str, cluster_env_arg: str, fmt: str = "text", lock_timeout: float = DEFAULT_LOCK_TIMEOUT, *, out=None,
                runner: Runner = default_runner, state_dir: Path = STATE_DIR, repo_root: Path = REPO_ROOT,
                environ: Mapping[str, str] | None = None) -> int:
    """``refresh-credential`` (AP-CRED-03). Takes the lock. The child gets NO OPENBAO_ADMIN_TOKEN in its environment and the
    playbook path reads no admin token: the project's refresh token is the only credential used."""
    mode: str | None = None
    out = out or sys.stdout
    environ = {k: v for k, v in dict(os.environ if environ is None else environ).items() if k != "OPENBAO_ADMIN_TOKEN"}
    manifest = mloc.resolve_arg(manifest_arg, repo_root)
    cluster_env_path = mloc.resolve_arg(cluster_env_arg, repo_root)

    def finish(exit_code, *, slug=None, env=None, validation=None, errors=()):
        return _finish(res.build_result(registration_mode=mode, slug=slug, environment=env, exit_code=exit_code, validation=validation, facts=None, handoff_path=None,
                                        handoff_written=False, handoff_result=None, errors=list(errors), action="refresh-credential"), fmt, out)

    if not manifest.is_file():
        return finish(2, errors=[res.error_object("file_unreadable", "The manifest file cannot be read.", retryable=False)])
    try:
        env = cluster_env.load_env_file(str(cluster_env_path))
        environment = cluster_env.resolve_platform_environment(env)
        mode = cluster_env.resolve_registration_mode(env)
        tls_skip = str(env.get("OPENBAO_TLS_SELF_SIGNED", "")).strip().strip('"').lower() in ("true", "1", "yes")
        del env  # only the environment name and the TLS opt-in are used; nothing else from the file is kept
    except (cluster_env.EnvFileNotFoundError, cluster_env.ValidationError):
        return finish(2, errors=[res.error_object("cluster_env_invalid", "The cluster env file cannot be read or is not valid.", retryable=False)])
    code, validation = _validate(manifest, cluster_env_path)
    effective = validation.get("effective") or {}
    slug = effective.get("slug") if isinstance(effective.get("slug"), str) else None
    if code in (1, 2, 3):
        return finish(code, slug=slug, env=environment, validation=validation)
    try:
        where = _Where(manifest, cluster_env_path, repo_root, slug)
    except mloc.LocationError as exc:
        return finish(2, slug=slug, env=environment, validation=validation,
                      errors=[res.error_object(exc.code, str(exc), retryable=False, context=exc.context)])
    cluster_env_rel = where.cluster_env_arg
    lock = lock_mod.ApplyLock(state_dir, slug, "refresh-credential")
    try:
        lock.acquire(lock_timeout)
    except lock_mod.LockError as exc:
        return finish(6, slug=slug, env=environment, validation=validation,
                      errors=[res.error_object(exc.code, "Another apply holds the lock.", retryable=True, remedy_kind="retry",
                                               description="Wait for the other run to finish, then run this command again.", context=exc.context)])
    snapshot = None
    try:
        facts_dir = state_dir / "facts"
        facts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        facts_path = Path(tempfile.mkstemp(prefix="facts-", suffix=".json", dir=facts_dir)[1])
        facts_path.unlink()
        retry = where.retry("refresh-credential")
        snapshot = mloc.snapshot(where.loc, repo_root)
        argv = playbook_argv(slug, snapshot, cluster_env_rel, str(facts_path), retry, action="refresh-credential",
                             extra_vars={"consumer_cr_tls_self_signed": "true" if tls_skip else "false"})
        rc = runner(argv, environ, [lock.fileno()], repo_root)
        facts = _read_facts(facts_path)
        with contextlib.suppress(OSError):
            facts_path.unlink()
        exit_code = res.map_exit(facts=facts, ansible_rc=rc)
        errors: list[dict[str, Any]] = []
        if exit_code == 7:
            errors.append(_not_registered_error(slug, where.register(), repo_root))
        elif exit_code == 5 and facts and facts.get("outcome_hint") == "credential_refresh_unavailable":
            errors.append(res.error_object("credential_refresh_unavailable", "The refresh token is absent, expired or denied.", retryable=False,
                                           remedy_kind="operator",
                                           description="Run apply for the project; it recreates the refresh token when the platform-admin "
                                                       "policy has the refresh-* grants. The admin token is never used as a fallback."))
        elif exit_code in (5, 9):
            errors.append(res.error_object("run_failed" if exit_code == 5 else "internal_error", "The refresh did not finish.", retryable=True,
                                           remedy_kind="retry", command=retry, description="Fix the cause shown above, then run this again."))
        return finish(exit_code, slug=slug, env=environment, validation=validation, errors=errors)
    finally:
        mloc.discard(snapshot, repo_root)
        lock.release()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="consumer_apply.py", description="Apply a consumer manifest to the platform.")
    parser.add_argument("action", choices=["apply", "plan", "status", "register", "refresh-credential", "deploy"])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--cluster-env", required=True)
    parser.add_argument("--format", choices=["text", "json"], default="text")
    parser.add_argument("--lock-timeout", type=float, default=DEFAULT_LOCK_TIMEOUT)
    parser.add_argument("--update-handoff", action="store_true", help="status only: rewrite the expose status of the handoff file.")
    parser.add_argument("--wait", type=float, default=0, help="register only: seconds to wait for the merge.")
    parser.add_argument("--install-missing", action="store_true",
                        help="apply (local mode): install the platform services the manifest needs first, the prerequisites included.")
    parser.add_argument("--stop-after", metavar="NAME", default=None,
                        help="apply --install-missing, local mode: install in the usual order up to and including NAME "
                             f"({', '.join(ci.STOP_POINTS)}), then stop without the apply playbook (outcome stopped_after_install).")
    parser.add_argument("--install-timeout", type=float, default=ci.DEFAULT_INSTALL_TIMEOUT, help="apply: seconds per install (default 2700).")
    parser.add_argument("--no-prompt", action="store_true",
                        help="apply: accepted for compatibility and changes nothing, as PUDDING_NONINTERACTIVE=1: apply never asks for a password.")
    import consumer_deploy as cdep  # noqa: PLC0415 (agent-skill AS-DEP: deploy imports the launcher, so the launcher imports it late)
    cdep.add_arguments(parser)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if args.update_handoff and args.action != "status":
        print("--update-handoff is a status option", file=sys.stderr)
        return 2
    if args.action == "deploy":
        return cdep.from_args(args)
    if args.compose and args.action != "deploy":
        print("--compose is a deploy option", file=sys.stderr)
        return 2
    if args.action == "refresh-credential":
        return run_refresh(args.manifest, args.cluster_env, args.format, args.lock_timeout)
    if args.action == "register":
        return run_register(args.manifest, args.cluster_env, args.format, args.wait, args.lock_timeout)
    if args.action in ("plan", "status"):
        return run_read(args.action, args.manifest, args.cluster_env, args.format, args.update_handoff, args.lock_timeout,
                        address_check=apc.check if args.action == "status" else None,
                        adopt_check=sa.default_run if args.action == "plan" else None,
                        workstation_check=wn.Workstation().status if args.action == "status" else None,
                        workstation_preflight=wn.Workstation() if args.action == "plan" else None)
    if args.install_missing and args.action != "apply":
        print("--install-missing is an apply option", file=sys.stderr)
        return 2
    if args.no_prompt and args.action != "apply":
        print("--no-prompt is an apply option", file=sys.stderr)
        return 2
    if args.stop_after is not None and args.action != "apply":
        print("--stop-after is an apply option", file=sys.stderr)
        return 2
    return run_apply(args.manifest, args.cluster_env, args.format, args.lock_timeout, install_missing=args.install_missing,
                     install_timeout=args.install_timeout, no_prompt=args.no_prompt, stop_after=args.stop_after)


if __name__ == "__main__":
    sys.exit(main())
