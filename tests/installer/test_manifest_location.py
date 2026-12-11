"""The manifest outside the clone (agent-skill AS-MAN-01 to 07, A1).

The pure location rules, then the launcher with an external manifest in an "app repository" next to a temporary clone: apply syncs it
into the clone and copies the handoff back; plan, status and refresh-credential run on a snapshot; commands name absolute paths.
GitLab mode keeps the Proxmox cluster out of these tests (local mode reuses the same code path after its registration). Offline.
"""
from __future__ import annotations
import hashlib
import io
import json
import stat
from pathlib import Path
import pytest
import yaml
import consumer_apply as ca
import consumer_apply_result as res
import consumer_manifest_location as mloc
import consumer_register as creg
from test_consumer_apply_launcher import EXAMPLES, FakeRunner, closure_error, facts_doc, repo, result_of  # noqa: F401
from test_consumer_register import ENV, FakeGitLab, TODAY

SLUG = "example-db"
PROBE = {"pki": True, "reverse_proxy": True, "dns": True, "observability": True, "mail": True}


@pytest.fixture()
def app(tmp_path, repo):
    """An application repository beside the clone, with its manifest in thepudding/ (D-2), and the slug registered in the clone."""
    (repo / "infra" / "platform-foundation" / "projects.yaml").write_text(yaml.safe_dump({"projects": [{"slug": SLUG, "vlan_id": 102}]}),
                                                                       encoding="utf-8")
    root = tmp_path / "my-app"
    (root / "thepudding").mkdir(parents=True)
    (root / "thepudding" / "consumer-manifest.yml").write_text((EXAMPLES / "database-only.yml").read_text(encoding="utf-8"), encoding="utf-8")
    return root


def source(app: Path) -> Path:
    return app / "thepudding" / "consumer-manifest.yml"


def argv_value(argv, key):
    return next(a.split("=", 1)[1] for a in argv if a.startswith(f"{key}="))


def apply(repo, manifest, runner, cluster_env="cluster.dev.env"):
    out = io.StringIO()
    code = ca.run_apply(str(manifest), cluster_env, "json", 2, out=out, runner=runner, state_dir=repo / ".apply-state", repo_root=repo,
                        probe=lambda *_a, **_k: PROBE)
    return code, result_of(out.getvalue())


def read(repo, operation, manifest, runner, update_handoff=False):
    out = io.StringIO()
    code = ca.run_read(operation, str(manifest), "cluster.dev.env", "json", update_handoff, 2, out=out, runner=runner,
                       state_dir=repo / ".apply-state", repo_root=repo)
    return code, json.loads(out.getvalue())


SUCCEEDED = {"schema_version": 1, "result": {"status": "succeeded", "exit_code": 0, "counts": {"created": 1, "reused": 0, "pending": 0,
                                                                                                "failed": 0}, "errors": []}}


# --- the pure rules ----------------------------------------------------------------------------------------------------------------


def test_a_relative_argument_resolves_against_the_working_directory_first_then_the_clone(tmp_path, repo):  # AS-MAN-05
    here = tmp_path / "elsewhere"
    here.mkdir()
    (here / "local.yml").write_text("x", encoding="utf-8")
    assert mloc.resolve_arg("local.yml", repo, here) == (here / "local.yml").resolve()
    assert mloc.resolve_arg("cluster.dev.env", repo, here) == (repo / "cluster.dev.env").resolve(), "not here: the clone, as in v0.19.0"
    assert mloc.resolve_arg(str(here / "local.yml"), repo, tmp_path) == (here / "local.yml").resolve()


def test_locate_keeps_the_v0_19_rules_inside_the_clone_and_accepts_any_directory_outside(tmp_path, repo):  # AS-MAN-01
    inside = repo / "infra" / "projects" / SLUG / "consumer-manifest.yml"
    assert mloc.locate(inside, repo, SLUG) == mloc.Location(False, inside, f"infra/projects/{SLUG}/consumer-manifest.yml", SLUG)
    with pytest.raises(mloc.LocationError) as caught:
        mloc.locate(repo / "infra" / "projects" / "other" / "consumer-manifest.yml", repo, SLUG)
    assert caught.value.code == "slug_path_mismatch"
    outside = tmp_path / "app" / "thepudding" / "consumer-manifest.yml"
    found = mloc.locate(outside, repo, SLUG)
    assert found.external and found.clone_rel == f"infra/projects/{SLUG}/consumer-manifest.yml"
    assert found.handoff_copy == tmp_path / "app" / "thepudding" / "consumer-handoff.yml"
    with pytest.raises(mloc.LocationError) as caught:
        mloc.locate(tmp_path / "my app" / "consumer-manifest.yml", repo, SLUG)
    assert caught.value.code == "manifest_path_unsupported"  # AS-MAN-02a: the handoff's command pattern


