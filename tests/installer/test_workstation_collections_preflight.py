"""The workstation's Ansible collections, checked before any host contact (fix-workstation-collections-preflight).

`apply --install-missing` and the `platform_preflight` role of `platform-bootstrap.yml` read `ansible/requirements.yml`, list the
collections with the venv's `ansible-galaxy collection list --format json`, and stop with exit 2 `workstation_collections_missing`
when one is missing or below its minimum. `context` names them; `remedy.command` gives Galaxy and, for a Galaxy outage,
`python -m ensurepip --upgrade` and `python -m pip install ansible==<pinned>` in the same venv. Offline: injected listings and a fake
`ansible-galaxy`; the role's two tasks run under the real ansible-playbook.
"""
from __future__ import annotations
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import ansible_bin
import collections_check as cc
import consumer_apply as ca
import consumer_install as ci
from test_local_mode_install import EXPOSE, FIRST_RUN_ENV, FakeInstaller, TODAY, manifest_with, workstation_for
from test_consumer_apply_launcher import FakeRunner, facts_doc, result_of
from test_local_mode_registration import FakeCluster, repo  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
REQUIREMENTS = REPO / "ansible" / "requirements.yml"
PRESENT = {"community.docker": "5.4.1", "community.general": "13.5.2", "ansible.posix": "2.2.2", "community.crypto": "3.6.0"}


def listing(*paths: dict[str, str]) -> str:
    """`ansible-galaxy collection list --format json`: one mapping per search path, in order."""
    return json.dumps({f"/path/{i}/ansible_collections": {n: {"version": v} for n, v in cols.items()} for i, cols in enumerate(paths)})


def galaxy_run(text: str, rc: int = 0):
    calls = []

    def run(argv):
        calls.append(list(argv))
        return rc, text
    run.calls = calls
    return run


def check(text: str, rc: int = 0, galaxy: Path = Path("/home/dev/venv/devinfra/bin/ansible-galaxy")):
    run = galaxy_run(text, rc)
    return cc.check(galaxy=galaxy, requirements=REQUIREMENTS, run=run), run


# --- the pure check --------------------------------------------------------------------------------------------------------------------
def test_the_minimums_come_from_requirements_yml():
    wanted = dict(cc.required(REQUIREMENTS))
    assert set(wanted) == set(PRESENT) and all(wanted.values()), wanted


def test_present_collections_pass_and_the_venv_ansible_galaxy_is_asked():
    result, run = check(listing(PRESENT))
    assert result["ok"] is True and result["missing"] == [] and result["command"] is None
    assert run.calls == [["/home/dev/venv/devinfra/bin/ansible-galaxy", "collection", "list", "--format", "json"]]


def test_a_missing_collection_is_named():
    result, _ = check(listing({k: v for k, v in PRESENT.items() if k != "ansible.posix"}))
    assert result["ok"] is False and [m["name"] for m in result["missing"]] == ["ansible.posix"]
    assert result["missing"][0]["installed"] is None and "ansible.posix (missing)" in result["collections"]


def test_a_collection_below_its_minimum_is_named_with_both_versions():
    minimum = dict(cc.required(REQUIREMENTS))["community.docker"]
    result, _ = check(listing({**PRESENT, "community.docker": "3.9.9"}))
    assert result["ok"] is False and result["collections"] == f"community.docker 3.9.9 < {minimum}"


def test_the_first_search_path_wins_like_ansible_loads_it():
    old_first = {"community.docker": "3.0.0"}
    result, _ = check(listing(old_first, PRESENT))  # ~/.ansible/collections shadows the bundled copy
    assert [m["name"] for m in result["missing"]] == ["community.docker"]
    result, _ = check(listing(PRESENT, old_first))
    assert result["ok"] is True


@pytest.mark.parametrize("text,rc,reason", [("", 127, "not installed in this venv"), ("not json", 0, "failed"), ("{}", 0, "")])
def test_no_listing_means_every_collection_is_missing(text, rc, reason):
    result, _ = check(text, rc)
    assert result["ok"] is False and len(result["missing"]) == len(PRESENT) and reason in result["reason"]


def test_the_remedy_gives_galaxy_and_the_galaxy_outage_path_in_the_same_venv():
    command = cc.remedy_command(Path.home() / "venv" / "devinfra" / "bin")
    galaxy, fallback = command.split(" || ")
    assert galaxy == "~/venv/devinfra/bin/ansible-galaxy collection install -r ansible/requirements.yml"
    assert fallback == ("{ ~/venv/devinfra/bin/python -m ensurepip --upgrade && "
                        f"~/venv/devinfra/bin/python -m pip install ansible=={cc.PINNED_ANSIBLE_VERSION}; }}")
    assert len(command) <= 400  # the result schema's remedy.command limit
    assert cc.remedy_command(Path("/opt/v/bin")).startswith("/opt/v/bin/ansible-galaxy ")


