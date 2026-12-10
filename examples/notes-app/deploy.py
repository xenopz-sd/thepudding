#!/usr/bin/env python3
"""Deploy the notes app onto its ready workload guest and create its first user (quick-start-simplification QS-APP-02 to 04).

    ~/venv/devinfra/bin/python examples/notes-app/deploy.py --slug notes --cluster-env cluster.dev.env

Run it after ``consumer_apply.py apply`` exited 0. It reads ``infra/projects/<slug>/consumer-handoff.yml`` and only that:

1. writes the Compose project: the app image built on the guest from this directory, the sidecar-rendered secrets file as
   ``env_file`` (``DATABASE_URL``, the S3 key, the OIDC client secret: the values never pass through this script), the public values
   of the handoff, the platform CA, and the platform resolver;
2. copies it to the guest's stack directory over SSH and starts it (``docker compose up -d --build``);
3. waits for ``https://<host>.<domain>/healthz`` through the platform ingress (bounded);
4. creates the app user with the role ``editor`` (``scripts/installer/zitadel_app_user.py``). The password comes from a prompt (no
   echo) or ``NOTES_USER_PASSWORD``; it is never printed or put on an argv. An existing user keeps its password;
5. runs ``consumer_apply.py status --update-handoff`` so the handoff's ``expose`` leaves ``pending``.

It prints the app URL, the check URLs and the user name.
"""
from __future__ import annotations
import argparse
import getpass
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "scripts" / "installer"))
import zitadel_app_user as zau  # noqa: E402

APP_FILES = ("app.py", "Dockerfile")
GUEST_CA = "/etc/platform-ca.pem"
GUEST_SECRETS = "/run/app/secrets.env"


def compose_project(handoff: Mapping[str, Any]) -> dict[str, Any]:
    """The Compose project for the notes app, from the handoff alone. Pure: no secret value is in it, only file paths."""
    s, slug = handoff["services"], handoff["slug"]
    app = next(a for a in s["sso"]["applications"] if a["app_type"] == "confidential-web")
    public = {e["env"]: e["value"] for block in ("sso", "object_storage") for e in (s[block].get("public_env") or [])}
    bucket = next(b["name"] for b in s["object_storage"]["buckets"] if b["purpose"] == "attachments")
    rendered = f"/opt/compose/{slug}-openbao-agent/rendered/secrets.env"
    port = s["expose"]["backend"]["port"]
    env = {**public, "OIDC_CLIENT_ID": str(app["client_id"]), "OIDC_REDIRECT_URI": app["redirect_uris"][0], "S3_BUCKET": bucket,
           "SSL_CERT_FILE": GUEST_CA, "APP_SECRETS_FILE": GUEST_SECRETS}
    service = {"build": "./app", "image": f"{slug}-app:local", "restart": "unless-stopped", "env_file": [rendered], "environment": env,
               "volumes": [f"{handoff['platform']['pki']['ca_bundle']['guest_path']}:{GUEST_CA}:ro", f"{rendered}:{GUEST_SECRETS}:ro"],
               "ports": [f"{port}:{port}"]}
    resolver = ((handoff["platform"].get("dns") or {}).get("resolver") or {}).get("host")
    if resolver:
        service["dns"] = [resolver]
    return {"services": {"app": service}}


def _run(argv: Sequence[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), capture_output=True, text=True, check=False, **kw)  # noqa: S603


def ship(handoff: Mapping[str, Any], ssh_opts: Sequence[str], run=_run) -> None:
    """Copy the project to the guest and start it."""
    workload = handoff["services"]["workload"]
    target = f"{workload['access']['ssh']['user']}@{workload['access']['ssh']['host']}"
    stack = workload["stack_dir"]
    opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15", *ssh_opts]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "app").mkdir()
        for name in APP_FILES:
            shutil.copy(HERE / name, root / "app" / name)
        (root / "compose.yaml").write_text(yaml.safe_dump(compose_project(handoff), sort_keys=False), encoding="utf-8")
        steps = [["ssh", *opts, target, f"mkdir -p {stack}"],
                 ["scp", "-q", "-r", *opts, str(root / "compose.yaml"), str(root / "app"), f"{target}:{stack}/"],
                 ["ssh", *opts, target, f"cd {stack} && docker compose up -d --build"]]
        for argv in steps:
            out = run(argv)
            if out.returncode != 0:
                raise RuntimeError(f"`{' '.join(argv[:1] + argv[-1:])}` failed (rc {out.returncode}): {(out.stderr or '')[-300:]}")


