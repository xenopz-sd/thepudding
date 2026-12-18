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


def notes_service() -> dict:
    """The app service as Compose would merge it: the example's own compose.yaml plus the overlay deploy writes."""
    import consumer_deploy as cdep
    own = yaml.safe_load((REPO / "examples" / "notes-app" / "compose.yaml").read_text(encoding="utf-8"))["services"]["app"]
    handoff = {**HANDOFF, "services": {**HANDOFF["services"], "secrets": {"status": "created", "app_secret_refs": []}}}
    over = cdep.overlay(handoff, "app", own)["services"]["app"]
    return {**own, **over, "environment": {**own["environment"], **over["environment"]}}


def test_the_compose_file_and_the_overlay_hold_no_secret():  # QS-APP-02, AS-DEP-10
    app = notes_service()
    assert app["env_file"] == ["/opt/compose/notes-openbao-agent/rendered/secrets.env"]
    env = app["environment"]
    assert env["OIDC_CLIENT_ID"] == "333" and env["S3_BUCKET"] == "proj-notes-attachments" and env["OIDC_ISSUER"].startswith("https://auth.")
    assert env["APP_SECRETS_FILE"] == "/run/pudding/secrets.env" and env["SSL_CERT_FILE"] == "/etc/pudding/ca.pem"
    assert "/opt/compose/notes-openbao-agent/rendered/secrets.env:/run/pudding/secrets.env:ro" in app["volumes"]
    assert app["ports"] == ["8080:8080"] and app["dns"] == ["10.0.20.25"]
    assert not any(k in env for k in ("DATABASE_URL", "OIDC_CLIENT_SECRET", "AWS_SECRET_ACCESS_KEY")), "secrets arrive only in the file"


def test_the_environment_matches_the_app_contract():
    contract = (REPO / "examples" / "notes-app" / "app.py").read_text(encoding="utf-8")
    for name in notes_service()["environment"]:
        assert name in contract or name in ("SSL_CERT_FILE", "PUDDING_SECRETS_FILE", "S3_BUCKET_ATTACHMENTS"), name


def test_the_notes_deploy_is_the_general_deploy_of_this_directory(tmp_path):  # AS-DEP-10
    seen = {}

    def fake(manifest, cluster_env, compose, fmt, **kw):
        seen.update(manifest=manifest, compose=compose, fmt=fmt, **kw)
        print(json.dumps({"exit_code": 0, "app_url": "https://notes.lab.example.test", "handoff": {"updated": True}}), file=kw["out"])
        return 0

    result = deploy.deploy("notes", tmp_path / "c.env", ["IdentityAgent=none"], run_deploy=fake)
    assert result["exit_code"] == 0 and seen["manifest"] == "infra/projects/notes/consumer-manifest.yml" and seen["fmt"] == "json"
    assert seen["compose"] == str(REPO / "examples" / "notes-app" / "compose.yaml") and seen["context_arg"] == str(REPO / "examples" / "notes-app")
    assert seen["ssh_options"] == ["IdentityAgent=none"]


def test_the_ai_harness_gives_the_agent_only_the_fixed_app():  # TM-10
    source = (REPO / "tests" / "e2e" / "harness" / "e2e_run.py").read_text(encoding="utf-8")
    assert 'SAMPLE_APP_FILES = ("app.py", "Dockerfile")' in source and 'copytree(REPO / "examples/notes-app"' not in source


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


# --- A release without .git (AC-11 of platform-address-plan: the remedy named --no-git, which deploy.py did not accept) ---
NOTES_FILES = ["Dockerfile", "README.md", "app.py", "compose.yaml", "consumer-manifest.yml", "deploy.py"]


def test_the_example_deploys_from_a_tree_without_git(tmp_path, monkeypatch):
    import shutil
    import consumer_deploy as cdep
    app = tmp_path / "export" / "examples" / "notes-app"
    shutil.copytree(REPO / "examples" / "notes-app", app, ignore=shutil.ignore_patterns("__pycache__"))
    with pytest.raises(cdep.DeployError) as exc:
        cdep.context_files(app, no_git=False)
    assert exc.value.code == "context_not_git" and "--no-git" in exc.value.description
    assert cdep.context_files(app, no_git=True) == NOTES_FILES
    monkeypatch.setattr(deploy, "REPO", tmp_path)
    (tmp_path / "infra/projects/notes").mkdir(parents=True)
    (tmp_path / "infra/projects/notes/consumer-handoff.yml").write_text(yaml.safe_dump(HANDOFF))
    seen = {}
    def fake_deploy(slug, env_file, ssh_opts, run_deploy=None, *, no_git=False):
        seen["no_git"] = no_git
        return {"exit_code": 0, "app_url": "https://notes.lab.example.test", "handoff": {"updated": True}}
    monkeypatch.setattr(deploy, "deploy", fake_deploy)
    assert deploy.main(["--cluster-env", "c.env", "--no-user", "--no-git"]) == 0 and seen == {"no_git": True}