@pytest.mark.parametrize("clone, handoff_sha, expected", [
    (None, None, "write"),
    (b"new", None, "keep"),
    (b"old", hashlib.sha256(b"old").hexdigest(), "write"),
    (b"edited", hashlib.sha256(b"old").hexdigest(), "conflict"),
    (b"edited", None, "conflict"),
])
def test_the_sync_decision(clone, handoff_sha, expected):  # AS-MAN-02
    assert mloc.sync_decision(b"new", clone, handoff_sha) == expected


def test_commands_name_the_home_directory_as_tilde_and_the_launcher_by_absolute_path(repo):  # AS-MAN-04
    assert mloc.display(Path.home() / "x" / "y.yml") == "~/x/y.yml"
    assert mloc.display(Path("/srv/y.yml")) == "/srv/y.yml"
    assert mloc.launcher(repo, False) == res.LAUNCHER
    assert mloc.launcher(repo, True) == f"~/venv/devinfra/bin/python {mloc.display(repo.resolve())}/scripts/installer/consumer_apply.py"


def test_a_snapshot_is_private_per_run_and_discard_touches_nothing_else(tmp_path, repo, app):
    location = mloc.locate(source(app), repo, SLUG)
    first, second = mloc.snapshot(location, repo), mloc.snapshot(location, repo)
    assert first != second and first.startswith(".apply-state/manifests/")
    assert (repo / first).read_bytes() == source(app).read_bytes() and stat.S_IMODE((repo / first).stat().st_mode) == 0o600
    mloc.discard(first, repo)
    assert not (repo / first).exists() and not (repo / first).parent.exists()
    clone_copy = repo / location.clone_rel
    clone_copy.parent.mkdir(parents=True)
    clone_copy.write_text("kept", encoding="utf-8")
    mloc.discard(location.clone_rel, repo)
    mloc.discard(None, repo)
    assert clone_copy.read_text(encoding="utf-8") == "kept"
    inside = mloc.locate(clone_copy, repo, SLUG)
    assert mloc.snapshot(inside, repo) == location.clone_rel, "inside the clone there is no snapshot"


# --- apply ------------------------------------------------------------------------------------------------------------------------


def test_apply_syncs_the_external_manifest_runs_on_the_clone_copy_and_copies_the_handoff(repo, app):  # AS-MAN-02, 03, 07
    runner = FakeRunner(facts=facts_doc(mutated=True), handoff=SUCCEEDED)
    code, doc = apply(repo, source(app), runner)
    assert code == 0 and doc["handoff"] == {"path": f"infra/projects/{SLUG}/consumer-handoff.yml", "written": True}
    argv = runner.calls[0]["argv"]
    assert argv_value(argv, "consumer_manifest_path") == f"infra/projects/{SLUG}/consumer-manifest.yml"
    assert (repo / "infra" / "projects" / SLUG / "consumer-manifest.yml").read_bytes() == source(app).read_bytes()
    copy = app / "thepudding" / "consumer-handoff.yml"
    assert copy.read_bytes() == (repo / "infra" / "projects" / SLUG / "consumer-handoff.yml").read_bytes()
    assert sorted(p.name for p in (app / "thepudding").iterdir()) == ["consumer-handoff.yml", "consumer-manifest.yml"], "nothing else in the app"


def test_apply_with_an_external_manifest_names_absolute_paths_in_its_commands(repo, app):  # AS-MAN-04
    runner = FakeRunner(rc=2, facts=facts_doc(stopped="bootstrap", hint="run_failed", mutated=True))
    code, doc = apply(repo, source(app), runner)
    launcher = f"~/venv/devinfra/bin/python {mloc.display(repo.resolve())}/scripts/installer/consumer_apply.py"
    expected = f"{launcher} apply --manifest {mloc.display(source(app).resolve())} --cluster-env {mloc.display((repo / 'cluster.dev.env').resolve())}"
    assert code == 5 and doc["errors"][0]["remedy"]["command"] == expected
    assert argv_value(runner.calls[0]["argv"], "consumer_retry_command") == expected
    # The roles join cluster_env_file onto the clone (found live, A7): inside the clone it stays relative, as in v0.19.0.
    assert argv_value(runner.calls[0]["argv"], "cluster_env_file") == "cluster.dev.env"


