"""`apply --install-missing --stop-after <name>`: install in stages (fix-apply-stop-after).

`<name>` is `prerequisites` or a service of the install order (SVC-07, SVC-10, SVC-08, SVC-09, SVC-06, SVC-03). The installs run in the
usual order, under the apply lock, up to and including `<name>` (with the re-runs an install of it asks for, such as SVC-07 after
SVC-08); the apply playbook, the registration and the workstation DNS step do not run. The result is exit 0, outcome
`stopped_after_install`, `stopped_after` and the installs. An unknown name, or the option without `--install-missing` in local mode,
is exit 2 before anything runs. Offline: a fake installer plays each bootstrap.
"""
from __future__ import annotations
import io
from pathlib import Path

import pytest

import consumer_apply as ca
import consumer_apply_result as res
import consumer_install as ci
from test_consumer_apply_launcher import FakeRunner, facts_doc, result_of
from test_local_mode_install import EXPOSE, FIRST_RUN_ENV, TODAY, FakeInstaller, manifest_with, workstation_for
from test_local_mode_registration import GITLAB_ENV_TEXT, FakeCluster, registry, repo  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
SSO = ("sso:\n  app_registrations:\n    - name: web\n      app_type: public-spa\n      redirect_uris:\n"
       "        - \"https://${platform_domain}/cb\"\n")
OBJECT_STORAGE = "object_storage:\n  buckets:\n    - media\n"
FULL = EXPOSE + SSO + OBJECT_STORAGE  # every service of the install order


def run(repo, manifest, cluster, installer, stop_after, *, install_missing=True, fmt="json", runner=None):
    out = io.StringIO()
    runner = runner or FakeRunner(facts=facts_doc())
    code = ca.run_apply(manifest, "cluster.dev.env", fmt, 2, out=out, runner=runner, state_dir=repo / ".apply-state", repo_root=repo,
                        probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY, install_missing=install_missing, installer=installer,
                        route_probe=lambda _e, _v: (True, "ok"), workstation=workstation_for(repo),
                        environ={"PATH": "/usr/bin"}, stop_after=stop_after)
    return code, out.getvalue(), runner


def services(doc):
    return [i["service"] for i in doc["installs"] or []]


# --- the stop points ----------------------------------------------------------------------------------------------------------------------
def test_the_stop_points_are_the_install_order():
    assert ci.STOP_POINTS == ("prerequisites", "SVC-07", "SVC-10", "SVC-08", "SVC-09", "SVC-06", "SVC-03")
    assert ci.stop_rank("platform-foundation") == 0 and ci.stop_rank("SVC-03") == 6 and ci.stop_rank("SVC-99") == 7


def test_after_prerequisites_only_the_foundation_is_installed_and_nothing_else_runs(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    manifest = manifest_with(repo, FULL)
    code, text, runner = run(repo, manifest, cluster, installer, "prerequisites")
    doc = result_of(text)
    assert code == 0 and doc["exit_code"] == 0 and doc["outcome"] == "stopped_after_install" and doc["stopped_after"] == "prerequisites"
    assert services(doc) == ["platform-foundation"] and installer.order() == ["platform-bootstrap.yml"]
    assert runner.calls == [], "no apply playbook"
    assert doc["handoff"]["written"] is False and doc["registration"] is None and doc["errors"] == [] and doc["mutated"] is True
    assert manifest.split("/")[2] not in registry(repo), "no registration"


@pytest.mark.parametrize("stop,expected", [
    ("SVC-07", ["SVC-07"]),
    ("SVC-10", ["SVC-07", "SVC-10"]),
    ("SVC-08", ["SVC-07", "SVC-10", "SVC-08", "SVC-07"]),  # with the re-run SVC-08's install asks for
    ("SVC-09", ["SVC-07", "SVC-10", "SVC-08", "SVC-07", "SVC-09"]),
    ("SVC-06", ["SVC-07", "SVC-10", "SVC-08", "SVC-07", "SVC-09", "SVC-06"]),
    ("SVC-03", ["SVC-07", "SVC-10", "SVC-08", "SVC-07", "SVC-09", "SVC-06", "SVC-03"]),
])
def test_the_installs_run_in_order_up_to_and_including_the_stop_point(repo, stop, expected):
    cluster = FakeCluster()  # the prerequisites are installed (token and p20)
    installer = FakeInstaller(repo, cluster)
    code, text, runner = run(repo, manifest_with(repo, FULL), cluster, installer, stop)
    doc = result_of(text)
    assert code == 0 and doc["outcome"] == "stopped_after_install" and doc["stopped_after"] == stop
    assert services(doc) == expected and runner.calls == []
    assert all(i["outcome"] == "succeeded" for i in doc["installs"])


def test_staged_runs_install_the_same_order_as_one_run_and_the_last_one_applies(repo):
    cluster = FakeCluster()
    single = FakeInstaller(repo, cluster)
    one_shot_order = None
    # the reference: one run without --stop-after, in a copy of the starting state
    import shutil
    ref = repo.parent / "ref"
    shutil.copytree(repo, ref)
    ref_installer = FakeInstaller(ref, cluster)
    code, text, _ = run(ref, manifest_with(ref, FULL), cluster, ref_installer, None)
    assert code == 0
    one_shot_order = ref_installer.order()
    staged: list[str] = []
    for stop in ("SVC-07", "SVC-08", "SVC-06"):
        installer = FakeInstaller(repo, cluster)
        code, text, runner = run(repo, manifest_with(repo, FULL), cluster, installer, stop)
        assert code == 0 and result_of(text)["outcome"] == "stopped_after_install" and runner.calls == []
        staged += installer.order()
    last = FakeInstaller(repo, cluster)
    code, text, runner = run(repo, manifest_with(repo, FULL), cluster, last, None)
    doc = result_of(text)
    assert code == 0 and doc["outcome"] == "succeeded" and len(runner.calls) == 1, "the run without --stop-after applies"
    staged += last.order()
    assert staged == one_shot_order and single.calls == []


def test_a_stop_point_already_installed_installs_nothing_and_still_stops(repo):
    cluster = FakeCluster()
    run(repo, manifest_with(repo, FULL), cluster, FakeInstaller(repo, cluster), "SVC-10")
    again = FakeInstaller(repo, cluster)
    code, text, runner = run(repo, manifest_with(repo, FULL), cluster, again, "SVC-07")
    doc = result_of(text)
    assert code == 0 and doc["outcome"] == "stopped_after_install" and again.calls == [] and runner.calls == []
    assert doc["mutated"] is False


def test_the_lock_is_held_during_the_installs_and_released_after(repo):
    from consumer_apply_lock import probe
    cluster = FakeCluster()
    seen = {}

    class Watching(FakeInstaller):
        def __call__(self, argv, env, pass_fds, cwd, timeout, interactive):
            seen.setdefault("holder", probe(repo / ".apply-state"))
            return super().__call__(argv, env, pass_fds, cwd, timeout, interactive)

    code, _, _ = run(repo, manifest_with(repo, FULL), cluster, Watching(repo, cluster), "SVC-07")
    assert code == 0 and seen["holder"]["holder_action"] == "apply"
    assert probe(repo / ".apply-state") is None, "released"


def test_the_text_output_lists_the_installs_and_ends_with_the_outcome(repo):
    cluster = FakeCluster()
    code, text, _ = run(repo, manifest_with(repo, FULL), cluster, FakeInstaller(repo, cluster), "SVC-10", fmt="text")
    lines = text.strip().splitlines()
    assert code == 0 and lines[-1] == "OUTCOME: stopped_after_install (exit 0)"
    assert "INSTALL SVC-07: succeeded" in lines and "INSTALL SVC-10: succeeded" in lines
    assert any(line.startswith("STOPPED after SVC-10: the apply playbook did not run") for line in lines)


def test_a_failed_install_before_the_stop_point_is_exit_5_as_without_the_option(repo):
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster, fail_on="svc-10-bootstrap.yml")
    code, text, _ = run(repo, manifest_with(repo, FULL), cluster, installer, "SVC-08")
    doc = result_of(text)
    assert code == 5 and doc["outcome"] == "run_failed" and "stopped_after" not in doc


