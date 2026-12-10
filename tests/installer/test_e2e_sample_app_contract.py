"""The fixed sample app of the end-to-end scenario, against fakes (manifest-apply-entrypoint S17, decision TM-10). Offline."""
from __future__ import annotations
import ast
import json
import re
import sys
import urllib.parse
from pathlib import Path
import pytest
REPO = Path(__file__).resolve().parents[2]
APP_DIR = REPO / "examples" / "notes-app"
sys.path.insert(0, str(APP_DIR))
import app as sample  # noqa: E402


class FakeDB:
    def __init__(self):
        self.rows: set[str] = set()

    def execute(self, sql, params=()):
        if sql.startswith("INSERT"):
            self.rows.add(params[0])

    def fetch_one(self, sql, params=()):
        return params[0] if params[0] in self.rows else None


class FakeBody:
    def __init__(self, data):
        self._data = data

    def read(self):
        return self._data


class FakeS3:
    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, Bucket, Key, Body):  # noqa: N803
        self.objects[(Bucket, Key)] = Body

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": FakeBody(self.objects[(Bucket, Key)])}


ISSUER = "https://auth.platform.example.test"


class FakeOIDC:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, data=None, headers=None):
        self.calls.append((method, url, dict(data or {}), dict(headers or {})))
        if url.endswith("/.well-known/openid-configuration"):
            return {"authorization_endpoint": ISSUER + "/oauth/v2/authorize", "token_endpoint": ISSUER + "/oauth/v2/token",
                    "userinfo_endpoint": ISSUER + "/oidc/v1/userinfo"}
        if url.endswith("/token"):
            assert data["client_secret"] == "SENTINEL-client-secret" and data["grant_type"] == "authorization_code"
            return {"access_token": "at-1"}
        if url.endswith("/userinfo"):
            assert headers["Authorization"] == "Bearer at-1"
            return {"sub": "user-42", "urn:zitadel:iam:org:project:000000000000000001:roles": {"editor": {"1": "org"}}}
        raise AssertionError(url)


def config(tmp_path, **override):
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("DATABASE_URL=x\n")
    env = {"APP_SECRETS_FILE": str(secrets_file), "DATABASE_URL": "postgresql://u:p@db/x", "AWS_ENDPOINT_URL_S3": "https://s3.platform.example.test",
           "AWS_REGION": "garage", "AWS_ACCESS_KEY_ID": "GK1", "AWS_SECRET_ACCESS_KEY": "s3secret", "OIDC_ISSUER": ISSUER,
           "OIDC_CLIENT_SECRET": "SENTINEL-client-secret", "OIDC_CLIENT_ID": "1@e2e-notes",
           "OIDC_REDIRECT_URI": "https://e2e-notes.platform.example.test/auth/callback", "S3_BUCKET": "proj-e2e-notes-attachments", **override}
    return env


def test_endpoints_with_fakes(tmp_path):
    oidc = FakeOIDC()
    app = sample.App(sample.load_config(config(tmp_path)), FakeDB(), FakeS3(), oidc)
    assert app.handle("/healthz", None)[0] == 200
    status, _h, body = app.handle("/db-check", None)
    assert status == 200 and json.loads(body)["ok"] is True
    status, _h, body = app.handle("/bucket-check", None)
    assert status == 200 and json.loads(body)["ok"] is True
    assert app.handle("/whoami", None)[0] == 401
    status, headers, _b = app.handle("/auth/login", None)
    location = urllib.parse.urlparse(headers["Location"])
    params = dict(urllib.parse.parse_qsl(location.query))
    assert status == 302 and location.path == "/oauth/v2/authorize" and params["client_id"] == "1@e2e-notes"
    assert params["redirect_uri"] == "https://e2e-notes.platform.example.test/auth/callback"
    status, headers, _b = app.handle(f"/auth/callback?code=c1&state={params['state']}", None)
    assert status == 302 and "HttpOnly" in headers["Set-Cookie"]
    session = headers["Set-Cookie"].split(";", 1)[0].split("=", 1)[1]
    status, _h, body = app.handle("/whoami", session)
    assert status == 200 and json.loads(body) == {"sub": "user-42", "roles": ["editor"]}
    assert app.handle(f"/auth/callback?code=c1&state={params['state']}", None)[0] == 400, "a state is used once"


def test_the_app_refuses_to_start_without_the_rendered_secrets_file(tmp_path):
    env = config(tmp_path)
    (tmp_path / "secrets.env").unlink()
    with pytest.raises(sample.ConfigError, match="does not exist yet"):
        sample.load_config(env)
    env = config(tmp_path)
    del env["OIDC_CLIENT_SECRET"]
    with pytest.raises(sample.ConfigError) as info:
        sample.load_config(env)
    assert "OIDC_CLIENT_SECRET" in str(info.value) and "SENTINEL" not in str(info.value)


def test_the_app_reads_only_its_environment_and_holds_no_platform_address():
    text = (APP_DIR / "app.py").read_text(encoding="utf-8")
    assert not re.search(r"\b10\.\d+\.\d+\.\d+\b", text) and "platform.example.test" not in text
    tree = ast.parse(text)
    opens = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "open"]
    assert opens == [], "configuration comes from the environment only"
    for name in sample.REQUIRED:
        assert name in text
    assert "SSL_CERT_FILE" in text and "verify=False" not in text and "CERT_NONE" not in text


def test_the_dockerfile_runs_the_app_as_a_non_root_user():
    text = (APP_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^USER 1\d{4}$", text, flags=re.M) and "EXPOSE 8080" in text and "latest" not in text


def test_the_s3_client_trusts_the_platform_ca_through_ssl_cert_file(monkeypatch):  # live E2E L1 finding
    """boto3 ignores SSL_CERT_FILE and uses its own bundle, so the app passes the file as `verify` (or the default when unset)."""
    assert sample.s3_verify({"SSL_CERT_FILE": "/etc/platform-ca.pem"}) == "/etc/platform-ca.pem"
    assert sample.s3_verify({}) is True


def test_the_quick_start_manifest_validates_and_uses_every_block(tmp_path):  # quick-start-simplification QS-APP-01
    import yaml
    import consumer_manifest as cm
    text = (APP_DIR / "consumer-manifest.yml").read_text(encoding="utf-8")
    result = cm.validate_text(text, environment="dev", platform_domain="lab.example.test", projects_dir=tmp_path)
    assert result.valid, [f.to_dict() for f in result.errors]
    manifest = yaml.safe_load(text)
    assert manifest["slug"] == "notes" and {"database", "secrets", "sso", "object_storage", "workload", "expose"} <= set(manifest)
    assert manifest["expose"]["port"] == 8080 and manifest["object_storage"]["buckets"] == ["attachments"]
