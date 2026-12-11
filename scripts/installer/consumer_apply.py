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
import consumer_handoff as ch
import consumer_handoff_facts as chf
import consumer_install as ci
import consumer_local as cl
import consumer_manifest as cm
import consumer_manifest_location as mloc
import consumer_plan as cp
import consumer_policy
import consumer_register as creg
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
                  observed_out: str = "", extra_vars: Mapping[str, str] | None = None) -> list[str]:
    """The fixed playbook argument list (AP-IN-01). Paths and names only. `clean_slate=false` is explicit (AP-CS-01)."""
    extra = ["-e", f"consumer_observed_out={observed_out}"] if observed_out else []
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


def _read_facts(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if res.facts_are_valid(data) else None


def _write_preflight_handoff(*, slug: str, effective: Mapping[str, Any], facts: Mapping[str, Any], exit_code: int, environment: str,
                             domain: str, manifest_rel: str, manifest_abs: Path, handoff_path: Path, retry: str, cluster_env_rel: str,
                             probe: Callable[..., Any]) -> bool:
    """Write the handoff of a run that stopped before the playbook mutated anything: exit 4 or 8 (HO-ERR-06, AP-DEG-03)."""
    try:
        sha = hashlib.sha256(manifest_abs.read_bytes()).hexdigest()
        record = {
            "slug": slug, "vlan_id": facts.get("vlan_id") or 0, "environment": environment, "platform_domain": domain,
            "manifest": {"path": manifest_rel, "schema_version": effective.get("schema_version", 1), "sha256": sha},
            "effective": dict(effective), "preflight_errors": facts.get("preflight_errors") or {}, "exit_code": exit_code,
            "retry_command": retry, "cluster_env_file": cluster_env_rel, "recorded": {}, "failed_phase": "preflight",
            "platform_probes": probe(environment, (REPO_ROOT / ".pki" / "platform-root-ca.pem").exists()),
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


def _register_locally(repo_root: Path, effective: Mapping[str, Any], env: Mapping[str, str], proxmox, today) -> dict[str, Any]:
    """Local mode: read the cluster, decide, write (consumer_local). Returns the result's ``registration`` object."""
    cluster = cl.read_cluster(proxmox(env))
    plan = cl.plan_registration(repo_root, effective, cluster, today=today)
    registration = cl.apply_registration(repo_root, plan)
    registration["paths"] = list(cl.paths_written(plan))
    return registration


def _local_error(exc: "cl.LocalError", slug: str, register_cmd: str, retry: str, repo_root: Path) -> dict[str, Any]:
    if exc.code == "slug_not_registered":
        return _not_registered_error(slug, register_cmd, repo_root)
    if exc.code == "vlan_in_use":
        return res.error_object("vlan_in_use", str(exc), retryable=False, remedy_kind="operator", context=exc.context,
                                description="The VLAN this clone's registry gives the project already holds another project's guests on the "
                                            "cluster, so this clone's projects.yaml is behind the cluster (for example a fresh clone). Restore "
                                            "projects.yaml from the clone that created those guests. Nothing was changed.")
    if exc.code == "platform_service_unreachable":
        return res.error_object("platform_service_unreachable", str(exc), retryable=True, remedy_kind="retry", command=retry,
                                context=exc.context, description="Check that the Proxmox API answers with the token of the cluster env "
                                                                 "file, then run this command again. Nothing was changed.")
    return res.error_object(exc.code, str(exc), retryable=False, remedy_kind="operator", context=exc.context,
                            description="No VLAN id is left for a new project. Ask the platform operator.")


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


def run_register(manifest_arg: str, cluster_env_arg: str, fmt: str = "text", wait: float = 0, lock_timeout: float = DEFAULT_LOCK_TIMEOUT, *,
                 out=None, gitlab: "creg.GitLab | None" = None, state_dir: Path = STATE_DIR, repo_root: Path = REPO_ROOT,
                 environ: Mapping[str, str] | None = None, today=None, sleep=time.sleep, clock=time.monotonic,
                 update_checkout=None, proxmox: Callable[[Mapping[str, str]], Any] = pr.ProxmoxRead) -> int:
    """``register`` (AP-REG-01 to AP-REG-09). Contacts GitLab only. Takes the lock only for the final checkout update."""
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
    if mode == "local":  # consumer-local-mode LM-REG-06: the same local registration as apply, under the lock
        lock = lock_mod.ApplyLock(state_dir, slug, "register")
        try:
            lock.acquire(lock_timeout)
        except lock_mod.LockError as exc:
            return finish(6, slug=slug, env=environment, validation=validation,
                          errors=[res.error_object(exc.code, "Another apply holds the lock.", retryable=True, remedy_kind="retry",
                                                   description="Wait for the other run to finish, then run this command again.",
                                                   context=exc.context)])
        try:
            registration = _register_locally(repo_root, effective, env, proxmox, today)
        except cl.LocalError as exc:
            return finish(exc.exit_code, slug=slug, env=environment, validation=validation,
                          errors=[_local_error(exc, slug, where.register(), where.register(), repo_root)])
        finally:
            lock.release()
        return finish(0, slug=slug, env=environment, validation=validation, registration=registration)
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
              sudo_ok: Any = ci.default_sudo_ok, interactive: bool | None = None) -> int:
    """The whole ``apply`` action. Returns the process exit code. Every collaborator is injectable for the offline tests."""
    mode: str | None = None
    out = out or sys.stdout
    environ = dict(os.environ if environ is None else environ)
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
    except cluster_env.EnvFileNotFoundError:
        return _cannot_run("cluster_env_invalid", "The cluster env file cannot be read.", fmt, out)
    except cluster_env.ValidationError as exc:
        text = str(exc)
        code = "platform_domain_invalid" if "PLATFORM_DOMAIN" in text else "cluster_env_invalid"
        return _cannot_run(code, text.splitlines()[0][:200] if code == "platform_domain_invalid" else "The cluster env file is not valid.", fmt, out)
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
        if mode == "local":  # consumer-local-mode: prerequisites, route, registration, installs; under the lock, before the playbook
            try:
                prepared = ci.prepare(repo_root=repo_root, effective=effective, cluster_env_path=cluster_env_path,
                                      cluster_env_rel=cluster_env_rel, environment=environment, install_missing=install_missing, retry=retry,
                                      environ=environ, pass_fds=[lock.fileno()], proxmox=proxmox, installer=installer,
                                      route_probe=route_probe, sudo_ok=sudo_ok, interactive=interactive, timeout=install_timeout, today=today)
                registration, installs = prepared["registration"], prepared["installs"]
            except cl.LocalError as exc:
                return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=exc.exit_code,
                                                validation=validation, facts=None, handoff_path=None, handoff_written=False,
                                                handoff_result=None, errors=[_local_error(exc, slug, where.register(), retry,
                                                                                          repo_root)]), fmt, out)
            except ci.InstallStop as exc:
                err = res.error_object(exc.code, str(exc), retryable=exc.retryable,
                                       remedy_kind="retry" if exc.code in ("run_failed", "missing_platform_service") and exc.command
                                       and "--install-missing" in exc.command else "operator",
                                       command=exc.command, description=exc.description, context=exc.context)
                return _finish(res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=exc.exit_code,
                                                validation=validation, facts={"mutated": bool(exc.installs)}, handoff_path=None,
                                                handoff_written=False, handoff_result=None, errors=[err], installs=exc.installs), fmt, out)
        if where.loc.external:  # AS-MAN-02: after the local registration (its _TEMPLATE/ copy needs the slug directory absent)
            mloc.write_clone_copy(where.loc, repo_root)
        facts_dir = state_dir / "facts"
        facts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, facts_name = tempfile.mkstemp(prefix="facts-", suffix=".json", dir=facts_dir)
        os.close(fd)
        os.unlink(facts_name)  # the playbook creates it (mode 0600, atomic); an absent file at the end means no readable result
        facts_path = Path(facts_name)
        default_runner.interrupted = False  # type: ignore[attr-defined]
        rc = runner(playbook_argv(slug, manifest_rel, cluster_env_rel, str(facts_path), retry), environ, [lock.fileno()], repo_root)
        interrupted = bool(getattr(default_runner, "interrupted", False))
        facts = _read_facts(facts_path)
        with contextlib.suppress(OSError):
            facts_path.unlink()  # the facts file is deleted after the launcher reads it
        exit_code = res.map_exit(facts=facts, ansible_rc=rc, interrupted=interrupted)
        errors: list[dict[str, Any]] = []
        written = False
        handoff_summary = None
        if exit_code == 4 and mode == "local":  # LM-INS-08: the per-service commands stay in `closure`; one remedy for all of them
            errors.append(res.error_object("missing_platform_service", "The manifest needs platform services that are not installed.",
                                           retryable=False, remedy_kind="retry", command=f"{retry} --install-missing",
                                           description="Run apply with --install-missing: it installs them in order, then applies. The "
                                                       "closure lists each service and its own install command."))
        if exit_code in (4, 8) and facts is not None:
            written = _write_preflight_handoff(slug=slug, effective=effective, facts=facts, exit_code=exit_code, environment=environment, domain=domain,
                                               manifest_rel=manifest_rel, manifest_abs=manifest, handoff_path=handoff_path, retry=retry,
                                               cluster_env_rel=cluster_env_rel, probe=probe)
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
        result = res.build_result(registration_mode=mode, slug=slug, environment=environment, exit_code=exit_code, validation=validation, facts=facts,
                                  handoff_path=handoff_rel if written else None, handoff_written=written, handoff_result=handoff_summary,
                                  errors=errors, closure=_closure_from(facts, exit_code), registration=registration, installs=installs)
        return _finish(result, fmt, out)
    finally:
        lock.release()