def test_the_no_git_remedy_names_a_flag_both_entry_points_accept(tmp_path):
    import re
    import consumer_deploy as cdep
    with pytest.raises(cdep.DeployError) as exc:
        cdep.context_files(tmp_path, no_git=False)
    named = set(re.findall(r"(?<![\w-])(--[a-z][a-z-]+)", exc.value.description))
    assert named == {"--no-git"}
    for source in (REPO / "examples/notes-app/deploy.py", REPO / "scripts/installer/consumer_deploy.py"):
        assert 'add_argument("--no-git"' in source.read_text(encoding="utf-8"), source


# --- No terminal, no password: fail at once, never wait (AC-11 of platform-address-plan: the deploy waited 25 minutes on getpass) ---
def _main_with_handoff(tmp_path, monkeypatch, argv, *, tty: bool, environ=None):
    monkeypatch.setattr(deploy, "REPO", tmp_path)
    (tmp_path / "infra/projects/notes").mkdir(parents=True, exist_ok=True)
    (tmp_path / "infra/projects/notes/consumer-handoff.yml").write_text(yaml.safe_dump(HANDOFF))
    monkeypatch.setattr(deploy.sys.stdin, "isatty", lambda: tty, raising=False)
    for key in ("NOTES_USER_PASSWORD",):
        monkeypatch.delenv(key, raising=False)
    for key, value in (environ or {}).items():
        monkeypatch.setenv(key, value)
    calls = []
    monkeypatch.setattr(deploy, "deploy", lambda *a, **k: calls.append("deploy") or
                        {"exit_code": 0, "app_url": "https://notes.lab.example.test", "handoff": {"updated": True}})
    monkeypatch.setattr(deploy.getpass, "getpass", lambda *_a: (_ for _ in ()).throw(AssertionError("must not prompt")))
    return deploy.main(["--cluster-env", "c.env", *argv]), calls


def test_without_a_terminal_or_a_password_it_fails_before_deploying(tmp_path, monkeypatch, capsys):
    code, calls = _main_with_handoff(tmp_path, monkeypatch, [], tty=False)
    err = json.loads(capsys.readouterr().err)
    assert code == 2 and calls == [] and err["code"] == "user_password_missing" and err["retryable"] is False
    assert "--generate-password" in err["remedy"]["description"] and "--no-user" in err["remedy"]["description"]


def test_generate_password_stores_it_in_openbao_and_never_prints_it(tmp_path, monkeypatch, capsys):
    import zitadel_app_user as zau
    stored, created = {}, {}
    monkeypatch.setattr(zau, "bao_put", lambda env, path, fields, opts: stored.update(path=path, **fields))
    monkeypatch.setattr(zau, "create_user", lambda slug, env, user, password, domain, **_k: created.update(password=password))
    monkeypatch.setattr(zau, "bao_field", lambda *_a, **_k: "token")
    monkeypatch.setattr(zau, "grant_role", lambda *_a, **_k: "grant")
    code, calls = _main_with_handoff(tmp_path, monkeypatch, ["--generate-password"], tty=False)
    out = capsys.readouterr()
    assert code == 0 and calls == ["deploy"]
    assert stored["path"] == "secret/proj-notes/first-user" and stored["password"] == created["password"] and stored["username"] == "demo"
    assert stored["password"] not in out.out + out.err and json.loads(out.out.split("...\n", 1)[1])["password_ref"] == \
        "secret/proj-notes/first-user#password"


def test_a_generated_password_meets_the_policy():
    for _ in range(50):
        value = deploy.generate_password()
        assert len(value) == 24 and any(c.islower() for c in value) and any(c.isupper() for c in value)
        assert any(c.isdigit() for c in value) and any(not c.isalnum() for c in value)


def test_the_environment_password_needs_no_terminal(tmp_path, monkeypatch):
    assert deploy.first_user_password({"NOTES_USER_PASSWORD": "Aa1!x-SENTINEL"}, interactive=False, generate=False) == ("Aa1!x-SENTINEL", False)


def test_bao_put_sends_the_token_and_the_values_on_stdin_only(monkeypatch, tmp_path):
    import zitadel_app_user as zau
    env_file = tmp_path / "c.env"
    env_file.write_text("OPENBAO_ADMIN_TOKEN=SENTINEL-bao\n")
    seen = {}
    def fake_run(argv, **kw):
        seen.update(argv=argv, input=kw["input"])
        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()
    monkeypatch.setattr(zau.subprocess, "run", fake_run)
    zau.bao_put(env_file, "secret/proj-notes/first-user", {"password": "Aa1!SENTINEL-pw"})
    assert "SENTINEL" not in " ".join(seen["argv"]) and seen["input"].startswith("SENTINEL-bao\n") and "Aa1!SENTINEL-pw" in seen["input"]