def test_the_pinned_version_equals_the_ci_pin():
    ci_vars = yaml.safe_load((REPO / ".gitlab-ci.yml").read_text(encoding="utf-8"))["variables"]
    assert cc.PINNED_ANSIBLE_VERSION == ci_vars["ANSIBLE_PACKAGE_VERSION"]


def test_the_cli_prints_one_json_document_and_exits_0_or_2():
    out = io.StringIO()
    assert cc.main(["--requirements", str(REQUIREMENTS), "--galaxy", "/v/bin/ansible-galaxy"], run=galaxy_run(listing(PRESENT)), out=out) == 0
    assert json.loads(out.getvalue())["code"] is None
    out = io.StringIO()
    assert cc.main(["--requirements", str(REQUIREMENTS), "--galaxy", "/v/bin/ansible-galaxy"], run=galaxy_run("{}"), out=out) == 2
    doc = json.loads(out.getvalue())
    assert doc["code"] == "workstation_collections_missing" and doc["message"].startswith("workstation_collections_missing: ")
    assert "ensurepip" in doc["message"] and "community.docker (missing)" in doc["message"]


def test_an_unreadable_requirements_file_fails_closed(tmp_path):
    out = io.StringIO()
    assert cc.main(["--requirements", str(tmp_path / "absent.yml"), "--galaxy", "/v/bin/ansible-galaxy"], run=galaxy_run("{}"), out=out) == 2


# --- apply --install-missing --------------------------------------------------------------------------------------------------------------
class NoHost:
    """A Proxmox reader that fails the test when called: the check must stop before any host contact."""
    def __call__(self, _env):
        raise AssertionError("apply contacted the Proxmox host before the collection check stopped it")


def _apply(repo, probe, *, install_missing=True, cluster=None):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = cluster or NoHost()
    installer = FakeInstaller(repo, FakeCluster(vnets=[]))
    out = io.StringIO()
    code = ca.run_apply(manifest_with(repo, EXPOSE), "cluster.dev.env", "json", 2, out=out, runner=FakeRunner(facts=facts_doc()),
                        state_dir=repo / ".apply-state", repo_root=repo, probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY,
                        install_missing=install_missing, installer=installer, route_probe=lambda _e, _v: (True, "ok"),
                        workstation=workstation_for(repo), environ={"PATH": "/usr/bin"}, collections_probe=probe)
    return code, result_of(out.getvalue()), installer


def _probe(text, rc=0):
    calls = []

    def probe(root):
        calls.append(root)
        return cc.check(galaxy=Path.home() / "venv/devinfra/bin/ansible-galaxy", requirements=root / cc.REQUIREMENTS, run=galaxy_run(text, rc))
    probe.calls = calls
    return probe


@pytest.mark.parametrize("cols,named", [({k: v for k, v in PRESENT.items() if k != "community.crypto"}, "community.crypto (missing)"),
                                        ({**PRESENT, "ansible.posix": "1.4.0"}, "ansible.posix 1.4.0 <")], ids=["missing", "too-old"])
def test_apply_stops_with_exit_2_before_any_host_contact(repo, cols, named):
    (repo / "ansible").mkdir(exist_ok=True)
    (repo / "ansible/requirements.yml").write_bytes(REQUIREMENTS.read_bytes())
    code, doc, installer = _apply(repo, _probe(listing(cols)))
    (err,) = doc["errors"]
    assert code == 2 and err["code"] == "workstation_collections_missing" and err["retryable"] is False
    assert named in err["context"]["collections"] and err["context"]["step"] == "preflight" and named in err["message"]
    command = err["remedy"]["command"]
    assert "ansible-galaxy collection install -r ansible/requirements.yml" in command
    assert "-m ensurepip --upgrade" in command and f"-m pip install ansible=={cc.PINNED_ANSIBLE_VERSION}" in command
    assert installer.calls == [] and doc["mutated"] is False and not (repo / ".apply-state").exists(), "nothing ran, no lock"


def test_apply_with_the_collections_present_goes_on_to_the_platform(repo):
    (repo / "ansible").mkdir(exist_ok=True)
    (repo / "ansible/requirements.yml").write_bytes(REQUIREMENTS.read_bytes())
    probe = _probe(listing(PRESENT))
    code, doc, installer = _apply(repo, probe, cluster=FakeCluster(vnets=[]))
    assert probe.calls == [repo] and "workstation_collections_missing" not in json.dumps(doc["errors"])
    assert installer.calls, "the installs ran after the check passed"


def test_apply_without_install_missing_does_not_check(repo):
    probe = _probe("{}")
    _apply(repo, probe, install_missing=False, cluster=FakeCluster())
    assert probe.calls == []


