"""``consumer_apply.py deploy`` (agent-skill AS-DEP-01 to 09, A2).

The pure parts (service selection, the overlay, output filtering, the archive, the guest script), then the whole action against a
temporary clone and an app repository (a real git work tree) with a fake runner for ssh, curl and git where needed. Offline.
"""
from __future__ import annotations
import copy
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path
import pytest
import yaml
import consumer_apply as ca
import consumer_apply_lock as lock_mod
import consumer_deploy as cd
import consumer_manifest_location as mloc
from test_consumer_apply_launcher import EXAMPLES, repo  # noqa: F401

SLUG = "example-db"
HANDOFF = {
    "slug": SLUG, "platform_domain": "platform.example.test", "result": {"exit_code": 0},
    "manifest": {"path": f"infra/projects/{SLUG}/consumer-manifest.yml", "schema_version": 2, "sha256": "set-by-the-fixture"},
    "services": {
        "secrets": {"status": "created", "app_secret_refs": [{"env": "DATABASE_URL", "path": "secret/data/x/db", "field": "url", "state": "present"},
                                                             {"env": "OIDC_CLIENT_SECRET", "path": "secret/data/x/oidc", "field": "s", "state": "present"}]},
        "sso": {"status": "created", "public_env": [{"env": "OIDC_ISSUER", "value": "https://auth.platform.example.test"}],
                "applications": [{"name": "web", "app_type": "confidential-web", "client_id": 333,
                                  "redirect_uris": ["https://example-db.platform.example.test/auth/callback"]}]},
        "object_storage": {"status": "created", "public_env": [{"env": "AWS_ENDPOINT_URL_S3", "value": "https://s3.platform.example.test"}],
                           "buckets": [{"purpose": "attachments", "name": "proj-x-attachments"}]},
        "workload": {"status": "created", "ready": True, "address": "10.0.102.11", "stack_dir": "/opt/compose/example-db-workload",
                     "access": {"ssh": {"host": "10.0.102.11", "user": "root"}}},
        "expose": {"status": "pending", "url": "https://example-db.platform.example.test",
                   "endpoint": {"host": "example-db.platform.example.test", "port": 443}, "ingress": {"host": "10.0.20.12", "port": 443},
                   "backend": {"port": 8080, "health_path": "/healthz"}}},
    "platform": {"pki": {"ca_bundle": {"control_node_path": ".pki/platform-root-ca.pem",
                                       "guest_path": "/usr/local/share/ca-certificates/platform-root-ca.crt"}},
                 "dns": {"resolver": {"host": "10.0.20.25", "port": 53}}},
}
COMPOSE = {"services": {"web": {"build": ".", "ports": ["8080:8080"], "environment": {"LOG_LEVEL": "info"}}}}


# --- the pure parts --------------------------------------------------------------------------------------------------------------


def test_the_overlay_sets_the_platform_values_for_the_app_service():  # AS-DEP-03
    over = cd.overlay(HANDOFF, "web", COMPOSE["services"]["web"])["services"]["web"]
    assert over["env_file"] == [f"/opt/compose/{SLUG}-openbao-agent/rendered/secrets.env"]
    assert over["environment"] == {
        "OIDC_ISSUER": "https://auth.platform.example.test", "AWS_ENDPOINT_URL_S3": "https://s3.platform.example.test", "OIDC_CLIENT_ID": "333",
        "OIDC_REDIRECT_URI": "https://example-db.platform.example.test/auth/callback", "S3_BUCKET_ATTACHMENTS": "proj-x-attachments",
        "S3_BUCKET": "proj-x-attachments", "SSL_CERT_FILE": "/etc/pudding/ca.pem", "PUDDING_SECRETS_FILE": "/run/pudding/secrets.env"}
    assert over["volumes"] == ["/usr/local/share/ca-certificates/platform-root-ca.crt:/etc/pudding/ca.pem:ro",
                               f"/opt/compose/{SLUG}-openbao-agent/rendered/secrets.env:/run/pudding/secrets.env:ro"]
    assert over["dns"] == ["10.0.20.25"]
    assert not any(n in json.dumps(over["environment"]) for n in ("DATABASE_URL", "OIDC_CLIENT_SECRET")), "secrets arrive only in the file"