def test_inside_the_clone_the_commands_stay_relative(repo, app):  # AS-MAN-04: v0.19.0 unchanged
    target = repo / "infra" / "projects" / SLUG / "consumer-manifest.yml"
    target.parent.mkdir(parents=True)
    target.write_bytes(source(app).read_bytes())
    code, doc = apply(repo, f"infra/projects/{SLUG}/consumer-manifest.yml",
                      FakeRunner(rc=2, facts=facts_doc(stopped="bootstrap", hint="run_failed", mutated=True)))
    assert code == 5 and doc["errors"][0]["remedy"]["command"] == res.retry_command(f"infra/projects/{SLUG}/consumer-manifest.yml", "cluster.dev.env")
    assert not (app / "thepudding" / "consumer-handoff.yml").exists()


def test_a_clone_copy_changed_since_the_last_apply_is_a_conflict_and_nothing_runs(repo, app):  # AS-MAN-02
    clone_copy = repo / "infra" / "projects" / SLUG / "consumer-manifest.yml"
    clone_copy.parent.mkdir(parents=True)
    clone_copy.write_text(source(app).read_text(encoding="utf-8") + "# edited in the clone\n", encoding="utf-8")
    before = clone_copy.read_bytes()
    runner = FakeRunner(facts=facts_doc())
    code, doc = apply(repo, source(app), runner)
    assert code == 2 and doc["errors"][0]["code"] == "manifest_source_conflict" and runner.calls == []
    assert clone_copy.read_bytes() == before and not (repo / ".apply-state" / "facts").exists()


def test_a_clone_copy_unchanged_since_the_last_apply_is_replaced(repo, app):  # AS-MAN-02
    clone_dir = repo / "infra" / "projects" / SLUG
    clone_dir.mkdir(parents=True)
    old = b"slug: example-db\n# the manifest of the last apply\n"
    (clone_dir / "consumer-manifest.yml").write_bytes(old)
    (clone_dir / "consumer-handoff.yml").write_text(yaml.safe_dump({"manifest": {"sha256": hashlib.sha256(old).hexdigest()}}), encoding="utf-8")
    code, _doc = apply(repo, source(app), FakeRunner(facts=facts_doc()))
    assert code == 0 and (clone_dir / "consumer-manifest.yml").read_bytes() == source(app).read_bytes()


def test_gitlab_mode_writes_no_clone_copy_for_an_unregistered_slug(repo, app):  # AS-MAN-02, AS-MAN-06
    (repo / "infra" / "platform-foundation" / "projects.yaml").write_text(yaml.safe_dump({"projects": []}), encoding="utf-8")
    runner = FakeRunner(facts=facts_doc())
    code, doc = apply(repo, source(app), runner)
    assert code == 7 and doc["errors"][0]["code"] == "slug_not_registered" and runner.calls == []
    assert not (repo / "infra" / "projects" / SLUG).exists()
    assert doc["errors"][0]["remedy"]["command"].startswith(mloc.launcher(repo, True) + " register --manifest ")


def test_the_handoff_of_a_missing_service_is_copied_beside_the_manifest(repo, app):  # AS-MAN-03 (exit 4: the launcher writes it)
    facts = facts_doc(stopped="preflight", hint="missing_platform_service", preflight_errors={"database": [closure_error("SVC-03", "database")]})
    code, doc = apply(repo, source(app), FakeRunner(rc=2, facts=facts))
    assert code == 4 and doc["handoff"]["written"] is True
    clone_handoff = repo / "infra" / "projects" / SLUG / "consumer-handoff.yml"
    copy = app / "thepudding" / "consumer-handoff.yml"
    assert copy.read_bytes() == clone_handoff.read_bytes()
    written = yaml.safe_load(copy.read_text(encoding="utf-8"))
    assert written["manifest"]["path"] == f"infra/projects/{SLUG}/consumer-manifest.yml"
    assert written["manifest"]["sha256"] == hashlib.sha256(source(app).read_bytes()).hexdigest()


def test_relative_arguments_work_from_the_app_repository(repo, app, monkeypatch):  # AS-MAN-05
    monkeypatch.chdir(app)
    runner = FakeRunner(facts=facts_doc(), handoff=SUCCEEDED)
    code, _doc = apply(repo, "thepudding/consumer-manifest.yml", runner, cluster_env="cluster.dev.env")
    assert code == 0 and (app / "thepudding" / "consumer-handoff.yml").is_file()
    assert runner.calls[0]["cwd"] == repo, "the playbook runs in the clone"


