"""quick-start-simplification Q4: the notes app deploy (QS-APP-02 to 04). Offline: a handoff of the notes manifest's shape, fake
runners for ssh, scp and curl."""
from __future__ import annotations
import importlib.util
import json
from pathlib import Path

import pytest
import yaml


REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("notes_deploy", REPO / "examples" / "notes-app" / "deploy.py")
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)

HANDOFF = {
    "slug": "notes", "platform_domain": "lab.example.test", "result": {"exit_code": 0},
    "services": {
        "sso": {"issuer": "https://auth.lab.example.test", "org": {"id": "111"}, "project": {"id": "222"},
                "public_env": [{"env": "OIDC_ISSUER", "value": "https://auth.lab.example.test"}],
                "applications": [{"name": "notes-web", "app_type": "confidential-web", "client_id": 333,
                                  "redirect_uris": ["https://notes.lab.example.test/auth/callback"]}]},
        "object_storage": {"public_env": [{"env": "AWS_ENDPOINT_URL", "value": "https://s3.lab.example.test"}],
                           "buckets": [{"purpose": "attachments", "name": "proj-notes-attachments"}]},
        "workload": {"address": "10.0.105.11", "stack_dir": "/opt/compose/notes-workload", "access": {"ssh": {"host": "10.0.105.11", "user": "root"}}},
        "expose": {"url": "https://notes.lab.example.test", "endpoint": {"host": "notes.lab.example.test", "port": 443},
                   "ingress": {"host": "10.0.20.12", "port": 443}, "backend": {"port": 8080, "health_path": "/healthz"}}},
    "platform": {"pki": {"ca_bundle": {"control_node_path": ".pki/platform-root-ca.pem",
                                       "guest_path": "/usr/local/share/ca-certificates/platform-root-ca.crt"}},
                 "dns": {"resolver": {"host": "10.0.20.25", "port": 53}}},
}


class Fake:
    def __init__(self, codes=("200",)):
        self.calls, self.codes = [], list(codes)

    def __call__(self, argv, **_kw):
        self.calls.append(list(argv))
        out = self.codes.pop(0) if argv[0] == "curl" and self.codes else ""

        class R:
            returncode, stdout, stderr = 0, out, ""
        return R()


def test_the_compose_project_comes_from_the_handoff_and_holds_no_secret():  # QS-APP-02
    app = deploy.compose_project(HANDOFF)["services"]["app"]
    assert app["env_file"] == ["/opt/compose/notes-openbao-agent/rendered/secrets.env"]
    env = app["environment"]
    assert env["OIDC_CLIENT_ID"] == "333" and env["S3_BUCKET"] == "proj-notes-attachments" and env["OIDC_ISSUER"].startswith("https://auth.")
    assert env["APP_SECRETS_FILE"] == "/run/app/secrets.env" and env["SSL_CERT_FILE"] == "/etc/platform-ca.pem"
    assert app["ports"] == ["8080:8080"] and app["dns"] == ["10.0.20.25"]
    assert not any(k in env for k in ("DATABASE_URL", "OIDC_CLIENT_SECRET", "AWS_SECRET_ACCESS_KEY")), "secrets arrive only in the file"


def test_the_environment_matches_the_app_contract():
    contract = (REPO / "examples" / "notes-app" / "app.py").read_text(encoding="utf-8")
    for name in deploy.compose_project(HANDOFF)["services"]["app"]["environment"]:
        assert name in contract or name == "SSL_CERT_FILE", name


def test_ship_copies_the_project_and_starts_it():  # QS-APP-02
    fake = Fake()
    deploy.ship(HANDOFF, ["-o", "IdentityAgent=none"], run=fake)
    ssh, scp, up = fake.calls
    assert ssh[-2:] == ["root@10.0.105.11", "mkdir -p /opt/compose/notes-workload"] and "IdentityAgent=none" in ssh
    assert scp[0] == "scp" and scp[-1] == "root@10.0.105.11:/opt/compose/notes-workload/"
    assert up[-1] == "cd /opt/compose/notes-workload && docker compose up -d --build"


def test_the_health_wait_goes_through_the_ingress_with_the_ca(tmp_path):
    ca = tmp_path / "ca.pem"
    ca.write_text("CERT")
    fake = Fake(codes=["502", "200"])
    assert deploy.wait_healthy(HANDOFF, ca, timeout=60, run=fake, sleep=lambda _s: None)
    curl = fake.calls[-1]
    assert "notes.lab.example.test:443:10.0.20.12" in curl and curl[curl.index("--cacert") + 1] == str(ca)
    assert curl[-1] == "https://notes.lab.example.test/healthz"


def test_the_password_comes_from_the_environment_or_a_confirmed_prompt():  # QS-APP-03
    assert deploy.password_from({"NOTES_USER_PASSWORD": "Aa1!secret-SENTINEL"}) == "Aa1!secret-SENTINEL"
    answers = iter(["first-A1!", "other", "Aa1!good", "Aa1!good"])
    assert deploy.password_from({}, ask=lambda _p: next(answers)) == "Aa1!good"


def test_the_user_password_reaches_only_the_child_environment(monkeypatch, tmp_path):  # QS-APP-03
    import zitadel_app_user as zau
    env_file = tmp_path / "c.env"
    env_file.write_text("OPENBAO_ADMIN_TOKEN=SENTINEL-bao\n")
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, env=kw["env"])

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()

    monkeypatch.setattr(zau.subprocess, "run", fake_run)
    zau.create_user("notes", env_file, "demo", "Aa1!SENTINEL-pw", "lab.example.test")
    assert "SENTINEL" not in " ".join(seen["argv"]) and seen["env"]["ZITADEL_NEW_USER_PASSWORD"] == "Aa1!SENTINEL-pw"
    assert "zitadel-user-provision.yml" in " ".join(seen["argv"])


def test_main_refuses_without_a_successful_apply(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(deploy, "REPO", tmp_path)
    assert deploy.main(["--cluster-env", "c.env"]) == 2
    (tmp_path / "infra/projects/notes").mkdir(parents=True)
    (tmp_path / "infra/projects/notes/consumer-handoff.yml").write_text(yaml.safe_dump({**HANDOFF, "result": {"exit_code": 5}}))
    assert deploy.main(["--cluster-env", "c.env"]) == 2 and "did not succeed" in capsys.readouterr().err
