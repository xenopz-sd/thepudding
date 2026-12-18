"""``consumer_apply.py deploy``: ship the app's own Compose project to its workload guest (agent-skill AS-DEP-01 to 09).

    ~/venv/devinfra/bin/python scripts/installer/consumer_apply.py deploy --manifest <path> --cluster-env <file> --compose <compose-file> \\
        [--service <name>] [--context <dir>] [--no-git] [--max-context-mb 200] [--health-timeout 300] [--ssh-user <user>] \\
        [--ssh-option <opt>] [--format text|json]

It reads only the handoff and the app's Compose file. It writes ``compose.pudding.yaml``, an override for the app's service with the
platform's values (the rendered secrets file as ``env_file``, the handoff's public values, the CA and the resolver) that leaves out every
key the app's service sets, so the app's file wins. It copies the context (git-aware: ignored files such as ``.env`` stay here) to
``<stack_dir>/src`` on the guest, starts it with Docker Compose, waits for the health path through the platform ingress, and runs the
``status --update-handoff`` step. No secret value passes through it: it checks that the rendered file exists (``test -s``), never reads it.

The pure parts (service selection, the overlay, output filtering, the archive) are separate from the effects, which go through an
injected ``run(argv, **kw)`` like ``subprocess.run``.
"""
from __future__ import annotations
import contextlib
import hashlib
import io
import ipaddress
import json
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import yaml
from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "platform-foundation" / "scripts"))
from netfoundation import derivation  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import platform_ssh  # noqa: E402

__all__ = ["DeployError", "select_service", "published_ports", "derived_env", "overlay", "secret_names", "filter_output", "context_files",
           "build_archive", "remote_script", "wait_healthy", "run_deploy", "validate_result", "platform_block_of", "OVERLAY_NAME"]

HERE = Path(__file__).resolve().parent
SCHEMA = json.loads((HERE / "consumer-deploy-result.schema.json").read_text(encoding="utf-8"))
_VALIDATOR = Draft202012Validator(SCHEMA)
OVERLAY_NAME = "compose.pudding.yaml"
RENDERED = "/opt/compose/{slug}-openbao-agent/rendered/secrets.env"
GUEST_CA = "/etc/pudding/ca.pem"
GUEST_SECRETS = "/run/pudding/secrets.env"
DEFAULT_MAX_CONTEXT_MB = 200
DEFAULT_HEALTH_TIMEOUT = 300.0
OUTCOMES = {0: "succeeded", 1: "invalid_manifest", 2: "cannot_run", 5: "run_failed", 6: "lock_held", 9: "internal_error"}
Run = Callable[..., Any]