def test_the_default_probe_uses_the_ansible_galaxy_next_to_the_running_python(tmp_path):
    (tmp_path / "ansible").mkdir()
    (tmp_path / "ansible/requirements.yml").write_bytes(REQUIREMENTS.read_bytes())
    run = galaxy_run(listing(PRESENT))
    assert cc.venv_check(tmp_path, run=run)["ok"] is True
    assert run.calls[0][0] == str(Path(sys.executable).parent / "ansible-galaxy")
    assert cc.venv_check(tmp_path / "absent", run=run)["ok"] is False, "no requirements.yml: fail closed"


def test_the_result_schema_knows_the_code_and_the_context_key():
    schema = (REPO / "scripts/installer/consumer-apply-result.schema.json").read_text(encoding="utf-8")
    assert '"workstation_collections_missing"' in schema and '"collections"' in schema


# --- the platform_preflight role (platform-bootstrap.yml) ---------------------------------------------------------------------------------
ROLE_TASKS = REPO / "ansible/roles/platform_preflight/tasks/main.yml"
FIRST, LAST = "Preflight | Check the venv's Ansible collections", "Preflight | Halt when an Ansible collection is missing"


def _role_tasks():
    tasks = yaml.safe_load(ROLE_TASKS.read_text(encoding="utf-8"))
    start = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith(FIRST))
    end = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith(LAST))
    return tasks[start:end + 1], start, tasks


def test_the_role_checks_before_any_task_that_can_reach_the_host():
    _, start, tasks = _role_tasks()
    before = tasks[:start]
    assert not any("delegate_to" in t or "ansible.builtin.uri" in t for t in before), "only local steps come before the check"
    assert any("delegate_to" in t or "ansible.builtin.uri" in t for t in tasks[start:]), "the host probes come after it"


def _play(tmp_path, galaxy_stdout: str):
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    # A wrapper, not a symlink: the interpreter must start from this venv's path to see its site-packages (PyYAML).
    (venv / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    (venv / "python").chmod(0o755)
    (venv / "ansible-galaxy").write_text("#!/bin/sh\ncat <<'EOF'\n" + galaxy_stdout + "\nEOF\n", encoding="utf-8")
    (venv / "ansible-galaxy").chmod(0o755)
    tasks, _, _ = _role_tasks()
    defaults = yaml.safe_load((REPO / "ansible/roles/platform_preflight/defaults/main.yml").read_text(encoding="utf-8"))
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "vars": {"platform_venv_python": str(venv / "python"), "platform_repo_root": str(REPO),
                      "platform_collections_check_helper": defaults["platform_collections_check_helper"],
                      "platform_collections_requirements": defaults["platform_collections_requirements"]},
             "tasks": tasks}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False", "PYTHONPATH": str(REPO / "scripts/installer")}
    return subprocess.run([ansible_bin.find() or "ansible-playbook", "-i", "localhost,", str(tmp_path / "play.yml")],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


@ansible_bin.needs_ansible
@pytest.mark.parametrize("cols,named", [({k: v for k, v in PRESENT.items() if k != "community.general"}, "community.general (missing)"),
                                        ({**PRESENT, "community.crypto": "1.9.0"}, "community.crypto 1.9.0 <")], ids=["missing", "too-old"])
def test_the_role_halts_with_the_code_and_both_install_paths(tmp_path, cols, named):
    proc = _play(tmp_path, listing(cols))
    text = proc.stdout + proc.stderr  # ansible-core 2.21 prints the failed task's message on stderr
    assert proc.returncode == 2, text[-2000:]
    assert "workstation_collections_missing: " in text and named in text
    assert "collection install -r ansible/requirements.yml" in text and "-m ensurepip --upgrade" in text
    assert f"ansible=={cc.PINNED_ANSIBLE_VERSION}" in text


@ansible_bin.needs_ansible
def test_the_role_passes_when_every_collection_is_present(tmp_path):
    proc = _play(tmp_path, listing(PRESENT))
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-2000:]


# --- the docs and the changelog -----------------------------------------------------------------------------------------------------------
def test_the_readme_and_the_changelog_give_the_galaxy_outage_fallback_with_ensurepip():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "~/venv/devinfra/bin/python -m ensurepip --upgrade" in readme
    assert f"~/venv/devinfra/bin/python -m pip install ansible=={cc.PINNED_ANSIBLE_VERSION}" in readme
    assert "workstation_collections_missing" in readme
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    unreleased, rest = changelog.split("## [0.24.0]", 1)
    assert "workstation_collections_missing" in unreleased
    v024 = rest.split("## [0.23.1]", 1)[0]
    assert "-m ensurepip --upgrade" in v024 and "`pip install ansible==14.7.0` into" not in v024, "the released fallback is corrected"


def test_the_apply_reference_documents_the_code():
    reference = (REPO / "docs/CONSUMER-APPLY-REFERENCE.md").read_text(encoding="utf-8")
    assert reference.count("workstation_collections_missing") >= 2 and "ensurepip" in reference
