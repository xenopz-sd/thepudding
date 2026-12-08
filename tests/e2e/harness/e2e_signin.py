#!/usr/bin/env python3
"""C4 of the end-to-end AI scenario (e2e-ai-scenario.md P8, decision TM-11): a headless browser signs a test user in.

Live only (requires-infra). The harness, never the agent, runs this with operator credentials:

1. Create a human test user in the project's org through the sanctioned path (``zitadel-user-provision.yml``, which
   authenticates with the org's user-manager PAT). The password is generated here and passed in the environment only.
2. Grant the user the role ``editor`` on the project through the ZITADEL management API with the operator's provisioning
   token (read from OpenBao by the operator; the user-manager cannot grant project roles).
3. Drive a headless Chromium: ``/auth/login`` -> the issuer's login UI -> ``/auth/callback`` -> ``/whoami``.

The browser does not load the platform CA (no NSS tooling on the harness host), so it runs with ``ignore_https_errors``.
TLS of the exposed URL and of the issuer is verified separately by C1 with the CA. This is stated in the result.

Prints one JSON document: ``{"passed": bool, "subject_matches": bool, "roles": [...], "steps": [...], "error": str|null}``.
It never prints the password or a token.
"""
from __future__ import annotations
import argparse
import json
import os
import secrets
import ssl
import string
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[3]
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"] + (
    ["-o", "IdentityAgent=none", "-o", f"IdentityFile={os.environ['E2E_SSH_KEY']}"] if os.environ.get("E2E_SSH_KEY") else [])


def _password() -> str:
    """Meets ZITADEL's default complexity: upper, lower, digit, symbol, length 20."""
    alphabet = string.ascii_letters + string.digits
    core = "".join(secrets.choice(alphabet) for _ in range(16))
    return "Aa1!" + core


def _env_value(env_file: Path, key: str) -> str:
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"')
    return ""


def _bao_field(env_file: Path, path: str, field: str) -> str:
    """Operator read of one KV field on the OpenBao primary. The admin token travels on stdin, never on argv."""
    token = _env_value(env_file, "OPENBAO_ADMIN_TOKEN")
    remote = ("read -r BAO_TOKEN; export BAO_TOKEN; docker exec -e BAO_ADDR=https://127.0.0.1:8200 -e BAO_TOKEN -e BAO_SKIP_VERIFY=true "
              f"openbao-openbao-1 bao kv get -field={field} {path}")
    out = subprocess.run(["ssh", *SSH_OPTS, "root@10.0.20.10", remote], input=token, capture_output=True, text=True, timeout=60, check=False)
    if out.returncode != 0:
        raise RuntimeError(f"operator read of {path} failed (rc {out.returncode})")
    return out.stdout.strip()


def create_user(slug: str, env_file: Path, username: str, password: str, domain: str) -> None:
    env = {**os.environ, "ZITADEL_NEW_USER_PASSWORD": password, "OPENBAO_ADMIN_TOKEN": _env_value(env_file, "OPENBAO_ADMIN_TOKEN"),
           "ANSIBLE_CONFIG": str(REPO / "ansible.cfg"), "ANSIBLE_ROLES_PATH": str(REPO / "ansible" / "roles")}
    argv = [str(Path.home() / "venv/devinfra/bin/ansible-playbook"), "-i", "ansible/inventory/localhost.yml",
            "ansible/playbooks/zitadel-user-provision.yml", "-e", f"zup_project_slug={slug}", "-e", "zup_openbao_addr=10.0.20.10",
            "-e", f"zup_platform_domain={domain}",
            "-e", f"zup_username={username}", "-e", "zup_first_name=E2E", "-e", "zup_last_name=Editor",
            "-e", f"zup_email={username}@example.invalid", "-e", "zup_password_change_required=false",
            "-e", f"cluster_env_file={env_file}"]
    out = subprocess.run(argv, cwd=REPO, env=env, capture_output=True, text=True, timeout=600, check=False)
    if out.returncode != 0:
        tail = " | ".join(line for line in out.stdout.splitlines()[-8:] if "fatal" in line or "FAILED" in line)[:400]
        raise RuntimeError(f"zitadel-user-provision failed (rc {out.returncode}): {tail}")