# --- refused before anything runs ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["svc-07", "SVC-01", "foundation", "", "SVC-07;id"])
def test_an_unknown_name_is_exit_2_before_anything_runs(repo, name):
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, text, runner = run(repo, manifest_with(repo, FULL), cluster, installer, name)
    doc = result_of(text)
    assert code == 2 and doc["errors"][0]["code"] == "usage_error" and "prerequisites, SVC-07" in doc["errors"][0]["message"]
    assert installer.calls == [] and runner.calls == [] and cluster.reads == 0 and not (repo / ".apply-state").exists()


def test_without_install_missing_it_is_exit_2(repo):
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, text, _ = run(repo, manifest_with(repo, FULL), cluster, installer, "SVC-07", install_missing=False)
    doc = result_of(text)
    assert code == 2 and doc["errors"][0]["code"] == "usage_error" and "--install-missing" in doc["errors"][0]["message"]
    assert installer.calls == []


def test_in_gitlab_mode_it_is_exit_2(repo):
    (repo / "cluster.dev.env").write_text(GITLAB_ENV_TEXT)
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, text, _ = run(repo, manifest_with(repo, FULL), cluster, installer, "SVC-07")
    assert code == 2 and result_of(text)["errors"][0]["code"] == "usage_error" and installer.calls == []


def test_the_cli_accepts_the_option_for_apply_only(monkeypatch):
    seen = {}
    monkeypatch.setattr(ca, "run_apply", lambda *a, **kw: seen.update(kw) or 0)
    assert ca.main(["apply", "--manifest", "m", "--cluster-env", "c", "--install-missing", "--stop-after", "SVC-08"]) == 0
    assert seen["stop_after"] == "SVC-08" and seen["install_missing"] is True
    assert ca.main(["plan", "--manifest", "m", "--cluster-env", "c", "--stop-after", "SVC-08"]) == 2


# --- the contract --------------------------------------------------------------------------------------------------------------------------
def test_the_extra_outcome_is_only_given_with_its_exit_code():
    kwargs = dict(slug="x", environment="dev", validation=None, facts=None, handoff_path=None, handoff_written=False, handoff_result=None,
                  errors=[])
    assert res.build_result(exit_code=0, outcome="stopped_after_install", **kwargs)["outcome"] == "stopped_after_install"
    assert res.build_result(exit_code=5, outcome="stopped_after_install", **kwargs)["outcome"] == "run_failed"
    assert res.EXTRA_OUTCOMES == {"stopped_after_install": 0}


def test_the_reference_and_the_skill_document_the_option():
    reference = (REPO / "docs/CONSUMER-APPLY-REFERENCE.md").read_text(encoding="utf-8")
    assert "--stop-after" in reference and "stopped_after_install" in reference and all(s in reference for s in ci.STOP_POINTS)
    skill = (REPO / "skills/thepudding/SKILL.md").read_text(encoding="utf-8")
    assert "--stop-after" in skill and "on a host shared with other automation, install in stages and check between them" in skill.lower()
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8").split("## [0.24.0]", 1)[0]
    assert "--stop-after" in changelog