def wait_healthy(handoff: Mapping[str, Any], ca_file: Path, timeout: float = 300, run=_run, sleep=time.sleep) -> bool:
    """Poll /healthz through the platform ingress, the way a browser reaches it (curl --resolve: no DNS needed here)."""
    expose = handoff["services"]["expose"]
    host, ingress = expose["endpoint"]["host"], expose["ingress"]["host"]
    url = f"https://{host}{expose['backend']['health_path']}"
    tls = ["--cacert", str(ca_file)] if ca_file.is_file() else ["-k"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        out = run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10", "--resolve", f"{host}:443:{ingress}", *tls, url])
        if out.stdout.strip() == "200":
            return True
        sleep(10)
    return False


def password_from(environ: Mapping[str, str], ask=getpass.getpass) -> str:
    value = environ.get("NOTES_USER_PASSWORD") or ""
    while not value:
        first = ask("Password for the first notes user (8+ characters, upper and lower case, a digit and a symbol): ")
        if first and first == ask("The same password again: "):
            value = first
        else:
            print("The two entries differ; try again.", file=sys.stderr)
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deploy.py", description="Deploy the notes app onto its ready guest and create its first user.")
    parser.add_argument("--slug", default="notes")
    parser.add_argument("--cluster-env", required=True)
    parser.add_argument("--user", default="demo", help="The app user to create (default demo).")
    parser.add_argument("--no-user", action="store_true", help="Deploy only; create no user.")
    parser.add_argument("--ssh-option", action="append", default=[], help="An extra ssh -o option (repeatable).")
    args = parser.parse_args(argv)
    env_file = (REPO / args.cluster_env).resolve() if not Path(args.cluster_env).is_absolute() else Path(args.cluster_env)
    handoff_path = REPO / "infra" / "projects" / args.slug / "consumer-handoff.yml"
    if not handoff_path.is_file():
        print(f"deploy.py: {handoff_path.relative_to(REPO)} is missing: run consumer_apply.py apply first.", file=sys.stderr)
        return 2
    handoff = yaml.safe_load(handoff_path.read_text(encoding="utf-8"))
    if handoff["result"]["exit_code"] != 0:
        print("deploy.py: the last apply did not succeed; fix it and apply again first.", file=sys.stderr)
        return 2
    ssh_opts = [o for opt in args.ssh_option for o in ("-o", opt)]
    ca_file = REPO / handoff["platform"]["pki"]["ca_bundle"]["control_node_path"]
    print(f"Deploying {args.slug} to {handoff['services']['workload']['address']} ...", flush=True)
    ship(handoff, ssh_opts)
    url = handoff["services"]["expose"]["url"]
    if not wait_healthy(handoff, ca_file):
        print(f"deploy.py: {url}/healthz did not answer 200 within 5 minutes. Check `docker compose logs` on the guest.", file=sys.stderr)
        return 5
    if not args.no_user:
        sso = handoff["services"]["sso"]
        zau.create_user(args.slug, env_file, args.user, password_from(os.environ), handoff["platform_domain"], first="Notes", last="Demo")
        token = zau.bao_field(env_file, "secret/proj-shared-zitadel/zitadel", "provision_token", ssh_opts)
        ctx = ssl.create_default_context(cafile=str(ca_file)) if ca_file.is_file() else ssl._create_unverified_context()  # noqa: S323 (dev)
        zau.grant_role(sso["issuer"], token, sso["org"]["id"], sso["project"]["id"], args.user, ctx, "editor")
    status = _run([str(Path.home() / "venv/devinfra/bin/python"), str(REPO / "scripts/installer/consumer_apply.py"), "status",
                   "--manifest", f"infra/projects/{args.slug}/consumer-manifest.yml", "--cluster-env", str(env_file), "--format", "json",
                   "--update-handoff"], cwd=REPO)
    ingress = handoff["services"]["expose"]["ingress"]["host"]
    host = handoff["services"]["expose"]["endpoint"]["host"]
    print(json.dumps({"app": url, "checks": [f"{url}/db-check", f"{url}/bucket-check", f"{url}/auth/login", f"{url}/whoami"],
                      "user": None if args.no_user else args.user, "status_exit": status.returncode,
                      "reach_it": f"resolve {host} and auth.{handoff['platform_domain']} to {ingress} (the platform DNS, or /etc/hosts)"},
                     indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