def _api(base: str, token: str, method: str, path: str, org_id: str, body: Any, ctx: ssl.SSLContext) -> Any:
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "x-zitadel-orgid": org_id, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:  # noqa: S310 (the platform issuer)
        raw = resp.read()
        return json.loads(raw) if raw else {}


def grant_editor(issuer: str, token: str, org_id: str, project_id: str, username: str, ctx: ssl.SSLContext) -> str:
    found = _api(issuer, token, "POST", "/management/v1/users/_search", org_id,
                 {"queries": [{"userNameQuery": {"userName": username, "method": "TEXT_QUERY_METHOD_EQUALS"}}]}, ctx)
    users = found.get("result") or []
    if not users:
        raise RuntimeError("the test user was not found in the project org")
    user_id = users[0]["id"]
    try:
        _api(issuer, token, "POST", f"/management/v1/users/{user_id}/grants", org_id, {"projectId": project_id, "roleKeys": ["editor"]}, ctx)
    except urllib.error.HTTPError as exc:
        if exc.code != 409:  # an existing grant is fine (idempotent re-run)
            raise
    return user_id


def browser_sign_in(app_url: str, username: str, password: str) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright  # noqa: PLC0415 (harness host only)

    steps: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(ignore_https_errors=True).new_page()
        page.goto(app_url + "/auth/login", wait_until="networkidle", timeout=60000)
        steps.append("issuer:" + page.url.split("?")[0].split("/", 3)[-1][:60])
        page.fill("#loginName", username)
        page.click("#submit-button")
        page.wait_for_selector("#password", timeout=30000)
        steps.append("password-page")
        page.fill("#password", password)
        page.click("#submit-button")
        # Optional prompts of the v1 login UI on a first sign-in (MFA set-up offer, password-change): skip them.
        for _ in range(4):
            page.wait_for_load_state("networkidle", timeout=30000)
            if page.url.startswith(app_url):
                break
            for selector in ("#skip-button", "button[name='skip']", "a#skip-button"):
                if page.locator(selector).count():
                    steps.append("skip:" + page.url.split("?")[0].rsplit("/", 1)[-1][:40])
                    page.click(selector)
                    break
            else:
                break
        steps.append("final:" + page.url.split("?")[0].replace(app_url, "<app>")[:60])
        body = page.inner_text("body") if page.url.startswith(app_url) else ""
        browser.close()
    try:
        who = json.loads(body)
    except ValueError:
        who = None
    return {"steps": steps, "whoami": who}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="e2e_signin", description=__doc__.splitlines()[0])
    parser.add_argument("--slug", required=True)
    parser.add_argument("--cluster-env", required=True)
    parser.add_argument("--username", default="")
    args = parser.parse_args(argv)
    env_file = (REPO / args.cluster_env).resolve()
    handoff = yaml.safe_load((REPO / "infra" / "projects" / args.slug / "consumer-handoff.yml").read_text(encoding="utf-8"))
    sso = handoff["services"]["sso"]
    app_url = handoff["services"]["expose"]["url"]
    ctx = ssl.create_default_context(cafile=_env_value(env_file, "PLATFORM_CA_CERT") or None)
    username = args.username or f"e2e-editor-{secrets.token_hex(3)}"
    result: dict[str, Any] = {"passed": False, "username": username, "browser_tls": "ignore_https_errors (TLS verified by C1)",
                              "subject_matches": False, "roles": [], "steps": [], "error": None}
    try:
        password = _password()
        create_user(args.slug, env_file, username, password, handoff["platform_domain"])
        token = _bao_field(env_file, "secret/proj-shared-zitadel/zitadel", "provision_token")
        user_id = grant_editor(sso["issuer"], token, sso["org"]["id"], sso["project"]["id"], username, ctx)
        signed = browser_sign_in(app_url, username, password)
        who = signed["whoami"] or {}
        result.update(steps=signed["steps"], subject_matches=who.get("sub") == user_id, roles=who.get("roles") or [])
        result["passed"] = result["subject_matches"] and "editor" in result["roles"]
    except Exception as exc:  # noqa: BLE001 (report, never print a secret)
        result["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    print(json.dumps(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
