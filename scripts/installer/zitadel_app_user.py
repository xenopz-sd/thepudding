#!/usr/bin/env python3
"""A human app user in a project's ZITADEL organisation, with a project role (operator tooling).

Used by the notes app deploy (``examples/notes-app/deploy.py``, quick-start-simplification QS-APP-03) and by the end-to-end
scenario's sign-in check (``tests/e2e/harness/e2e_signin.py``): one implementation of the two operator steps.

1. :func:`create_user` runs the sanctioned path ``zitadel-user-provision.yml`` (it authenticates with the org's user-manager PAT). The
   initial password travels only in that child's environment (``ZITADEL_NEW_USER_PASSWORD``). An existing user is kept as it is.
2. :func:`grant_role` grants a project role through the ZITADEL management API with the operator's provisioning token, read from
   OpenBao by :func:`bao_field` (the user-manager cannot grant project roles). An existing grant is fine.

No password or token is printed, logged or put on an argv.
"""
from __future__ import annotations
import json
import os
import ssl
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Sequence

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "platform-foundation" / "scripts"))
import cluster_env  # noqa: E402
import platform_ssh  # noqa: E402
from netfoundation import derivation  # noqa: E402

__all__ = ["env_value", "bao_field", "bao_put", "create_user", "grant_role", "openbao_primary"]
REPO = Path(__file__).resolve().parents[2]


def openbao_primary(env_file: Path) -> str:
    """The OpenBao primary's address (VLAN 20, host index 0) on the platform the env file names (platform-address-plan R10). The index
    comes from the env file only: ``PLATFORM_INDEX``, absent = 0 (an env file written before the key existed: legacy)."""
    return derivation.host_ip(20, 0, cluster_env.resolve_platform_index(cluster_env.load_env_file(str(env_file))))


def env_value(env_file: Path, key: str) -> str:
    for line in Path(env_file).read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"')
    return ""


def bao_field(env_file: Path, path: str, field: str, ssh_opts: Sequence[str] = ()) -> str:
    """Operator read of one KV field on the OpenBao primary. The admin token travels on stdin, never on argv."""
    token = env_value(env_file, "OPENBAO_ADMIN_TOKEN")
    remote = ("read -r BAO_TOKEN; export BAO_TOKEN; docker exec -e BAO_ADDR=https://127.0.0.1:8200 -e BAO_TOKEN -e BAO_SKIP_VERIFY=true "
              f"openbao-openbao-1 bao kv get -field={field} {path}")
    out = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *platform_ssh.known_hosts_options(openbao_primary(env_file)), *ssh_opts, f"root@{openbao_primary(env_file)}", remote],  # noqa: S603, S607
                         input=token, capture_output=True, text=True, timeout=60, check=False)
    if out.returncode != 0:
        raise RuntimeError(f"operator read of {path} failed (rc {out.returncode})")
    return out.stdout.strip()


def bao_put(env_file: Path, path: str, fields: dict[str, str], ssh_opts: Sequence[str] = ()) -> None:
    """Operator write of a KV secret on the OpenBao primary. The admin token and the field values travel on stdin (one JSON document
    after the token line), never on argv; nothing is printed."""
    token = env_value(env_file, "OPENBAO_ADMIN_TOKEN")
    remote = ("read -r BAO_TOKEN; export BAO_TOKEN; docker exec -i -e BAO_ADDR=https://127.0.0.1:8200 -e BAO_TOKEN -e BAO_SKIP_VERIFY=true "
              f"openbao-openbao-1 bao kv put {path} -")
    out = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *platform_ssh.known_hosts_options(openbao_primary(env_file)), *ssh_opts, f"root@{openbao_primary(env_file)}", remote],  # noqa: S603, S607
                         input=token + "\n" + json.dumps(fields), capture_output=True, text=True, timeout=60, check=False)
    if out.returncode != 0:
        raise RuntimeError(f"operator write of {path} failed (rc {out.returncode})")


def create_user(slug: str, env_file: Path, username: str, password: str, domain: str, *, first: str = "App", last: str = "User",
                email: str = "", environ: dict[str, str] | None = None, repo: Path = REPO) -> None:
    env = {**(environ if environ is not None else os.environ), "ZITADEL_NEW_USER_PASSWORD": password,
           "OPENBAO_ADMIN_TOKEN": env_value(env_file, "OPENBAO_ADMIN_TOKEN"),
           "ANSIBLE_CONFIG": str(repo / "ansible.cfg"), "ANSIBLE_ROLES_PATH": str(repo / "ansible" / "roles")}
    argv = [str(Path.home() / "venv/devinfra/bin/ansible-playbook"), "-i", "ansible/inventory/localhost.yml",
            "ansible/playbooks/zitadel-user-provision.yml", "-e", f"zup_project_slug={slug}", "-e", f"zup_openbao_addr={openbao_primary(env_file)}",
            "-e", f"zup_platform_domain={domain}", "-e", f"zup_username={username}", "-e", f"zup_first_name={first}",
            "-e", f"zup_last_name={last}", "-e", f"zup_email={email or username + '@example.invalid'}",
            "-e", "zup_password_change_required=false", "-e", f"cluster_env_file={env_file}"]
    out = subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, timeout=600, check=False)  # noqa: S603
    if out.returncode != 0:
        tail = " | ".join(line for line in out.stdout.splitlines()[-8:] if "fatal" in line or "FAILED" in line)[:400]
        raise RuntimeError(f"zitadel-user-provision failed (rc {out.returncode}): {tail}")


def _api(base: str, token: str, method: str, path: str, org_id: str, body: Any, ctx: ssl.SSLContext) -> Any:
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "x-zitadel-orgid": org_id, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:  # noqa: S310 (the platform issuer)
        raw = resp.read()
        return json.loads(raw) if raw else {}


def grant_role(issuer: str, token: str, org_id: str, project_id: str, username: str, ctx: ssl.SSLContext, role: str = "editor") -> str:
    """Grant ``role`` on the project to ``username``; return the user id. Idempotent."""
    found = _api(issuer, token, "POST", "/management/v1/users/_search", org_id,
                 {"queries": [{"userNameQuery": {"userName": username, "method": "TEXT_QUERY_METHOD_EQUALS"}}]}, ctx)
    users = found.get("result") or []
    if not users:
        raise RuntimeError("the user was not found in the project org")
    user_id = users[0]["id"]
    try:
        _api(issuer, token, "POST", f"/management/v1/users/{user_id}/grants", org_id, {"projectId": project_id, "roleKeys": [role]}, ctx)
    except urllib.error.HTTPError as exc:
        if exc.code != 409:  # an existing grant is fine (idempotent re-run)
            raise
    return user_id