def test_the_app_wins_on_every_key_it_sets():  # AS-DEP-03, D-4
    own = {"environment": ["OIDC_ISSUER=https://mine", "SSL_CERT_FILE=/mine.pem"], "volumes": ["./ca.pem:/etc/pudding/ca.pem:ro"],
           "dns": ["1.1.1.1"]}
    over = cd.overlay(HANDOFF, "web", own)["services"]["web"]
    assert "OIDC_ISSUER" not in over["environment"] and "SSL_CERT_FILE" not in over["environment"]
    assert over["volumes"] == [f"/opt/compose/{SLUG}-openbao-agent/rendered/secrets.env:/run/pudding/secrets.env:ro"]
    assert "dns" not in over
    own_long = {"environment": {"S3_BUCKET": "x"}, "volumes": [{"type": "bind", "source": "/a", "target": "/run/pudding/secrets.env"}]}
    over = cd.overlay(HANDOFF, "web", own_long)["services"]["web"]
    assert "S3_BUCKET" not in over["environment"] and over["volumes"] == ["/usr/local/share/ca-certificates/platform-root-ca.crt:/etc/pudding/ca.pem:ro"]


def test_without_secrets_and_without_a_ca_the_overlay_adds_neither():
    bare = copy.deepcopy(HANDOFF)
    del bare["services"]["secrets"]
    bare["platform"]["pki"]["ca_bundle"] = None
    over = cd.overlay(bare, "web", {})["services"]["web"]
    assert "env_file" not in over and "volumes" not in over
    assert "SSL_CERT_FILE" not in over["environment"] and "PUDDING_SECRETS_FILE" not in over["environment"]


@pytest.mark.parametrize("ports, found", [(["8080:8080"], {8080}), (["127.0.0.1:9000:8080"], {9000}), (["8080"], set()),
                                          ([{"target": 8080, "published": "8080"}], {8080}), (["8443:8443/tcp"], {8443}), ([], set())])
def test_published_ports(ports, found):
    assert cd.published_ports({"ports": ports}) == found


def test_service_selection():  # AS-DEP-01
    two = {"services": {"web": {"ports": ["8080:8080"]}, "db": {}, "worker": {"ports": ["9000:9000"]}}}
    assert cd.select_service(two, 8080) == "web"
    assert cd.select_service(two, 8080, "worker") == "worker", "--service wins"
    with pytest.raises(cd.DeployError) as caught:
        cd.select_service(two, 7000)
    assert caught.value.code == "compose_service_missing" and caught.value.context["candidates"] == ["db", "web", "worker"]
    with pytest.raises(cd.DeployError):
        cd.select_service(two, 8080, "nope")
    assert cd.select_service({"services": {"only": {}}}, None) == "only", "no expose: the only service"
    with pytest.raises(cd.DeployError):
        cd.select_service({"services": {"a": {"ports": ["8080:8080"]}, "b": {"ports": ["8080:8080"]}}}, 8080)


def test_output_filtering_drops_every_line_that_names_a_secret_variable():  # AS-DEP-05
    text = "step 1\nDATABASE_URL=postgresql://u:SENTINEL@h/db\nerror: boom\n  OIDC_CLIENT_SECRET is set\nlast"
    kept = cd.filter_output(text, cd.secret_names(HANDOFF))
    assert "SENTINEL" not in kept and "OIDC_CLIENT_SECRET" not in kept and kept.splitlines() == ["step 1", "error: boom", "last"]


def test_the_guest_script_swaps_starts_and_restores(tmp_path):  # AS-DEP-05
    script = cd.remote_script("/opt/compose/x y", SLUG, "deploy/compose.yaml")
    assert "cd '/opt/compose/x y'" in script, "the stack directory is quoted"
    assert ("docker compose -p example-db-app --project-directory src/deploy -f src/deploy/compose.yaml -f compose.pudding.yaml "
            "up -d --build --remove-orphans") in script
    assert script.index("tar -xf - -C .incoming") < script.index("mv .incoming/src src") < script.index("up -d --build")
    assert "mv .previous/src src" in script and script.rstrip().endswith("exit $rc")
    assert "--project-directory src -f src/compose.yaml" in cd.remote_script("/s", SLUG, "compose.yaml")


def test_the_archive_holds_the_files_under_src_and_the_overlay(tmp_path):
    (tmp_path / "a.txt").write_text("hello")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("x")
    buffer = io.BytesIO()
    assert cd.build_archive(tmp_path, ["a.txt", "sub/b.txt"], "services: {}\n", buffer) == 6
    buffer.seek(0)
    with tarfile.open(fileobj=buffer) as tar:
        assert sorted(tar.getnames()) == ["compose.pudding.yaml", "src/a.txt", "src/sub/b.txt"]


