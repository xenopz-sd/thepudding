#!/usr/bin/env python3
"""Deploy the notes app onto its ready workload guest and create its first user (quick-start-simplification QS-APP-02 to 04).

    ~/venv/devinfra/bin/python examples/notes-app/deploy.py --slug notes --cluster-env cluster.dev.env

Run it after ``consumer_apply.py apply`` exited 0. Steps 1 to 3 and 5 are the general ``consumer_apply.py deploy`` with this directory's
``compose.yaml`` (agent-skill AS-DEP-10), so the quick start and any other app share one code path:

1. the platform's values come from the handoff in an override file (the secrets only through the rendered file);
2. the directory is copied to the guest's stack directory and started (``docker compose up -d --build``);
3. it waits for ``https://<host>.<domain>/healthz`` through the platform ingress (bounded);
4. it creates the app user with the role ``editor`` (``scripts/installer/zitadel_app_user.py``). The password comes from a prompt (no
   echo) or ``NOTES_USER_PASSWORD``; it is never printed or put on an argv. An existing user keeps its password;
5. the handoff's ``expose`` leaves ``pending`` (the ``status --update-handoff`` step of deploy).

It prints the app URL, the check URLs and the user name.
"""
from __future__ import annotations
import argparse
import getpass
import io
import json
import os
import ssl
import sys
from pathlib import Path
from typing import Mapping

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "scripts" / "installer"))
import consumer_deploy as cdep  # noqa: E402
import zitadel_app_user as zau  # noqa: E402


def deploy(slug: str, env_file: Path, ssh_opts: list[str], run_deploy=cdep.run_deploy) -> dict:
    """Run the general deploy for this directory. Returns its JSON result."""
    out = io.StringIO()
    run_deploy(f"infra/projects/{slug}/consumer-manifest.yml", str(env_file), str(HERE / "compose.yaml"), "json", context_arg=str(HERE),
               ssh_options=ssh_opts, out=out, repo_root=REPO)
    return json.loads(out.getvalue())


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
    ca_file = REPO / handoff["platform"]["pki"]["ca_bundle"]["control_node_path"]
    print(f"Deploying {args.slug} to {handoff['services']['workload']['address']} ...", flush=True)
    result = deploy(args.slug, env_file, args.ssh_option)
    if result["exit_code"] != 0:
        print(json.dumps(result, indent=2), file=sys.stderr)
        return result["exit_code"]
    url = result["app_url"]
    if not args.no_user:
        ssh_opts = [o for opt in args.ssh_option for o in ("-o", opt)]
        sso = handoff["services"]["sso"]
        zau.create_user(args.slug, env_file, args.user, password_from(os.environ), handoff["platform_domain"], first="Notes", last="Demo")
        token = zau.bao_field(env_file, "secret/proj-shared-zitadel/zitadel", "provision_token", ssh_opts)
        ctx = ssl.create_default_context(cafile=str(ca_file)) if ca_file.is_file() else ssl._create_unverified_context()  # noqa: S323 (dev)
        zau.grant_role(sso["issuer"], token, sso["org"]["id"], sso["project"]["id"], args.user, ctx, "editor")
    ingress = handoff["services"]["expose"]["ingress"]["host"]
    host = handoff["services"]["expose"]["endpoint"]["host"]
    print(json.dumps({"app": url, "checks": [f"{url}/db-check", f"{url}/bucket-check", f"{url}/auth/login", f"{url}/whoami"],
                      "user": None if args.no_user else args.user, "handoff_updated": result["handoff"]["updated"],
                      "reach_it": f"resolve {host} and auth.{handoff['platform_domain']} to {ingress} (the platform DNS, or /etc/hosts)"},
                     indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
