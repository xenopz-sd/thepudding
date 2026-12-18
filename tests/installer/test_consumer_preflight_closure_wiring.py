"""Preflight wiring tests (manifest-v2-contract S4; extended by the closure slice S6).

Row AT-IN02 (preflight half): preflight calls the validator with ``--format json`` and loads
``effective`` into the ``consumer_manifest`` fact, with no second read of the raw file. The static
checks read the task files; the functional checks RUN the real tasks with ``ansible-playbook`` (the
task definitions are extracted from the role, so a change to the role is exercised). Offline.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)
import sys  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
PREFLIGHT = REPO / "ansible" / "roles" / "consumer_preflight" / "tasks" / "main.yml"
HELLO = REPO / "ansible" / "roles" / "hello_workload_deploy" / "tasks" / "main.yml"
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
ANSIBLE = ansible_bin.path()
PYTHON = Path(sys.executable)


def _tasks(path: Path) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_preflight_loads_the_effective_manifest():  # AT-IN02
    text = PREFLIGHT.read_text(encoding="utf-8")
    tasks = _tasks(PREFLIGHT)
    validate = next(t for t in tasks if "consumer_manifest_helper" in str(t) and "--check" in str(t))
    argv = validate["ansible.builtin.command"]["argv"]
    assert argv[argv.index("--format") + 1] == "json"
    assert "--cluster-env-file" in argv
    load = next(t for t in tasks if t.get("name", "").startswith("Preflight | Load the effective Consumer_Manifest"))
    assert "consumer_manifest_result.effective" in str(load)
    # No second read of the raw manifest anywhere in the role.
    assert "from_yaml" not in text
    assert "lookup('ansible.builtin.file'" not in text.split("Load the effective Consumer_Manifest", 1)[1].split("INFO — declared", 1)[0]


def test_the_deploy_role_validates_and_reads_the_effective_manifest_too():
    text = HELLO.read_text(encoding="utf-8")
    assert "--format" in text and "hello_workload_manifest_result.effective" in text
    assert "(lookup('ansible.builtin.file', hello_workload_manifest_path) | from_yaml)" not in text
    assert "--cluster-env-file" in text


def test_no_role_implements_a_second_substitution_or_default():
    for tasks in sorted((REPO / "ansible" / "roles").glob("consumer_*/tasks/*.yml")):
        assert "regex_replace('\\$\\{" not in tasks.read_text(encoding="utf-8")


# --- Functional: run the real tasks -------------------------------------------------------------

pytestmark_ansible = ansible_bin.needs_ansible


def _play(tmp_path: Path, tasks: list[dict], extra_vars: dict) -> subprocess.CompletedProcess:
    tmp_path.mkdir(parents=True, exist_ok=True)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}]
    playbook = tmp_path / "play.yml"
    playbook.write_text(yaml.safe_dump(play), encoding="utf-8")
    (tmp_path / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n")
    env = {**os.environ, "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1"}
    return subprocess.run(
        [str(ANSIBLE), "-i", "localhost,", str(playbook), "-e", json.dumps(extra_vars)],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False,
    )


def _preflight_tasks() -> list[dict]:
    tasks = _tasks(PREFLIGHT)
    start = next(i for i, t in enumerate(tasks) if t.get("name", "").startswith("Preflight | Validate the Consumer_Manifest"))
    end = next(i for i, t in enumerate(tasks) if t.get("name", "").startswith("Preflight | Load the effective Consumer_Manifest"))
    return tasks[start : end + 1] + [{"ansible.builtin.debug": {"msg": "EFFECTIVE={{ consumer_manifest | to_json }}"}}]


def _vars(manifest: Path, env_file: Path, repo_root: Path) -> dict:
    return {
        "consumer_venv_python": str(PYTHON),
        "consumer_manifest_helper": "scripts/installer/consumer_manifest.py",
        "consumer_manifest_path": str(manifest),
        "consumer_repo_root": str(repo_root),
        "cluster_env_file": str(env_file),
        "consumer_slug": "x",
    }


@pytestmark_ansible
def test_the_real_preflight_tasks_publish_the_effective_manifest(tmp_path):
    env = tmp_path / "cluster.env"
    env.write_text("PLATFORM_DOMAIN=platform.example.test\n")
    manifest = tmp_path / "m.yml"
    manifest.write_text((EXAMPLES / "sso-spa.yml").read_text(encoding="utf-8"))
    proc = _play(tmp_path, _preflight_tasks(), _vars(manifest, env, REPO))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    line = next(l for l in proc.stdout.splitlines() if "EFFECTIVE=" in l)
    effective = json.loads(line.split("EFFECTIVE=", 1)[1].strip().rstrip('"').replace('\\"', '"'))
    # The roles see the derived name, the default and the RESOLVED redirect URI, not the raw `${...}`.
    assert effective["sso"]["org_name"] == "proj-example-spa"
    assert effective["sso"]["project_role_assertion"] is True
    assert effective["sso"]["app_registrations"][0]["redirect_uris"] == ["https://example-spa.platform.example.test/oauth/callback"]
    assert "${" not in json.dumps(effective)


@pytestmark_ansible
def test_the_real_preflight_tasks_name_every_offender(tmp_path):
    env = tmp_path / "cluster.env"
    env.write_text("PLATFORM_DOMAIN=platform.example.test\n")
    manifest = tmp_path / "m.yml"
    manifest.write_text("schema_version: 2\nslug: Bad_Slug\nexpose:\n  enabled: true\n  host: grafana\n")
    proc = _play(tmp_path, _preflight_tasks(), _vars(manifest, env, REPO))
    assert proc.returncode != 0
    out = proc.stdout + proc.stderr
    assert "pattern_violation /slug" in out and "expose_requires_workload /expose/enabled" in out
    assert "Nothing was provisioned" in out


@pytestmark_ansible
def test_a_dev_flag_manifest_follows_the_cluster_environment(tmp_path):
    manifest = tmp_path / "m.yml"
    manifest.write_text((EXAMPLES / "dev-flags.yml").read_text(encoding="utf-8"))
    prod = tmp_path / "prod.env"
    prod.write_text("PLATFORM_DOMAIN=platform.example.test\n")
    dev = tmp_path / "dev.env"
    dev.write_text("PLATFORM_DOMAIN=platform.example.test\nPLATFORM_ENVIRONMENT=dev\n")
    denied = _play(tmp_path, _preflight_tasks(), _vars(manifest, prod, REPO))
    assert denied.returncode != 0 and "dev_flag_denied" in denied.stdout + denied.stderr
    allowed = _play(tmp_path, _preflight_tasks(), _vars(manifest, dev, REPO))
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr


@pytestmark_ansible
def test_a_v1_manifest_reads_the_same_in_the_effective_fact(tmp_path):
    """Regression: for dronefleet (v1) the effective manifest holds every value the roles read before."""
    env = tmp_path / "cluster.env"
    env.write_text("PLATFORM_DOMAIN=platform.example.test\n")
    manifest = REPO / "infra" / "projects" / "dronefleet" / "consumer-manifest.yml"
    proc = _play(tmp_path, _preflight_tasks(), _vars(manifest, env, REPO))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    line = next(l for l in proc.stdout.splitlines() if "EFFECTIVE=" in l)
    effective = json.loads(line.split("EFFECTIVE=", 1)[1].strip().rstrip('"').replace('\\"', '"'))
    raw = yaml.safe_load(manifest.read_text(encoding="utf-8"))

    def contained(a, b, path=""):
        if isinstance(a, dict):
            for k, v in a.items():
                assert k in b, f"{path}/{k} lost"
                contained(v, b[k], f"{path}/{k}")
        elif isinstance(a, list):
            assert len(a) == len(b)
            for i, (x, y) in enumerate(zip(a, b)):
                contained(x, y, f"{path}/{i}")
        else:
            assert a == b, f"{path}: {a!r} != {b!r}"

    contained(raw, effective)
    assert effective["schema_version"] == 1


@pytestmark_ansible
def test_the_real_deploy_tasks_read_the_effective_manifest(tmp_path):
    """hello_workload_deploy derives the route from the effective manifest, so a default host (the slug) works."""
    tasks = _tasks(HELLO)
    start = next(i for i, t in enumerate(tasks) if t.get("name", "").startswith("Hello-workload | Stat the project's consumer manifest"))
    end = next(i for i, t in enumerate(tasks) if t.get("name", "").startswith("Hello-workload | Load the effective consumer manifest"))
    selected = tasks[start : end + 1] + [{"ansible.builtin.debug": {"msg": "HOST={{ hello_workload_manifest.expose.host }} PORT={{ hello_workload_manifest.expose.port }}"}}]
    (tmp_path / "ansible" / "playbooks").mkdir(parents=True)
    (tmp_path / "scripts").symlink_to(REPO / "scripts")  # playbook_dir | dirname | dirname must reach scripts/
    (tmp_path / "infra").symlink_to(REPO / "infra")      # the policy file and the default projects directory
    env = tmp_path / "cluster.env"
    env.write_text("PLATFORM_DOMAIN=platform.example.test\n")
    manifest = tmp_path / "m.yml"
    manifest.write_text("schema_version: 2\nslug: example-shop\nsecrets: {}\nworkload: {enabled: true}\nexpose: {enabled: true}\n")
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": selected}]
    playbook = tmp_path / "ansible" / "playbooks" / "play.yml"
    playbook.write_text(yaml.safe_dump(play), encoding="utf-8")
    proc = subprocess.run(
        [str(ANSIBLE), "-i", "localhost,", str(playbook), "-e",
         json.dumps({"hello_workload_manifest_path": str(manifest), "hello_workload_cluster_env_path": str(env),
                     "hello_workload_python": str(PYTHON)})],
        capture_output=True, text=True, cwd=tmp_path, check=False,
        env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "HOST=example-shop PORT=8080" in proc.stdout  # the omitted host defaults to the slug, the port to 8080


# --- S6: the dependency closure in preflight (AP-DEP-02, 04, 05, 07; AP-DEG-01, 02) ----------------------------

CLOSURE_FIRST = "Preflight | Stat the platform root CA"
CLOSURE_LAST = "Preflight | Halt fail-closed on a missing or unreachable platform service"
INVENTORY = {
    "SVC-07": "svc-07-secrets-manager",
    "SVC-09": "svc-09-reverse-proxy",
    "SVC-06": "svc-06-identity-provider",
    "SVC-03": "svc-03-object-storage",
}
OK_OPENBAO = {"rc": 0, "stdout": '{"sealed": false}'}
OK_ZITADEL = {"status": 200}
SKIPPED = {"skipped": True}


def _closure_tasks() -> list[dict]:
    tasks = _tasks(PREFLIGHT)
    first = next(i for i, t in enumerate(tasks) if t.get("name", "").startswith(CLOSURE_FIRST))
    last = next(i for i, t in enumerate(tasks) if t.get("name", "").startswith(CLOSURE_LAST))
    return tasks[first : last + 1]


def _repo(tmp_path: Path, installed: tuple[str, ...]) -> Path:
    root = tmp_path / "repo"
    (root / "ansible" / "inventory").mkdir(parents=True)
    (root / "scripts").symlink_to(REPO / "scripts")
    for node in installed:
        (root / "ansible" / "inventory" / f"{INVENTORY[node]}.generated.yml").write_text("all: {}\n")
        (root / "ansible" / "inventory" / f"{INVENTORY[node]}.installed.json").write_text("{}\n")
    return root


def _closure(tmp_path, manifest: dict, *, installed, openbao=OK_OPENBAO, zitadel=SKIPPED, environment="dev", addr="10.0.20.10"):
    root = _repo(tmp_path, installed)
    extra = {
        "consumer_venv_python": str(PYTHON), "consumer_closure_helper": "scripts/installer/consumer_closure.py",
        "consumer_repo_root": str(root), "consumer_root_ca_file": ".pki/platform-root-ca.pem",
        "consumer_manifest": manifest, "consumer_manifest_result": {"environment": environment},
        "cluster_env_file": "cluster.dev.env", "openbao_addr": addr,
        "consumer_openbao_probe": openbao, "consumer_zitadel_probe": zitadel,
    }
    return _play(tmp_path, _closure_tasks(), extra)


STORAGE = {"schema_version": 2, "slug": "a", "object_storage": {"buckets": ["d"]}}
SSO = {"schema_version": 2, "slug": "a", "sso": {"app_registrations": [{"name": "w", "app_type": "api"}]}}
ALL_BUT_SSO = ("SVC-07", "SVC-09", "SVC-03")


@pytestmark_ansible
def test_closure_passes_when_every_service_is_installed_and_answers(tmp_path):
    proc = _closure(tmp_path, STORAGE, installed=ALL_BUT_SSO)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytestmark_ansible
def test_a_missing_service_names_the_install_command(tmp_path):  # AT-DEG04, AT-D05
    proc = _closure(tmp_path, STORAGE, installed=("SVC-07", "SVC-09"))
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert "missing_platform_service" in out and "svc-03-bootstrap.yml" in out
    assert "-e cluster_env_file=cluster.dev.env" in out  # the real path, not the placeholder
    assert "Nothing was provisioned" in out


@ansible_bin.needs_ansible
def test_every_missing_service_is_reported_in_install_order(tmp_path):  # AT-D02
    proc = _closure(tmp_path, STORAGE, installed=(), openbao=SKIPPED)
    out = (proc.stdout + proc.stderr).replace("\\n", "\n")
    positions = [out.find(f"{name}-bootstrap.yml") for name in ("platform-bootstrap", "svc-07", "svc-09", "svc-03")]
    assert all(p >= 0 for p in positions[1:]), out
    assert positions[1:] == sorted(positions[1:])  # SVC-07, then SVC-09, then SVC-03


@pytestmark_ansible
def test_an_installed_service_that_does_not_answer_is_unreachable(tmp_path):  # AT-DEG01
    sealed = {"rc": 2, "stdout": '{"sealed": true}'}
    proc = _closure(tmp_path, STORAGE, installed=ALL_BUT_SSO, openbao=sealed)
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0 and "platform_service_unreachable" in out and "missing_platform_service" not in out


@pytestmark_ansible
def test_zitadel_missing_and_zitadel_silent_are_different_failures(tmp_path):  # AT-DEG02
    missing = _closure(tmp_path / "a", SSO, installed=("SVC-07",), zitadel={"status": -1})
    assert "missing_platform_service" in missing.stdout + missing.stderr
    silent = _closure(tmp_path / "b", SSO, installed=("SVC-07", "SVC-06"), zitadel={"status": 503})
    assert "platform_service_unreachable" in silent.stdout + silent.stderr and "missing_platform_service" not in silent.stdout
    ok = _closure(tmp_path / "c", SSO, installed=("SVC-07", "SVC-06"), zitadel=OK_ZITADEL)
    assert ok.returncode == 0, ok.stdout + ok.stderr


@pytestmark_ansible
def test_missing_wins_over_unreachable(tmp_path):
    sealed = {"rc": 2, "stdout": '{"sealed": true}'}
    proc = _closure(tmp_path, STORAGE, installed=("SVC-07", "SVC-09"), openbao=sealed)
    out = proc.stdout + proc.stderr
    assert "missing_platform_service" in out and "svc-03-bootstrap.yml" in out


@pytestmark_ansible
def test_an_unwired_openbao_is_not_required(tmp_path):  # E20: openbao_addr set
    manifest = {"schema_version": 2, "slug": "a", "database": {}}
    wired = _closure(tmp_path / "a", manifest, installed=(), openbao=SKIPPED, addr="10.0.20.10")
    assert wired.returncode != 0 and "svc-07-bootstrap.yml" in wired.stdout + wired.stderr
    unwired = _closure(tmp_path / "b", manifest, installed=(), openbao=SKIPPED, addr="")
    assert unwired.returncode == 0, unwired.stdout + unwired.stderr


@pytestmark_ansible
def test_a_manifest_with_no_dependency_needs_nothing(tmp_path):
    proc = _closure(tmp_path, {"schema_version": 2, "slug": "a"}, installed=(), openbao=SKIPPED)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_probes_are_read_only_and_the_existing_checks_remain():  # AT-D07, AT-DEG07
    tasks = _tasks(PREFLIGHT)
    names = [t.get("name", "") for t in tasks]
    for needed in ("Preflight | Probe OpenBao (bounded, read-only bao status) — when needed + wired",
                   "Preflight | Probe ZITADEL (bounded, read-only health GET) — when sso declared",
                   "Preflight | Halt fail-closed if OpenBao is sealed/unreachable (Req 9.2)",
                   "Preflight | Halt fail-closed if ZITADEL is unreachable (Req 9.3)"):
        assert needed in names
    for probe in ("Probe OpenBao", "Probe ZITADEL"):
        task = next(t for t in tasks if t.get("name", "").startswith(f"Preflight | {probe}"))
        assert task["failed_when"] is False and task["changed_when"] is False  # a probe never mutates and never aborts
    # The closure runs after the registry and ledger checks and before the original halts (AP order).
    def at(prefix: str) -> int:
        return next(i for i, n in enumerate(names) if n.startswith(prefix))

    assert at("Preflight | Halt fail-closed on any Registry no-resolution") < at(CLOSURE_LAST)
    assert at(CLOSURE_LAST) < at("Preflight | Halt fail-closed if OpenBao is sealed/unreachable")
    # No install command is written in the role: it comes from the graph (AP-DEP-05, HO-ERR-02).
    assert "svc-03-bootstrap.yml" not in PREFLIGHT.read_text(encoding="utf-8").replace("The Phase", "")
    # Worst case of the probes: a bounded budget (AP-DEG-01).
    defaults = yaml.safe_load((PREFLIGHT.parent.parent / "defaults" / "main.yml").read_text(encoding="utf-8"))
    play = yaml.safe_load((REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml").read_text(encoding="utf-8"))
    timeout = next(p["vars"]["dependency_probe_timeout"] for p in play if "dependency_probe_timeout" in p.get("vars", {}))
    budget = defaults["consumer_probe_retries"] * (timeout + defaults["consumer_probe_retry_delay"])
    assert budget + timeout < 300  # worst case of the retried probe plus one single probe: under five minutes


@pytestmark_ansible
def test_slug_mismatch_and_mariadb_are_refused(tmp_path):
    tasks = [t for t in _tasks(PREFLIGHT) if t.get("name", "").startswith(("Preflight | Assert the manifest slug", "Preflight | Reject database.engine mariadb"))]
    assert len(tasks) == 2
    ok = _play(tmp_path / "a", tasks, {"consumer_manifest": {"slug": "p"}, "project_slug": "p", "consumer_manifest_path": "m"})
    assert ok.returncode == 0, ok.stdout + ok.stderr
    other = _play(tmp_path / "b", tasks, {"consumer_manifest": {"slug": "q"}, "project_slug": "p", "consumer_manifest_path": "m"})
    assert other.returncode != 0 and "slug_path_mismatch" in other.stdout + other.stderr
    maria = _play(tmp_path / "c", tasks, {"consumer_manifest": {"slug": "p", "database": {"engine": "mariadb"}},
                                          "project_slug": "p", "consumer_manifest_path": "m"})
    assert maria.returncode != 0 and "provision_failed" in maria.stdout + maria.stderr
