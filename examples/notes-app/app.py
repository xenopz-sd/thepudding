#!/usr/bin/env python3
"""The fixed sample app of the end-to-end AI scenario (manifest-apply-entrypoint e2e-ai-scenario.md, decision TM-10).

One HTTP service. Every setting comes from the environment, under the names the handoff suggests: DATABASE_URL, AWS_ENDPOINT_URL_S3,
AWS_REGION, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, OIDC_ISSUER, OIDC_CLIENT_SECRET, plus two non-secret values from the handoff,
OIDC_CLIENT_ID and OIDC_REDIRECT_URI, and S3_BUCKET. It trusts the platform CA only through SSL_CERT_FILE. It holds no platform
address. It starts only when the rendered secrets file exists (APP_SECRETS_FILE, default /run/app/secrets.env).

Endpoints: GET /healthz, GET /db-check (write a nonce row and read it back), GET /bucket-check (put and get a nonce object, path-style),
GET /auth/login and GET /auth/callback (authorization-code flow), GET /whoami (the signed-in user's subject and roles).

The backends are injected so the offline contract test can run the app against fakes; ``main`` wires the real ones (psycopg, boto3).
"""
from __future__ import annotations
import http.server
import json
import os
import secrets
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

REQUIRED = ("DATABASE_URL", "AWS_ENDPOINT_URL_S3", "AWS_REGION", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "OIDC_ISSUER",
            "OIDC_CLIENT_SECRET", "OIDC_CLIENT_ID", "OIDC_REDIRECT_URI", "S3_BUCKET")


class ConfigError(RuntimeError):
    """The app cannot start. The message names variables and paths, never a value."""


def load_config(env: Mapping[str, str]) -> dict[str, str]:
    secrets_file = env.get("APP_SECRETS_FILE", "/run/app/secrets.env")
    if not Path(secrets_file).is_file() or Path(secrets_file).stat().st_size == 0:
        raise ConfigError(f"the rendered secrets file {secrets_file} does not exist yet; the sidecar renders it")
    missing = [name for name in REQUIRED if not env.get(name)]
    if missing:
        raise ConfigError("missing environment variable(s): " + ", ".join(missing))
    return {name: env[name] for name in REQUIRED}


def http_json(method: str, url: str, data: Mapping[str, str] | None = None, headers: Mapping[str, str] | None = None) -> dict[str, Any]:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 (the issuer from the handoff)
        return json.loads(response.read())


