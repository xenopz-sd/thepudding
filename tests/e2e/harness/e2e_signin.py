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


sys.path.insert(0, str(REPO / "scripts" / "installer"))
import zitadel_app_user as zau  # noqa: E402  (one implementation of the user and grant steps, shared with the notes app deploy)

_env_value = zau.env_value


def _bao_field(env_file: Path, path: str, field: str) -> str:
    return zau.bao_field(env_file, path, field, SSH_OPTS[4:])


def create_user(slug: str, env_file: Path, username: str, password: str, domain: str) -> None:
    zau.create_user(slug, env_file, username, password, domain, first="E2E", last="Editor", repo=REPO)


def grant_editor(issuer: str, token: str, org_id: str, project_id: str, username: str, ctx: ssl.SSLContext) -> str:
    return zau.grant_role(issuer, token, org_id, project_id, username, ctx, "editor")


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