def git(path: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


@pytest.fixture()
def app(tmp_path, repo):
    """The app repository: a git work tree with the app, its Compose file, an ignored .env and the manifest in thepudding/ (D-2)."""
    root = tmp_path / "my-app"
    (root / "thepudding").mkdir(parents=True)
    (root / "thepudding" / "consumer-manifest.yml").write_text((EXAMPLES / "database-only.yml").read_text(encoding="utf-8"), encoding="utf-8")
    (root / "compose.yaml").write_text(yaml.safe_dump(COMPOSE), encoding="utf-8")
    (root / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (root / ".gitignore").write_text(".env\nthepudding/consumer-handoff.yml\n", encoding="utf-8")
    (root / ".env").write_text("LOCAL_SECRET=SENTINEL-local\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "compose.yaml", "app.py", ".gitignore", "thepudding/consumer-manifest.yml")
    (root / "notes.md").write_text("untracked, not ignored\n", encoding="utf-8")
    handoff = copy.deepcopy(HANDOFF)
    handoff["manifest"]["sha256"] = hashlib.sha256((root / "thepudding" / "consumer-manifest.yml").read_bytes()).hexdigest()
    target = repo / "infra" / "projects" / SLUG
    target.mkdir(parents=True)
    (target / "consumer-handoff.yml").write_text(yaml.safe_dump(handoff), encoding="utf-8")
    (root / "thepudding" / "consumer-handoff.yml").write_text(yaml.safe_dump(handoff), encoding="utf-8")
    (repo / ".pki").mkdir()
    (repo / ".pki" / "platform-root-ca.pem").write_text("CERT", encoding="utf-8")
    return root


def test_context_files_follow_git_and_leave_ignored_files_here(app):  # AS-DEP-04
    names = cd.context_files(app, no_git=False, exclude=["thepudding/consumer-handoff.yml"])
    assert names == [".gitignore", "app.py", "compose.yaml", "notes.md", "thepudding/consumer-manifest.yml"]
    everything = cd.context_files(app, no_git=True)
    assert ".env" in everything and not any(n.startswith(".git/") for n in everything)


def test_a_context_outside_git_needs_no_git(tmp_path):  # AS-DEP-04
    (tmp_path / "x").write_text("x")
    with pytest.raises(cd.DeployError) as caught:
        cd.context_files(tmp_path, no_git=False)
    assert caught.value.code == "context_not_git"
    assert cd.context_files(tmp_path, no_git=True) == ["x"]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Result:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_the_health_wait_classifies_the_outcome(tmp_path):  # AS-DEP-06
    def runner(codes):
        seq = iter(codes)
        calls = []

        def run(argv, **_kw):
            calls.append(argv)
            return Result(stdout=next(seq, codes[-1]).encode())
        return run, calls

    clock = Clock()
    run, calls = runner(["000", "502", "200"])
    assert cd.wait_healthy(HANDOFF, tmp_path / "none.pem", 60, run=run, sleep=clock.sleep, clock=clock) == "healthy"
    assert "example-db.platform.example.test:443:10.0.20.12" in calls[0] and "-k" in calls[0]
    clock = Clock()
    assert cd.wait_healthy(HANDOFF, tmp_path / "none.pem", 30, run=runner(["000"])[0], sleep=clock.sleep, clock=clock) == "unreachable"
    clock = Clock()
    assert cd.wait_healthy(HANDOFF, tmp_path / "none.pem", 30, run=runner(["000", "502"])[0], sleep=clock.sleep, clock=clock) == "unhealthy"


# --- the whole action ------------------------------------------------------------------------------------------------------------


class Guest:
    """ssh and curl stand-ins. git runs for real (the app fixture is a work tree)."""

    def __init__(self, *, rendered=True, up_rc=0, up_err=b"", health=("200",), diag=b"web  exited (1)\nDATABASE_URL=SENTINEL\n"):
        self.rendered, self.up_rc, self.up_err, self.health, self.diag = rendered, up_rc, up_err, list(health), diag
        self.calls: list[list[str]] = []
        self.archive: list[str] | None = None
        self.overlay: dict | None = None

    def __call__(self, argv, **kw):
        argv = list(argv)
        self.calls.append(argv)
        if argv[0] == "git":
            return subprocess.run(argv, capture_output=True, check=False)
        if argv[0] == "curl":
            return Result(stdout=(self.health.pop(0) if len(self.health) > 1 else self.health[0]).encode())
        assert argv[0] == "ssh"
        command = argv[-1]
        if command.startswith("test -s "):
            return Result(0 if self.rendered else 1)
        if "tar -xf -" in command:
            with tarfile.open(fileobj=kw["stdin"]) as tar:
                self.archive = sorted(tar.getnames())
                self.overlay = yaml.safe_load(tar.extractfile(cd.OVERLAY_NAME).read())
            return Result(self.up_rc, stderr=self.up_err)
        if " ps; " in command:
            return Result(stdout=self.diag)
        raise AssertionError(command)


def deploy(repo, app, guest, *, status_rc=0, extra=(), **kw):
    out = io.StringIO()
    seen = {}

    def status_step():
        seen["status"] = True
        return status_rc

    clock = Clock()  # one clock: sleep advances what the deadline reads, so a health wait always ends
    code = cd.run_deploy(str(app / "thepudding" / "consumer-manifest.yml"), "cluster.dev.env", str(app / "compose.yaml"), "json", out=out,
                         run=guest, sleep=clock.sleep, clock=clock, status_step=status_step, repo_root=repo, state_dir=repo / ".apply-state",
                         lock_timeout=1, ssh_options=["IdentityAgent=none"], **kw)
    doc = json.loads(out.getvalue())
    assert cd.validate_result(doc) == [], cd.validate_result(doc)
    return code, doc, seen


def test_a_deploy_ships_the_app_starts_it_waits_and_updates_the_handoff(repo, app):  # AS-DEP-01 to 08
    guest = Guest(health=("502", "200"))
    code, doc, seen = deploy(repo, app, guest)
    assert code == 0 and doc["outcome"] == "succeeded" and doc["health"] == "healthy" and doc["service"] == "web" and seen["status"]
    assert doc["app_url"] == "https://example-db.platform.example.test" and doc["handoff"] == {"path": f"infra/projects/{SLUG}/consumer-handoff.yml",
                                                                                                "updated": True}
    assert guest.archive == ["compose.pudding.yaml", "src/.gitignore", "src/app.py", "src/compose.yaml", "src/notes.md",
                             "src/thepudding/consumer-manifest.yml"], "no .env, no handoff copy, no .git"
    assert doc["files"]["count"] == 5
    assert guest.overlay["services"]["web"]["env_file"] == [f"/opt/compose/{SLUG}-openbao-agent/rendered/secrets.env"]
    ssh = next(c for c in guest.calls if c[0] == "ssh")
    assert ssh[:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"] and "IdentityAgent=none" in ssh and "root@10.0.102.11" in ssh
    assert doc["commands"]["retry"].startswith(mloc.launcher(repo, True) + " deploy --manifest ")
    assert "SENTINEL" not in json.dumps(doc) and not any("SENTINEL" in " ".join(c) for c in guest.calls)


def test_the_second_deploy_with_nothing_changed_exits_0_again(repo, app):  # AS-DEP-09
    assert deploy(repo, app, Guest())[0] == 0 and deploy(repo, app, Guest())[0] == 0


@pytest.mark.parametrize("change, code", [
    ("no_handoff", "handoff_missing"), ("stale", "handoff_stale"), ("not_ready", "workload_not_ready"), ("no_user", "ssh_user_unknown"),
])
def test_handoff_preconditions_stop_before_any_ssh(repo, app, change, code):  # AS-DEP-02
    path = repo / "infra" / "projects" / SLUG / "consumer-handoff.yml"
    handoff = yaml.safe_load(path.read_text(encoding="utf-8"))
    if change == "no_handoff":
        path.unlink()
    elif change == "stale":
        (app / "thepudding" / "consumer-manifest.yml").write_text((app / "thepudding" / "consumer-manifest.yml").read_text() + "# new\n")
    elif change == "not_ready":
        handoff["services"]["workload"]["ready"] = False
    else:
        handoff["services"]["workload"]["access"]["ssh"]["user"] = None
    if change in ("not_ready", "no_user"):
        path.write_text(yaml.safe_dump(handoff), encoding="utf-8")
    guest = Guest()
    result, doc, _ = deploy(repo, app, guest)
    assert result == 2 and doc["errors"][0]["code"] == code and not any(c[0] == "ssh" for c in guest.calls)


def test_an_unrendered_secrets_file_stops_before_the_copy(repo, app):  # AS-DEP-02
    guest = Guest(rendered=False)
    code, doc, _ = deploy(repo, app, guest)
    assert code == 2 and doc["errors"][0]["code"] == "secrets_not_rendered" and doc["errors"][0]["retryable"] is True
    assert guest.archive is None


def test_compose_problems_stop_before_any_ssh(repo, app, tmp_path):  # AS-DEP-02
    outside = tmp_path / "elsewhere.yaml"
    outside.write_text(yaml.safe_dump(COMPOSE))
    guest = Guest()
    out = io.StringIO()
    code = cd.run_deploy(str(app / "thepudding" / "consumer-manifest.yml"), "cluster.dev.env", str(outside), "json", context_arg=str(app),
                         out=out, run=guest, repo_root=repo, state_dir=repo / ".apply-state")
    assert code == 2 and json.loads(out.getvalue())["errors"][0]["code"] == "compose_outside_context"
    (app / "compose.yaml").write_text("services: [\n")
    assert deploy(repo, app, guest)[1]["errors"][0]["code"] == "compose_invalid"
    (app / "compose.yaml").write_text(yaml.safe_dump({"services": {"web": {"ports": ["9999:9999"]}, "db": {}}}))
    assert deploy(repo, app, guest)[1]["errors"][0]["code"] == "compose_service_missing"
    assert not any(c[0] == "ssh" for c in guest.calls)


def test_a_too_large_context_is_refused(repo, app):  # AS-DEP-04
    (app / "big.bin").write_bytes(b"x" * 300_000)
    code, doc, _ = deploy(repo, app, Guest(), max_context_mb=0.1)
    assert code == 2 and doc["errors"][0]["code"] == "context_too_large"


def test_a_failed_start_is_exit_5_with_filtered_output(repo, app):  # AS-DEP-05
    guest = Guest(up_rc=1, up_err=b"building web\nDATABASE_URL=postgresql://SENTINEL\nfailed to solve: no Dockerfile\n")
    code, doc, seen = deploy(repo, app, guest)
    error = doc["errors"][0]
    assert code == 5 and error["code"] == "deploy_failed" and "no Dockerfile" in error["context"]["output"]
    assert "SENTINEL" not in json.dumps(doc) and "status" not in seen


def test_an_app_that_never_gets_healthy_is_exit_5_with_its_logs(repo, app):  # AS-DEP-06
    code, doc, seen = deploy(repo, app, Guest(health=("502",)), health_timeout=30)
    error = doc["errors"][0]
    assert code == 5 and error["code"] == "health_timeout" and "exited (1)" in error["context"]["output"]
    assert "SENTINEL" not in error["context"]["output"] and doc["health"] == "unhealthy" and "status" not in seen


def test_an_unreachable_ingress_names_the_workstation_route(repo, app):  # AS-DEP-06
    code, doc, _ = deploy(repo, app, Guest(health=("000",)), health_timeout=30)
    assert code == 2 and doc["errors"][0]["code"] == "ingress_unreachable" and "10.0.0.0/16" in doc["errors"][0]["remedy"]["description"]


def test_a_failed_status_step_is_reported_with_its_command(repo, app):  # AS-DEP-07
    code, doc, _ = deploy(repo, app, Guest(), status_rc=2)
    assert code == 5 and doc["errors"][0]["code"] == "status_update_failed" and "--update-handoff" in doc["commands"]["retry"]


def test_a_held_lock_is_exit_6(repo, app):
    with lock_mod.ApplyLock(repo / ".apply-state", "other", "apply").acquire(1):
        code, doc, _ = deploy(repo, app, Guest())
    assert code == 6 and doc["errors"][0]["code"] in ("lock_held", "lock_timeout")


def test_the_launcher_dispatches_deploy_and_guards_its_options(capsys):
    assert ca.main(["deploy", "--manifest", "m.yml", "--cluster-env", "c.env"]) == 2
    assert ca.main(["apply", "--manifest", "m.yml", "--cluster-env", "c.env", "--compose", "x.yaml"]) == 2
    assert "--compose" in capsys.readouterr().err