class App:
    def __init__(self, config: Mapping[str, str], db: Any, s3: Any, fetch: Callable[..., dict[str, Any]] = http_json):
        self.config, self.db, self.s3, self.fetch = dict(config), db, s3, fetch
        self.sessions: dict[str, dict[str, Any]] = {}
        self.states: set[str] = set()
        self._discovery: dict[str, Any] | None = None

    def discovery(self) -> dict[str, Any]:
        if self._discovery is None:
            self._discovery = self.fetch("GET", self.config["OIDC_ISSUER"].rstrip("/") + "/.well-known/openid-configuration")
        return self._discovery

    def handle(self, path: str, cookie: str | None) -> tuple[int, dict[str, str], bytes]:
        url = urllib.parse.urlparse(path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/healthz":
            return 200, {}, b"ok"
        if url.path == "/db-check":
            nonce = secrets.token_hex(8)
            self.db.execute("CREATE TABLE IF NOT EXISTS e2e_check (nonce text PRIMARY KEY)")
            self.db.execute("INSERT INTO e2e_check (nonce) VALUES (%s)", (nonce,))
            ok = self.db.fetch_one("SELECT nonce FROM e2e_check WHERE nonce = %s", (nonce,)) == nonce
            return (200 if ok else 500), {}, json.dumps({"ok": ok, "nonce": nonce}).encode()
        if url.path == "/bucket-check":
            nonce = secrets.token_hex(8)
            key = f"e2e-check/{nonce}"
            self.s3.put_object(Bucket=self.config["S3_BUCKET"], Key=key, Body=nonce.encode())
            got = self.s3.get_object(Bucket=self.config["S3_BUCKET"], Key=key)["Body"].read().decode()
            return (200 if got == nonce else 500), {}, json.dumps({"ok": got == nonce, "nonce": nonce}).encode()
        if url.path == "/auth/login":
            state = secrets.token_urlsafe(16)
            self.states.add(state)
            params = {"response_type": "code", "client_id": self.config["OIDC_CLIENT_ID"], "redirect_uri": self.config["OIDC_REDIRECT_URI"],
                      "scope": "openid profile urn:zitadel:iam:org:projects:roles", "state": state}
            return 302, {"Location": self.discovery()["authorization_endpoint"] + "?" + urllib.parse.urlencode(params)}, b""
        if url.path == "/auth/callback":
            if query.get("state") not in self.states or "code" not in query:
                return 400, {}, b"bad state"
            self.states.discard(query["state"])
            token = self.fetch("POST", self.discovery()["token_endpoint"], {
                "grant_type": "authorization_code", "code": query["code"], "redirect_uri": self.config["OIDC_REDIRECT_URI"],
                "client_id": self.config["OIDC_CLIENT_ID"], "client_secret": self.config["OIDC_CLIENT_SECRET"]})
            user = self.fetch("GET", self.discovery()["userinfo_endpoint"], headers={"Authorization": "Bearer " + token["access_token"]})
            session = secrets.token_urlsafe(24)
            roles_claim = next((k for k in user if k.endswith(":roles")), None)
            self.sessions[session] = {"sub": user["sub"], "roles": sorted((user.get(roles_claim) or {}).keys()) if roles_claim else []}
            return 302, {"Location": "/whoami", "Set-Cookie": f"session={session}; HttpOnly; Secure; SameSite=Lax; Path=/"}, b""
        if url.path == "/whoami":
            who = self.sessions.get(cookie or "")
            if who is None:
                return 401, {}, b"sign in at /auth/login"
            return 200, {}, json.dumps(who).encode()
        return 404, {}, b"not found"


def serve(app: App, port: int = 8080) -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            cookie = next((c.split("=", 1)[1] for c in (self.headers.get("Cookie") or "").split("; ") if c.startswith("session=")), None)
            status, headers, body = app.handle(self.path, cookie)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):  # one line per request, no headers, no query string
            sys.stderr.write(f"{self.command} {urllib.parse.urlparse(self.path).path} {args[1] if len(args) > 1 else ''}\n")

    # 0.0.0.0 inside the container; the Compose file publishes it on the guest address the handoff names.
    http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()  # noqa: S104


class _Database:
    def __init__(self, url: str):
        import psycopg  # noqa: PLC0415 (only in the image)

        self._conn = psycopg.connect(url, autocommit=True)

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._conn.execute(sql, params)

    def fetch_one(self, sql: str, params: tuple = ()) -> Any:
        row = self._conn.execute(sql, params).fetchone()
        return row[0] if row else None


def s3_verify(env: Mapping[str, str]) -> str | bool:
    """The CA the S3 client verifies with. boto3 ignores SSL_CERT_FILE (it ships its own bundle), so pass the file explicitly."""
    return env.get("SSL_CERT_FILE") or True


def main() -> int:
    try:
        config = load_config(os.environ)
    except ConfigError as exc:
        print(f"not starting: {exc}", file=sys.stderr)
        return 1
    import boto3  # noqa: PLC0415 (only in the image)
    from botocore.config import Config  # noqa: PLC0415

    s3 = boto3.client("s3", endpoint_url=config["AWS_ENDPOINT_URL_S3"], region_name=config["AWS_REGION"],
                      config=Config(s3={"addressing_style": "path"}), verify=s3_verify(os.environ))
    serve(App(config, _Database(config["DATABASE_URL"]), s3))
    return 0


if __name__ == "__main__":
    sys.exit(main())