def test_an_unsupported_cluster_env_path_is_refused_for_an_external_manifest(tmp_path, repo, app):  # AS-MAN-02a
    odd = tmp_path / "with space"
    odd.mkdir()
    (odd / "cluster.dev.env").write_text((repo / "cluster.dev.env").read_text(encoding="utf-8"), encoding="utf-8")
    runner = FakeRunner(facts=facts_doc())
    code, doc = apply(repo, source(app), runner, cluster_env=str(odd / "cluster.dev.env"))
    assert code == 2 and doc["errors"][0]["code"] == "manifest_path_unsupported" and runner.calls == []


# --- plan, status, refresh-credential, register -------------------------------------------------------------------------------------


class SnapshotRunner(FakeRunner):
    """Records the manifest the playbook would read, while it exists."""

    def __call__(self, argv, env, pass_fds, cwd):
        path = cwd / argv_value(argv, "consumer_manifest_path")
        self.seen = (argv_value(argv, "consumer_manifest_path"), path.read_bytes() if path.is_file() else None)
        return super().__call__(argv, env, pass_fds, cwd)


def test_plan_runs_on_a_snapshot_and_never_touches_the_clone_copy(repo, app):  # AS-MAN-02
    runner = SnapshotRunner(facts=facts_doc())
    read(repo, "plan", source(app), runner)
    rel, content = runner.seen
    assert rel.startswith(".apply-state/manifests/") and content == source(app).read_bytes()
    assert not (repo / rel).exists(), "the snapshot is removed after the run"
    assert not (repo / "infra" / "projects" / SLUG).exists()


def test_status_update_handoff_compares_the_source_and_copies_the_handoff_back(repo, app):  # AS-MAN-02, 03
    facts = facts_doc(stopped="preflight", hint="missing_platform_service", preflight_errors={"database": [closure_error("SVC-03", "database")]})
    assert apply(repo, source(app), FakeRunner(rc=2, facts=facts))[0] == 4
    source(app).write_text(source(app).read_text(encoding="utf-8") + "# changed after apply\n", encoding="utf-8")
    runner = FakeRunner(facts=facts_doc())
    code, doc = read(repo, "status", source(app), runner, update_handoff=True)
    assert code == 2 and doc["errors"][0]["code"] == "handoff_stale" and runner.calls == []


def test_refresh_credential_runs_on_a_snapshot_with_an_absolute_retry(repo, app):  # AS-MAN-02, 04
    out = io.StringIO()
    runner = SnapshotRunner(rc=2, facts=facts_doc(stopped="bootstrap", hint="run_failed"))
    code = ca.run_refresh(str(source(app)), "cluster.dev.env", "json", 2, out=out, runner=runner, state_dir=repo / ".apply-state", repo_root=repo,
                          environ={})
    doc = result_of(out.getvalue())
    assert code == 5 and runner.seen[0].startswith(".apply-state/manifests/")
    assert doc["errors"][0]["remedy"]["command"].startswith(mloc.launcher(repo, True) + " refresh-credential --manifest "
                                                            + mloc.display(source(app).resolve()))
    assert not (repo / "infra" / "projects" / SLUG).exists()


def test_register_in_gitlab_mode_commits_the_external_manifest(repo, app):  # AS-MAN-06
    import shutil
    import consumer_registry_gate as gate

    shutil.copy(Path(ca.REPO_ROOT) / gate.REGISTRY, repo / gate.REGISTRY)
    fake = FakeGitLab()
    out = io.StringIO()
    clock = iter(range(0, 100000, 10))
    code = ca.run_register(str(source(app)), "cluster.dev.env", "json", 0, 2, out=out, gitlab=creg.GitLab(ENV, fake),
                           state_dir=repo / ".apply-state", repo_root=repo, environ=ENV, today=TODAY, sleep=lambda _s: None,
                           clock=lambda: next(clock))
    doc = result_of(out.getvalue())
    assert code == 10 and doc["registration"]["merged"] is False
    branch = next(b for name, b in fake.branches.items() if name != "main")
    assert branch[f"infra/projects/{SLUG}/consumer-manifest.yml"] == source(app).read_bytes()
    assert doc["errors"][0]["remedy"]["command"].startswith(mloc.launcher(repo, True) + " register --manifest ")
    assert not (repo / "infra" / "projects" / SLUG).exists(), "register writes nothing in the clone in GitLab mode"
    assert "SENTINEL" not in json.dumps(doc)