def _plan_result(operation: str, slug: str | None, environment: str | None, exit_code: int, validation: Mapping[str, Any] | None,
                 computed: Mapping[str, Any] | None, warnings: list[dict[str, Any]], errors: list[dict[str, Any]]) -> dict[str, Any]:
    return {"result_schema_version": 1, "operation": operation, "slug": slug, "environment": environment, "exit_code": exit_code,
            "validation": validation, "changes": list((computed or {}).get("changes") or []), "orphaned": list((computed or {}).get("orphaned") or []),
            "blocks": list((computed or {}).get("blocks") or []), "applied": False, "warnings": warnings, "errors": errors}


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
        lines += [f"WARNING {w['code']}: {w['message']}" for w in result["warnings"]]
        lines += [f"ERROR {e['code']}: {e['message']}" for e in result["errors"]]
        lines.append(f"OUTCOME: {res.EXIT_OUTCOMES[result['exit_code']]} (exit {result['exit_code']}, applied: false)")
        print("\n".join(lines), file=out)
    return result["exit_code"]


def run_read(operation: str, manifest_arg: str, cluster_env_arg: str, fmt: str = "text", update_handoff: bool = False,
             lock_timeout: float = DEFAULT_LOCK_TIMEOUT, *, out=None, runner: Runner = default_runner, state_dir: Path = STATE_DIR,
             repo_root: Path = REPO_ROOT, environ: Mapping[str, str] | None = None, clock=None,
             proxmox: Callable[[Mapping[str, str]], Any] = pr.ProxmoxRead, today=None) -> int:
    """``plan`` and ``status`` (MC-LIFE-04, MC-LIFE-05). Read-only; ``status --update-handoff`` rewrites only the expose status."""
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
    except cluster_env.EnvFileNotFoundError:
        return fail("cluster_env_invalid", "The cluster env file cannot be read.")
    except cluster_env.ValidationError as exc:
        return fail("platform_domain_invalid" if "PLATFORM_DOMAIN" in str(exc) else "cluster_env_invalid", "The cluster env file is not valid.")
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
    held = lock_mod.probe(state_dir)
    lock = None
    if operation == "status" and update_handoff:
        lock = lock_mod.ApplyLock(state_dir, slug, "status")
        try:
            lock.acquire(lock_timeout)
        except lock_mod.LockError as exc:
            return _finish_plan(_plan_result(operation, slug, environment, 2, validation, None, [],
                                             [{"code": "usage_error", "message": f"{exc.code}: another apply holds the lock; --update-handoff needs it.",
                                               "context": {k: str(v) for k, v in exc.context.items()}}]), fmt, out)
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
                                   environment=environment, proxmox=proxmox, today=today)
            except cl.LocalError as exc:
                return _finish_plan(_plan_result(operation, slug, environment, exc.exit_code, validation, None, warnings,
                                                 [{"code": exc.code, "message": str(exc)[:300], "context": dict(exc.context)}]), fmt, out)
            if local["installs"] or local["registration"]["would_register"]:
                observed = ci.absent_observation(effective, local["registration"]["vlan_id"])
                result = _plan_result(operation, slug, environment, 0, validation, cp.compute(effective, observed, slug, operation), warnings, [])
                return _finish_plan({**result, "local": local, "registration_mode": mode}, fmt, out)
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
                return _finish_plan(_plan_result(operation, slug, environment, 0, validation, computed, warnings, errors), fmt, out)
            return _finish_plan(_plan_result(operation, slug, environment, exit_code, validation, None, warnings, errors), fmt, out)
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
        return _finish_plan({**result, "local": local, "registration_mode": mode} if local is not None else result, fmt, out)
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
    parser.add_argument("--install-timeout", type=float, default=ci.DEFAULT_INSTALL_TIMEOUT, help="apply: seconds per install (default 2700).")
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
        return run_read(args.action, args.manifest, args.cluster_env, args.format, args.update_handoff, args.lock_timeout)
    if args.install_missing and args.action != "apply":
        print("--install-missing is an apply option", file=sys.stderr)
        return 2
    return run_apply(args.manifest, args.cluster_env, args.format, args.lock_timeout, install_missing=args.install_missing,
                     install_timeout=args.install_timeout)


if __name__ == "__main__":
    sys.exit(main())