class DeployError(Exception):
    def __init__(self, code: str, message: str, exit_code: int = 2, *, retryable: bool = False, kind: str = "fix_input",
                 description: str = "", context: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.code, self.exit_code, self.retryable, self.kind = code, exit_code, retryable, kind
        self.description, self.context = description or message, dict(context or {})


def _run(argv: Sequence[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), capture_output=True, check=False, **kw)  # noqa: S603


# --- pure ------------------------------------------------------------------------------------------------------------------------


def published_ports(service: Mapping[str, Any]) -> set[int]:
    """The host ports a Compose service publishes (short ``"H:C"``, ``"IP:H:C"``, ``"H-H:C"`` not supported; long ``published``)."""
    found: set[int] = set()
    for entry in service.get("ports") or []:
        if isinstance(entry, Mapping):
            with contextlib.suppress(TypeError, ValueError):
                found.add(int(str(entry.get("published")).split("/")[0]))
            continue
        parts = str(entry).split("/")[0].split(":")
        if len(parts) >= 2:
            with contextlib.suppress(ValueError):
                found.add(int(parts[-2]))
    return found


def select_service(compose: Mapping[str, Any], port: int | None, name: str | None = None) -> str:
    """AS-DEP-01: ``--service``, else the only service publishing the backend port (or the only service when there is no expose)."""
    services = compose.get("services") or {}
    if name is not None:
        if name not in services:
            raise DeployError("compose_service_missing", f"The Compose file has no service '{name}'.", context={"candidates": sorted(services)})
        return name
    candidates = sorted(s for s, d in services.items() if port is None or port in published_ports(d or {}))
    if port is None and len(services) == 1:
        return next(iter(services))
    if len(candidates) != 1:
        what = f"publishes port {port}" if port is not None else "is the only service"
        raise DeployError("compose_service_missing", f"No single service {what}; pass --service.",
                          description=f"Name the app's service with --service, and publish \"{port}:{port}\" on it." if port else
                          "Name the app's service with --service.", context={"candidates": candidates or sorted(services)})
    return candidates[0]


def _has_secrets(handoff: Mapping[str, Any]) -> bool:
    return ((handoff.get("services") or {}).get("secrets") or {}).get("status") in ("created", "reused")


def _ca_published(handoff: Mapping[str, Any]) -> str | None:
    bundle = ((handoff.get("platform") or {}).get("pki") or {}).get("ca_bundle")
    return bundle.get("guest_path") if isinstance(bundle, Mapping) else None


def derived_env(handoff: Mapping[str, Any]) -> dict[str, str]:
    """The non-secret variables the overlay sets (design section 3). Documented in the skill's boundary reference."""
    services = handoff.get("services") or {}
    env: dict[str, str] = {}
    for block in ("sso", "object_storage"):
        for item in (services.get(block) or {}).get("public_env") or []:
            env[str(item["env"])] = str(item["value"])
    apps = (services.get("sso") or {}).get("applications") or []
    if len(apps) == 1:
        env["OIDC_CLIENT_ID"] = str(apps[0]["client_id"])
        if apps[0].get("redirect_uris"):
            env["OIDC_REDIRECT_URI"] = str(apps[0]["redirect_uris"][0])
    buckets = (services.get("object_storage") or {}).get("buckets") or []
    for bucket in buckets:
        env[f"S3_BUCKET_{str(bucket['purpose']).upper().replace('-', '_')}"] = str(bucket["name"])
    if len(buckets) == 1:
        env["S3_BUCKET"] = str(buckets[0]["name"])
    if _ca_published(handoff):
        env["SSL_CERT_FILE"] = GUEST_CA
    if _has_secrets(handoff):
        env["PUDDING_SECRETS_FILE"] = GUEST_SECRETS
    return env


def _env_names(service: Mapping[str, Any]) -> set[str]:
    environment = service.get("environment") or {}
    if isinstance(environment, Mapping):
        return set(environment)
    return {str(item).split("=", 1)[0] for item in environment}


def _volume_targets(service: Mapping[str, Any]) -> set[str]:
    targets = set()
    for volume in service.get("volumes") or []:
        if isinstance(volume, Mapping):
            targets.add(str(volume.get("target")))
        else:
            parts = str(volume).split(":")
            targets.add(parts[1] if len(parts) >= 2 else parts[0])
    return targets


def overlay(handoff: Mapping[str, Any], service_name: str, service: Mapping[str, Any]) -> dict[str, Any]:
    """AS-DEP-03: the override for the app's service. Every key the app's service already sets is left out (the app wins)."""
    slug = handoff["slug"]
    rendered = RENDERED.format(slug=slug)
    taken_env, taken_targets = _env_names(service), _volume_targets(service)
    out: dict[str, Any] = {}
    if _has_secrets(handoff):
        out["env_file"] = [rendered]  # appended to the app's own list by Compose
    env = {k: v for k, v in derived_env(handoff).items() if k not in taken_env}
    if env:
        out["environment"] = env
    volumes = []
    guest_ca = _ca_published(handoff)
    if guest_ca and GUEST_CA not in taken_targets:
        volumes.append(f"{guest_ca}:{GUEST_CA}:ro")
    if _has_secrets(handoff) and GUEST_SECRETS not in taken_targets:
        volumes.append(f"{rendered}:{GUEST_SECRETS}:ro")
    if volumes:
        out["volumes"] = volumes
    resolver = (((handoff.get("platform") or {}).get("dns") or {}).get("resolver") or {}).get("host")
    if resolver and "dns" not in service:
        out["dns"] = [resolver]
    return {"services": {service_name: out}}



def platform_block_of(env: Mapping[str, str]) -> str:
    """The platform's address block ``10.<N>.0.0/16`` (platform-address-plan R12). The index comes from the cluster env file only:
    ``PLATFORM_INDEX``, absent = 0 (an env file written before the key existed: legacy), never from a code default."""
    import cluster_env  # noqa: PLC0415

    return derivation.platform_block(cluster_env.resolve_platform_index(dict(env)))


def secret_names(handoff: Mapping[str, Any]) -> set[str]:
    refs = ((handoff.get("services") or {}).get("secrets") or {}).get("app_secret_refs") or []
    return {str(r["env"]) for r in refs if r.get("env")}


def filter_output(text: str, names: set[str], tail: int = 30) -> str:
    """AS-DEP-05: the last lines of a command's output, without any line that names a rendered secret variable."""
    lines = [line for line in (text or "").splitlines() if not any(n in line for n in names)]
    return "\n".join(lines[-tail:])[-1500:]


def context_files(context: Path, *, no_git: bool, run: Run = _run, exclude: Sequence[str] = ()) -> list[str]:
    """AS-DEP-04: git's tracked and untracked-not-ignored files, or (``--no-git``) the tree without ``.git``. Relative POSIX paths."""
    probe = run(["git", "-C", str(context), "rev-parse", "--is-inside-work-tree"])
    if getattr(probe, "returncode", 1) == 0 and not no_git:
        listed = run(["git", "-C", str(context), "ls-files", "-z", "--cached", "--others", "--exclude-standard"])
        if listed.returncode != 0:
            raise DeployError("context_not_git", "git could not list the context's files.", context={"path": str(context)})
        raw = listed.stdout.decode() if isinstance(listed.stdout, bytes) else listed.stdout
        names = [n for n in raw.split("\0") if n and (context / n).is_file()]
    elif no_git:
        names = [p.relative_to(context).as_posix() for p in sorted(context.rglob("*")) if p.is_file() and ".git" not in p.relative_to(context).parts]
    else:
        raise DeployError("context_not_git", "The context is not a git work tree.",
                          description=("Run deploy from a git repository (ignored files stay here), or run it again with --no-git to copy "
                                       "the whole directory (a release unpacked from an archive has no .git)."),
                          context={"path": str(context)})
    return sorted(n for n in names if n not in exclude)


def build_archive(context: Path, files: Sequence[str], overlay_text: str, target: io.BufferedIOBase) -> int:
    """The tar stream: ``src/<files>`` and ``compose.pudding.yaml``. Returns the bytes of the files (not the overlay)."""
    total = 0
    with tarfile.open(fileobj=target, mode="w") as tar:
        for name in files:
            path = context / name
            total += path.stat().st_size
            tar.add(path, arcname=f"src/{name}", recursive=False)
        data = overlay_text.encode()
        info = tarfile.TarInfo(OVERLAY_NAME)
        info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
        tar.addfile(info, io.BytesIO(data))
    return total


def remote_script(stack_dir: str, slug: str, compose_rel: str) -> str:
    """The guest side (AS-DEP-05): unpack beside the running copy, swap, start; on failure restore the previous copy and start it again."""
    project_dir = "src/" + (str(Path(compose_rel).parent) if str(Path(compose_rel).parent) != "." else "")
    compose = ["docker", "compose", "-p", f"{slug}-app", "--project-directory", project_dir.rstrip("/"), "-f", f"src/{compose_rel}",
               "-f", OVERLAY_NAME]
    up = " ".join(shlex.quote(a) for a in compose) + " up -d --build --remove-orphans"
    s = shlex.quote(stack_dir)
    return "\n".join([
        "set -eu",
        f"mkdir -p {s} && cd {s}",
        "rm -rf .incoming .previous && mkdir .incoming",
        "tar -xf - -C .incoming",
        "mkdir .previous",
        "if [ -d src ]; then mv src .previous/src; fi",
        f"if [ -f {OVERLAY_NAME} ]; then mv {OVERLAY_NAME} .previous/{OVERLAY_NAME}; fi",
        f"mv .incoming/src src && mv .incoming/{OVERLAY_NAME} {OVERLAY_NAME} && rmdir .incoming",
        f"if {up}; then rm -rf .previous; exit 0; fi",
        "rc=$?",
        "rm -rf src",
        "if [ -d .previous/src ]; then mv .previous/src src; mv .previous/" + OVERLAY_NAME + " " + OVERLAY_NAME + " 2>/dev/null || true; "
        + up + " >/dev/null 2>&1 || true; fi",
        "rm -rf .previous",
        "exit $rc",
    ])


def wait_healthy(handoff: Mapping[str, Any], ca_file: Path, timeout: float = DEFAULT_HEALTH_TIMEOUT, run: Run = _run,
                 sleep=time.sleep, clock=time.monotonic) -> str:
    """AS-DEP-06: ``healthy``, ``unhealthy`` (answers, never 200) or ``unreachable`` (no HTTP answer during the whole wait)."""
    expose = handoff["services"]["expose"]
    host, ingress = expose["endpoint"]["host"], expose["ingress"]["host"]
    url = f"https://{host}{expose['backend']['health_path']}"
    tls = ["--cacert", str(ca_file)] if ca_file.is_file() else ["-k"]
    deadline, answered = clock() + timeout, False
    while True:
        out = run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10", "--resolve", f"{host}:443:{ingress}", *tls, url])
        code = (out.stdout.decode() if isinstance(out.stdout, bytes) else (out.stdout or "")).strip()
        if code == "200":
            return "healthy"
        answered = answered or (code not in ("", "000"))
        if clock() >= deadline:
            return "unhealthy" if answered else "unreachable"
        sleep(10)


def validate_result(result: Mapping[str, Any]) -> list[str]:
    return [e.message for e in _VALIDATOR.iter_errors(result)]


# --- the action -----------------------------------------------------------------------------------------------------------------


def _error(exc: DeployError, retry: str | None) -> dict[str, Any]:
    return {"code": exc.code, "message": str(exc)[:300], "retryable": exc.retryable,
            "remedy": {"kind": exc.kind, "command": retry if exc.kind == "retry" else None, "description": exc.description[:300]},
            "context": {k: v for k, v in exc.context.items()}}


def _result(slug, exit_code, *, app_url=None, service=None, files=None, health=None, handoff_path=None, updated=False, errors=(),
            retry=None, status=None) -> dict[str, Any]:
    return {"result_schema_version": 1, "action": "deploy", "slug": slug, "exit_code": exit_code, "outcome": OUTCOMES[exit_code],
            "app_url": app_url, "service": service, "files": files, "health": health,
            "handoff": {"path": handoff_path, "updated": updated}, "errors": list(errors), "commands": {"retry": retry, "status": status}}


def _render(result: Mapping[str, Any], fmt: str, out) -> int:
    problems = validate_result(result)
    if problems:
        result = _result(result.get("slug"), 9, errors=[_error(DeployError("internal_error", "The result failed its schema.", 9,
                                                                            context={"reason": problems[0][:150]}), None)])
    if fmt == "json":
        print(json.dumps(result, indent=2), file=out)
    else:
        lines = [f"DEPLOY {result['slug']}: {result['outcome']} (exit {result['exit_code']})"]
        if result["app_url"]:
            lines.append(f"APP {result['app_url']} (health: {result['health']})")
        lines += [f"ERROR {e['code']}: {e['message']}" + (f"\n  {e['remedy']['description']}" if e["remedy"]["description"] else "")
                  for e in result["errors"]]
        print("\n".join(lines), file=out)
    return result["exit_code"]


def run_deploy(manifest_arg: str, cluster_env_arg: str, compose_arg: str, fmt: str = "text", *, service: str | None = None,
               context_arg: str | None = None, no_git: bool = False, max_context_mb: float = DEFAULT_MAX_CONTEXT_MB,
               health_timeout: float = DEFAULT_HEALTH_TIMEOUT, ssh_user: str | None = None, ssh_options: Sequence[str] = (),
               lock_timeout: float = 900.0, out=None, run: Run = _run, sleep=time.sleep, clock=time.monotonic,
               status_step: Callable[..., int] | None = None, repo_root: Path | None = None, state_dir: Path | None = None) -> int:
    """The whole ``deploy`` action (AS-DEP-01 to 09). Every effect goes through ``run`` (ssh, curl, git) or ``status_step``."""
    import cluster_env  # noqa: PLC0415 (the launcher's modules; imported here to keep consumer_apply -> consumer_deploy one-way)
    import consumer_apply as ca  # noqa: PLC0415
    import consumer_apply_lock as lock_mod  # noqa: PLC0415
    import consumer_manifest_location as mloc  # noqa: PLC0415

    out = out or sys.stdout
    repo_root = repo_root or ca.REPO_ROOT
    state_dir = state_dir or ca.STATE_DIR
    manifest = mloc.resolve_arg(manifest_arg, repo_root)
    cluster_env_path = mloc.resolve_arg(cluster_env_arg, repo_root)
    slug = None

    def stop(exc: DeployError, retry=None, **kw) -> int:
        return _render(_result(slug, exc.exit_code, errors=[_error(exc, retry)], retry=retry, **kw), fmt, out)

    if not manifest.is_file():
        return stop(DeployError("file_unreadable", "The manifest file cannot be read."))
    try:
        env = cluster_env.load_env_file(str(cluster_env_path))
        domain = cluster_env.resolve_platform_domain(env)
        block = platform_block_of(env)  # the workstation route's block, for the unreachable-ingress remedy
        del env
    except (cluster_env.EnvFileNotFoundError, cluster_env.ValidationError):
        return stop(DeployError("cluster_env_invalid", "The cluster env file cannot be read or is not valid."))
    if domain is None:
        return stop(DeployError("platform_domain_missing", "PLATFORM_DOMAIN is not set in the cluster env file."))
    code, validation = ca._validate(manifest, cluster_env_path)  # noqa: SLF001 (the launcher's own validator call)
    slug = (validation.get("effective") or {}).get("slug")
    if code in (1, 2, 3) or not isinstance(slug, str):
        return stop(DeployError("invalid_manifest", "The manifest does not validate; run consumer_manifest.py --check.", 1))
    try:
        where = ca._Where(manifest, cluster_env_path, repo_root, slug)  # noqa: SLF001
    except mloc.LocationError as exc:
        return stop(DeployError(exc.code, str(exc), context=exc.context))
    deploy_cmd = f"{where.launch} deploy --manifest {where.cmd_manifest} --cluster-env {where.cmd_env} --compose {mloc.display(Path(compose_arg).resolve())}"
    status_cmd = f"{where.launch} status --manifest {where.cmd_manifest} --cluster-env {where.cmd_env} --update-handoff"

    # --- the handoff: present, applied and not stale (AS-DEP-02) ---
    handoff_path = repo_root / where.loc.handoff_rel
    try:
        handoff = yaml.safe_load(handoff_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return stop(DeployError("handoff_missing", "There is no readable handoff; run apply first.", description="Run apply, then deploy."))
    if not isinstance(handoff, dict) or (handoff.get("manifest") or {}).get("sha256") != hashlib.sha256(manifest.read_bytes()).hexdigest():
        return stop(DeployError("handoff_stale", "The manifest changed after the last apply.", description="Run apply, then deploy."))
    services = handoff.get("services") or {}
    workload = services.get("workload") or {}
    if workload.get("status") not in ("created", "reused") or workload.get("ready") is not True:
        return stop(DeployError("workload_not_ready", "The handoff has no ready workload guest.",
                                description="Add workload (enabled: true) to the manifest and run apply until workload is ready."))
    user = ssh_user or ((workload.get("access") or {}).get("ssh") or {}).get("user")
    if not user:
        return stop(DeployError("ssh_user_unknown", "The handoff gives no SSH user for the workload guest.",
                                description="Ask the user which account to use and pass --ssh-user."))
    target = f"{user}@{workload['access']['ssh']['host']}"
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", *platform_ssh.known_hosts_options(target),
           *[o for opt in ssh_options for o in ("-o", opt)], target]

    # --- the app's Compose file and context ---
    compose_path = Path(compose_arg).expanduser().resolve()
    context = Path(context_arg).expanduser().resolve() if context_arg else compose_path.parent
    try:
        compose_rel = compose_path.relative_to(context).as_posix()
    except ValueError:
        return stop(DeployError("compose_outside_context", "The Compose file is not inside the context directory.",
                                context={"path": str(compose_path)}))
    try:
        compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        if not isinstance(compose, dict) or not isinstance(compose.get("services"), dict) or not compose["services"]:
            raise ValueError("no services")
    except (OSError, yaml.YAMLError, ValueError) as exc:
        return stop(DeployError("compose_invalid", f"The Compose file cannot be used: {str(exc)[:150]}", context={"path": str(compose_path)}))
    expose = services.get("expose") if (services.get("expose") or {}).get("status") in ("created", "reused", "pending") else None
    port = int(expose["backend"]["port"]) if expose else None
    try:
        name = select_service(compose, port, service)
        overlay_text = "# Written by consumer_apply.py deploy from the handoff. The app's own Compose file wins on every key.\n" + yaml.safe_dump(
            overlay(handoff, name, compose["services"][name] or {}), sort_keys=False)
        handoff_copy = where.loc.handoff_copy
        exclude = [handoff_copy.relative_to(context).as_posix()] if handoff_copy and handoff_copy.is_relative_to(context) else []
        files = context_files(context, no_git=no_git, run=run, exclude=exclude)
    except DeployError as exc:
        return stop(exc)
    size = sum((context / f).stat().st_size for f in files)
    if size > max_context_mb * 1024 * 1024:
        return stop(DeployError("context_too_large", f"The context holds {size // (1024 * 1024)} MB, above the limit of {max_context_mb:g} MB.",
                                description="Ignore build output in .gitignore, choose a smaller --context, or raise --max-context-mb.",
                                context={"limit": str(max_context_mb)}))
    names = secret_names(handoff)

    # --- under the lock: preconditions on the guest, ship, start, health ---
    lock = lock_mod.ApplyLock(state_dir, slug, "deploy")
    try:
        lock.acquire(lock_timeout)
    except lock_mod.LockError as exc:
        return stop(DeployError(exc.code, "Another apply holds the lock.", 6, retryable=True, kind="retry",
                                description="Wait for the other run to finish, then run this command again."), deploy_cmd)
    try:
        if _has_secrets(handoff):
            probe = run([*ssh, f"test -s {shlex.quote(RENDERED.format(slug=slug))}"])
            if probe.returncode != 0:
                return stop(DeployError("secrets_not_rendered", "The rendered secrets file is missing or empty on the guest.", 2,
                                        retryable=True, kind="retry",
                                        description="The platform's sidecar has not rendered the secrets yet. Wait a minute and run deploy again; "
                                                    "if it stays, run apply (the credential may have expired: refresh-credential)."), deploy_cmd)
        with tempfile.TemporaryFile() as archive:
            build_archive(context, files, overlay_text, archive)
            archive.seek(0)
            shipped = run([*ssh, remote_script(workload["stack_dir"], slug, compose_rel)], stdin=archive)
        files_doc = {"count": len(files), "bytes": size}
        if shipped.returncode != 0:
            err = shipped.stderr.decode(errors="replace") if isinstance(shipped.stderr, bytes) else (shipped.stderr or "")
            return stop(DeployError("deploy_failed", "Copying or starting the Compose project failed.", 5, retryable=True, kind="retry",
                                    description="Fix the cause in context.output (the app's build or Compose file), then run deploy again.",
                                    context={"output": filter_output(err, names)}), deploy_cmd, service=name, files=files_doc)
        health = "skipped"
        if expose:
            ca_rel = ((handoff.get("platform") or {}).get("pki") or {}).get("ca_bundle") or {}
            ca_file = repo_root / ca_rel["control_node_path"] if ca_rel.get("control_node_path") else repo_root / ".pki" / "platform-root-ca.pem"
            health = wait_healthy(handoff, ca_file, health_timeout, run=run, sleep=sleep, clock=clock)
            if health == "unreachable":
                return stop(DeployError("ingress_unreachable", "The platform ingress did not answer from this workstation.", 2,
                                        description=f"The workstation must reach {block} through the Proxmox host (no VPN or other route over "
                                                    "that range). Run apply once: it reports workstation_route_missing with the route command."),
                            deploy_cmd, service=name, files=files_doc, health=health, app_url=expose.get("url"))
            if health == "unhealthy":
                project = ["docker", "compose", "-p", f"{slug}-app"]
                diag = run([*ssh, " ".join(project + ["ps"]) + "; " + " ".join(project + ["logs", "--tail", "50", shlex.quote(name)])])
                text = diag.stdout.decode(errors="replace") if isinstance(diag.stdout, bytes) else (diag.stdout or "")
                return stop(DeployError("health_timeout", f"{expose['backend']['health_path']} did not answer 200 within {health_timeout:g} s.", 5,
                                        retryable=True, kind="retry",
                                        description=f"Make the app listen on 0.0.0.0:{port} and answer {expose['backend']['health_path']} with 200; "
                                                    "context.output has the service's last log lines.",
                                        context={"output": filter_output(text, names)}),
                            deploy_cmd, service=name, files=files_doc, health=health, app_url=expose.get("url"))
    finally:
        lock.release()

    # --- the handoff (AS-DEP-07): the status step takes the lock itself ---
    updated = False
    if expose:
        step = status_step or (lambda: ca.run_read("status", str(manifest), str(cluster_env_path), "json", True, lock_timeout,
                                                   out=io.StringIO(), repo_root=repo_root, state_dir=state_dir))
        if step() != 0:
            return stop(DeployError("status_update_failed", "The app answers, but the handoff could not be updated.", 5, retryable=True,
                                    kind="retry", description="Run the status command in commands.status."), status_cmd, service=name,
                        files=files_doc, health=health, app_url=expose.get("url"), handoff_path=where.loc.handoff_rel)
        updated = True
    return _render(_result(slug, 0, app_url=(expose or {}).get("url"), service=name, files=files_doc, health=health,
                           handoff_path=where.loc.handoff_rel, updated=updated, retry=deploy_cmd, status=status_cmd), fmt, out)


def add_arguments(parser) -> None:
    group = parser.add_argument_group("deploy")
    group.add_argument("--compose", help="deploy: the app's Compose file.")
    group.add_argument("--service", help="deploy: the app's service (default: the only one publishing the backend port).")
    group.add_argument("--context", help="deploy: the directory copied to the guest (default: the Compose file's directory).")
    group.add_argument("--no-git", action="store_true", help="deploy: copy the whole context, not only git's tracked and unignored files.")
    group.add_argument("--max-context-mb", type=float, default=DEFAULT_MAX_CONTEXT_MB, help="deploy: refuse a larger context (default 200).")
    group.add_argument("--health-timeout", type=float, default=DEFAULT_HEALTH_TIMEOUT, help="deploy: seconds to wait for health (default 300).")
    group.add_argument("--ssh-user", help="deploy: the guest account when the handoff gives none.")
    group.add_argument("--ssh-option", action="append", default=[], help="deploy: an extra ssh -o option (repeatable).")


def from_args(args) -> int:
    if not args.compose:
        print("deploy needs --compose", file=sys.stderr)
        return 2
    return run_deploy(args.manifest, args.cluster_env, args.compose, args.format, service=args.service, context_arg=args.context,
                      no_git=args.no_git, max_context_mb=args.max_context_mb, health_timeout=args.health_timeout, ssh_user=args.ssh_user,
                      ssh_options=args.ssh_option, lock_timeout=args.lock_timeout)

