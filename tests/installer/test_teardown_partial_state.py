"""A teardown cleans up whatever an apply left, not only a complete install (AC-12 run 1, 2026-12-15).
The project clean-slate of run 1 stopped at "Delete the Workload_AppRole" with exit 2: the apply had stopped before STEP 3, so the
``approle/`` auth method was never enabled on that platform, and OpenBao answers a delete below an unmounted auth method with
``Code: 404 ... no handler for route`` (measured live; deleting an absent role on a mounted path succeeds). The teardown counted that as a failure,
although the gate after it treats an absent role as the goal, and in strict mode it tore nothing else down.
The rule (owner decision 2026-12-15): "not there" (404, ``no handler for route``, ``does not exist``, ``No value found at``) is already
removed; every other error (403, a connection or container error) stays a failure in strict mode.
These tests run the real ``project-consumer-bootstrap.yml`` clean-slate branch (strict, no override of the strictness) with ansible-core,
a fake ``docker ... bao`` that models what each consumer STEP leaves in OpenBao (and that the ``approle/`` mount appears only in STEP 3),
and stubs for the child playbooks and the Proxmox commands. The repository root is a scratch copy: nothing of the real tree is touched.
"""
from __future__ import annotations
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
import pytest
import yaml
from fake_bao import TOKEN, make_fake_docker
REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
PLAYBOOK = REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml"
# Skipped without ansible-playbook on a developer machine. The CI jobs that run the release gate set THEPUDDING_REQUIRE_ANSIBLE=1: there a
# missing ansible-playbook is a failure, never a silent skip (the gate must run the consumer path for real; test_release_export.py checks it).
needs_ansible = pytest.mark.skipif(
    os.environ.get("THEPUDDING_REQUIRE_ANSIBLE") != "1"
    and shutil.which("ansible-playbook") is None and not (Path(sys.executable).parent / "ansible-playbook").is_file(),
    reason="requires ansible-playbook")
def _ansible_playbook() -> str:
    local = Path(sys.executable).parent / "ansible-playbook"
    return str(local) if local.is_file() else shutil.which("ansible-playbook")
SLUG = "notes"
STUB_LOG_SCRIPT = "#!/bin/bash\necho \"$(basename \"$0\") $*\" >> \"$CHILD_CALLS_LOG\"\n"
def _script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
# What each consumer step leaves behind, cumulatively (apply order, project-consumer-bootstrap.yml and consumer_bootstrap).
#   Phase 2  guests, generated inventories, the DB credential record (written by the DB bootstrap)
#   STEP 1   a read only
#   STEP 2   policy-<slug>, auth/jwt/role/<slug>-ci, the KV root secret/<slug>   (openbao_project_onboard)
#   STEP 2a  the bridged DB credential secret/<slug>/db
#   STEP 3   the approle/ auth method, <slug>-workload, the refresh policy, token role and the files of the credential
#   STEP 4   the OIDC record of the org, its bridge copy, the user-manager secret (ZITADEL itself is a child run, stubbed)
#   STEP 5   the S3 key record and its bridge copy
STEPS = ["phase2", "step1", "step2", "step2a", "step3", "step4", "step5"]
def _seed(fake, upto: str, home: Path, repo: Path) -> None:
    reached = STEPS.index(upto)
    store: dict = {"secret/proj-notes/postgres": {"app_password": "x"}}  # written in Phase 2
    policies, roles = {}, {}
    if reached >= STEPS.index("step2"):
        policies["policy-notes"] = "path"
        roles["auth/jwt/role/notes-ci"] = {}
        store["secret/notes"] = {}
    if reached >= STEPS.index("step2a"):
        store["secret/notes/db"] = {"database_url": "x"}
    if reached >= STEPS.index("step3"):
        roles["auth/approle/role/notes-workload"] = {}
        policies["refresh-notes"] = "path"
        roles["auth/token/roles/refresh-notes"] = {}
        creds = home / ".openbao-workload" / SLUG
        creds.mkdir(parents=True)
        for name in ("notes-workload-role-id", "notes-workload-secret-id"):
            (creds / name).write_text("not-a-secret\n")
    if reached >= STEPS.index("step4"):
        store["secret/proj-notes/zitadel/oidc/notes-web"] = {"client_id": "x"}
        store["secret/notes/oidc/notes-web"] = {"client_secret": "x"}
        store["secret/proj-notes/zitadel/usermgr"] = {"token": "x"}
    if reached >= STEPS.index("step5"):
        store["secret/proj-notes/garage"] = {"access_key_id": "x"}
        store["secret/notes/s3"] = {"access_key_id": "x"}
        (repo / "infra/projects/notes/consumer-handoff.yml").write_text("schema_version: 1\n")
    if reached < STEPS.index("step3"):
        fake.unmount("approle")  # no project got as far as the workload AppRole: the auth method was never enabled
    store["_policies"], store["_roles"] = policies, roles
    fake.seed(store)
SERVICES = {"SVC-07": "svc-07-secrets-manager", "SVC-06": "svc-06-identity-provider", "SVC-03": "svc-03-object-storage",
            "SVC-09": "svc-09-reverse-proxy"}
ALL_INSTALLED = {node: "installed" for node in SERVICES}
def _repo(tmp: Path, services: dict | None = None, registered: bool = True, project_guests: bool = True) -> Path:
    repo = tmp / "repo"
    (repo / "infra/projects/notes").mkdir(parents=True)
    shutil.copy(REPO / "examples/notes-app/consumer-manifest.yml", repo / "infra/projects/notes/consumer-manifest.yml")
    (repo / "infra/platform-foundation").mkdir(parents=True)
    (repo / "infra/platform-foundation/projects.yaml").write_text(
        "projects:\n  - {slug: notes, vlan_id: 100, status: active}\n" if registered else "projects: []\n")
    inv = repo / "ansible/inventory"
    inv.mkdir(parents=True)
    for node, state in (ALL_INSTALLED if services is None else services).items():  # the !264 markers of the platform's services
        name = SERVICES[node]
        if state in ("installed", "partial-inventory"):
            (inv / f"{name}.generated.yml").write_text(yaml.safe_dump({"all": {"hosts": {f"{name}-guest": {"ansible_host": "127.0.0.1"}}}}))
        if state in ("installed", "partial", "partial-inventory"):
            (inv / f"{name}.install-started.json").write_text("{}\n")
        if state == "installed":
            (inv / f"{name}.installed.json").write_text("{}\n")
    if project_guests:
        (inv / "notes-consumer.generated.yml").write_text(yaml.safe_dump(
            {"all": {"children": {"postgres": {"hosts": {"svc01-100-01": {"ansible_host": "10.1.100.10", "vmid": 100000}}}}}}))
        (inv / "notes-workload.generated.yml").write_text("all: {}\n")
    _script(repo / "scripts/installer/cluster_env.py", "import json\nprint(json.dumps({'TF_VAR_proxmox_node_name': 'pve-test'}))\n")
    _script(repo / "scripts/installer/consumer_registry.py", "print('notes: VLAN 100 (active)')\n")
    for real in ("teardown_scope.py", "child_failure.py", "consumer-dependency-graph.yaml"):  # the real helpers, not stubs
        shutil.copy(REPO / "scripts/installer" / real, repo / "scripts/installer" / real)
    return repo
CHILD_STUB = f"""#!{sys.executable}
import json, os, sys
# A child playbook of the clean-slate (ZITADEL user and org, Garage, SVC-01, terraform_clean_slate) owns its own absence handling and is
# tested with its own role. Here it only does to OpenBao what its teardown does, so the residue gate of the clean-slate sees it.
with open(os.environ["CHILD_CALLS_LOG"], "a") as log:
    log.write("ansible-playbook " + " ".join(sys.argv[1:]) + "\\n")
if os.environ.get("CHILD_FAIL") and os.environ["CHILD_FAIL"] in " ".join(sys.argv[1:]):
    token = os.environ.get("OPENBAO_ADMIN_TOKEN", "")
    print("TASK [ZITADEL-user | Read provision_token from OpenBao when the env override is empty (no_log)] ***")
    print('fatal: [localhost -> 10.1.20.10]: UNREACHABLE! => {{"changed": false, "msg": "Failed to connect to the host via ssh: '
          'ssh: connect to host 10.1.20.10 port 22: No route to host BAO_TOKEN=' + token + '", "unreachable": true}}')
    print("PLAY RECAP ****")
    sys.exit(4)
state = os.environ["FAKE_BAO_STATE"]
store = json.load(open(state))
args = " ".join(sys.argv[1:])
drop = []
if "zitadel-user-provision.yml" in args:
    drop = ["secret/proj-notes/zitadel/usermgr"]
elif "zitadel-org-provision.yml" in args:
    drop = [k for k in store if k.startswith("secret/proj-notes/zitadel/oidc/")]
elif "garage-bucket-provision.yml" in args:
    drop = ["secret/proj-notes/garage"]
for key in drop:
    store.pop(key, None)
json.dump(store, open(state, "w"))
"""
def _home(tmp: Path) -> Path:
    home = tmp / "home"
    bin_ = home / "venv/devinfra/bin"
    _script(bin_ / "ansible-playbook", CHILD_STUB)
    _script(bin_ / "ansible", STUB_LOG_SCRIPT + "echo 'proxmox | CHANGED | rc=0 >>'; echo 'VMID       Status     Lock         Name'\n")
    return home
def _run(tmp: Path, upto: str, extra: tuple[str, ...] = (), prepare=None, services: dict | None = None, registered: bool = True,
         project_guests: bool = True, seed: bool = True, child_env: dict | None = None):
    tmp.mkdir(parents=True, exist_ok=True)
    fake = make_fake_docker(tmp)
    repo, home = _repo(tmp, services, registered, project_guests), _home(tmp)
    if seed:
        _seed(fake, upto, home, repo)
    if prepare:
        prepare(fake)
    (tmp / "bin").mkdir(exist_ok=True)
    _script(tmp / "bin/terraform", "#!/bin/bash\nexit 0\n")  # `terraform state list` of the workload root: empty
    env_file = tmp / "cluster.env"
    env_file.write_text(f'PLATFORM_INDEX="1"\nPLATFORM_DOMAIN="throwaway.meridian.test"\nOPENBAO_ADMIN_TOKEN="{TOKEN}"\n', encoding="utf-8")
    (tmp / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    env = {**fake.env, "HOME": str(home), "PATH": f"{tmp / 'bin'}:{fake.env['PATH']}", "ANSIBLE_ROLES_PATH": str(ROLES), "ANSIBLE_NOCOLOR": "1",
           "ANSIBLE_CONFIG": str(tmp / "ansible.cfg"), "ANSIBLE_LOCAL_TEMP": str(tmp / "ltmp"), "ANSIBLE_REMOTE_TEMP": str(tmp / "rtmp"),
           "ANSIBLE_HOST_KEY_CHECKING": "False", "CHILD_CALLS_LOG": str(tmp / "child-calls.log"), "OPENBAO_ADMIN_TOKEN": TOKEN,
           **(child_env or {})}
    env.pop("AGENT_LIVE_AUTHORIZED", None)
    argv = [_ansible_playbook(), "-i", "localhost,", str(PLAYBOOK),
            "-e", "clean_slate=true", "-e", "clean_slate_confirm=force", "-e", f"project_slug={SLUG}", "-e", f"cluster_env_file={env_file}",
            "-e", f"consumer_repo_root={repo}", "-e", f"consumer_venv_python={sys.executable}", "-e", f"ansible_python_interpreter={sys.executable}",
            "-e", "ansible_connection=local",  # the delegated docker calls run on this machine, against the fake
            "-e", f"traefik_dynamic_config_dir={tmp / 'traefik-dynamic'}",
            "-e", "consumer_proxmox_host=192.0.2.1", "-e", "consumer_workload_vmid=100001",
            "-e", f"consumer_cs_scope_ssh_port={SCOPE_PORT[0]}", *extra]
    proc = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=tmp, timeout=600)
    return proc, fake, repo, home
SCOPE_PORT = [1]  # the TCP port teardown_scope probes for a partially installed service's guest; set per test (a listener or a closed port)
def _calls(fake, *words):
    return [c for c in fake.calls if all(w in c["argv"] for w in words)]
@needs_ansible
@pytest.mark.parametrize("upto", STEPS, ids=STEPS)
def test_the_project_clean_slate_finishes_in_strict_mode_after_a_run_that_stopped_at_any_step(tmp_path, upto):
    proc, fake, repo, home = _run(tmp_path, upto)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-4000:]
    assert "Consumer clean-slate complete for project 'notes'" in out
    store = fake.store
    left = sorted(k for k in store if not k.startswith("_") and (k.startswith("secret/notes") or k.startswith("secret/proj-notes")))
    assert left == [], left
    assert not any("notes" in n for n in store.get("_policies", {})), store.get("_policies")
    assert not any("notes" in n for n in store.get("_roles", {})), store.get("_roles")
    assert not (home / ".openbao-workload" / SLUG).exists() and not (repo / "infra/projects/notes/consumer-handoff.yml").exists()
    assert not (repo / "ansible/inventory/notes-consumer.generated.yml").exists(), "the generated inventory of the torn-down guests goes last"
    assert _calls(fake, "delete", "auth/approle/role/notes-workload"), "the AppRole teardown ran, mounted or not"
@needs_ansible
def test_a_teardown_of_a_platform_without_the_approle_mount_treats_the_404_as_removed(tmp_path):
    """The exact case of AC-12 run 1: the strict teardown met the 404 of the unmounted approle/ and stopped."""
    proc, fake, _repo_root, _home_dir = _run(tmp_path, "step2")
    assert "approle" in json.dumps(fake.store.get("_unmounted"))
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-4000:]
@needs_ansible
def test_any_other_error_of_the_approle_teardown_stays_a_failure_in_strict_mode(tmp_path):
    """A 403 is not 'not there': a platform-admin token without the grant must not look like a clean teardown."""
    proc, _fake, _repo_root, _home_dir = _run(tmp_path, "step3", prepare=lambda fake: fake.deny("auth/approle/"))
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0 and "Workload_AppRole" in out, out[-3000:]
@needs_ansible
def test_any_other_error_of_the_project_onboarding_teardown_stays_a_failure_in_strict_mode(tmp_path):
    proc, _fake, _repo_root, _home_dir = _run(tmp_path, "step3", prepare=lambda fake: fake.deny("auth/jwt/"))
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0 and "onboarding teardown" in out, out[-3000:]
@needs_ansible
def test_a_container_error_is_not_a_missing_object(tmp_path):
    """`No such container` (the primary's container is gone or misnamed) is an infrastructure error, not an absent AppRole."""
    os.environ["FAKE_BAO_ONLY_CONTAINER"] = "openbao-openbao-1"
    try:
        proc, _fake, _repo_root, _home_dir = _run(tmp_path, "step2", extra=("-e", "openbao_primary_container_name=no-such-container-xyz",
                                                                           "-e", "consumer_cs_bridge_container=no-such-container-xyz"))
    finally:
        del os.environ["FAKE_BAO_ONLY_CONTAINER"]
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0 and "FAILED during the Clean-Slate reset" in out, out[-2500:]
# --- the "not there" patterns --------------------------------------------------------------------------------------------------------------------
ABSENT_ROLES = ("openbao_workload_approle", "openbao_project_onboard", "consumer_clean_slate", "svc06_clean_slate")
def _pattern(role: str) -> str:
    defaults = yaml.safe_load((ROLES / role / "defaults/main.yml").read_text(encoding="utf-8"))
    names = [k for k in defaults if k.endswith("teardown_absent_pattern")]
    assert len(names) == 1, (role, names)
    return defaults[names[0]]
REAL_ABSENT = [  # measured on OpenBao 2.4.4 at 192.168.0.69, 2026-12-15 (ac12-export/openbao-absent-semantics.txt)
    'Error deleting auth/approle/role/x: Error making API request.\n\nURL: DELETE https://127.0.0.1:8200/v1/auth/approle/role/x\n'
    'Code: 404. Errors:\n\n* no handler for route "auth/approle/role/x". route entry not found.',
    "No value found at secret/data/proj-shared-zitadel/zitadel",
    "No value found at auth/approle/role/x",
    "Device \"p20\" does not exist.",
]
REAL_OTHER = [
    "Error making API request.\n\nURL: DELETE https://127.0.0.1:8200/v1/auth/approle/role/x\nCode: 403. Errors:\n\n* permission denied",
    "Error response from daemon: No such container: openbao-openbao-1",
    "ssh: connect to host 10.1.20.10 port 22: Connection refused",
    "Error making API request.\n\nCode: 500. Errors:\n\n* internal error",
    "Error making API request.\n\nCode: 503. Errors:\n\n* Vault is sealed",
    "bash: docker: command not found",
    "Error: Get \"https://127.0.0.1:8200/v1/sys/health\": dial tcp 127.0.0.1:8200: connect: connection refused",
]
@pytest.mark.parametrize("role", ABSENT_ROLES)
def test_every_role_that_tears_down_defines_the_same_absent_pattern(role):
    assert _pattern(role) == _pattern(ABSENT_ROLES[0])
@pytest.mark.parametrize("role", ABSENT_ROLES)
def test_the_pattern_matches_what_openbao_says_about_an_absent_object_and_nothing_else(role):
    rx = re.compile(_pattern(role))
    for text in REAL_ABSENT:
        assert rx.search(text), text
    for text in REAL_OTHER:
        assert not rx.search(text), text
# --- svc06_clean_slate: the provision_token field of a service that never stored one --------------------------------------------------------------
SVC06_TASK = "Clean-Slate | Clear the stale ZITADEL provision_token field in OpenBao (field-scoped, no_log)"
def _svc06_run(tmp: Path, docker_body: str):
    tmp.mkdir(parents=True, exist_ok=True)
    tasks = yaml.safe_load((ROLES / "svc06_clean_slate/tasks/main.yml").read_text(encoding="utf-8"))
    task = next(t for t in tasks if isinstance(t, dict) and t.get("name") == SVC06_TASK)
    defaults = yaml.safe_load((ROLES / "svc06_clean_slate/defaults/main.yml").read_text(encoding="utf-8"))
    _script(tmp / "bin/docker", docker_body)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "vars": {**defaults, "svc06_openbao_reachable": True, "svc06_openbao_cli_host": "localhost", "platform_net_prefix": "10.1"},
             "tasks": [task]}]
    (tmp / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False), encoding="utf-8")
    env = {"PATH": f"{tmp / 'bin'}:/usr/bin:/bin", "HOME": str(tmp), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCAL_TEMP": str(tmp / "ltmp"),
           "OPENBAO_ADMIN_TOKEN": "SENTINEL-not-a-real-token", "ANSIBLE_ROLES_PATH": str(ROLES)}
    return subprocess.run([_ansible_playbook(), "-i", "localhost,", str(tmp / "play.yml"), "-e", "ansible_connection=local",
                           "-e", f"ansible_python_interpreter={sys.executable}"], capture_output=True, text=True, env=env, cwd=tmp, timeout=300)
@needs_ansible
def test_svc06_clean_slate_treats_a_provision_token_that_was_never_stored_as_cleared(tmp_path):
    proc = _svc06_run(tmp_path, '#!/bin/bash\ncat >/dev/null\necho "No value found at secret/data/proj-shared-zitadel/zitadel" >&2\nexit 2\n')
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-3000:]
@needs_ansible
def test_svc06_clean_slate_still_fails_on_any_other_error_of_a_reachable_openbao(tmp_path):
    proc = _svc06_run(tmp_path, '#!/bin/bash\ncat >/dev/null\necho "Code: 403. Errors: * permission denied" >&2\nexit 2\n')
    assert proc.returncode != 0
@needs_ansible
def test_a_platform_whose_jwt_auth_method_was_never_enabled_is_torn_down_too(tmp_path):
    """SVC-07 enables `jwt/` itself; if its install stopped before that, `delete auth/jwt/role/<slug>-ci` is a 404 as well."""
    proc, fake, _repo_root, _home_dir = _run(tmp_path, "phase2", prepare=lambda fake: fake.unmount("jwt"))
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-3000:]
    assert "jwt" in fake.store["_unmounted"] and _calls(fake, "delete", "auth/jwt/role/notes-ci")

# --- uninstalled and partly installed platform services (AC-12 run 3, 2026-12-16) -------------------------------------------------------
import socket as _socket
def _child_calls(tmp_path):
    log = tmp_path / "child-calls.log"
    return log.read_text().splitlines() if log.exists() else []
def _closed_port():
    sock = _socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    return port
@pytest.fixture
def listening_port():
    sock = _socket.socket(); sock.bind(("127.0.0.1", 0)); sock.listen(8)
    yield sock.getsockname()[1]
    sock.close()
@needs_ansible
def test_a_teardown_after_a_run_that_stopped_right_after_platform_foundation_finishes_in_strict_mode(tmp_path):
    """Run 2 of AC-12: only platform-foundation was installed; the slug was not registered yet; the manifest declares every block."""
    SCOPE_PORT[0] = _closed_port()
    proc, fake, repo, home = _run(tmp_path, "phase2", services={}, registered=False, project_guests=False, seed=False)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-4000:]
    assert "Consumer clean-slate complete for project 'notes'" in out
    assert fake.calls == [], "no OpenBao call: OpenBao was never installed"
    assert _child_calls(tmp_path) == [], "no child teardown: none of its services was installed"
    assert "is not in the registry" in out
@needs_ansible
def test_a_service_that_was_never_installed_is_skipped_with_info(tmp_path):
    SCOPE_PORT[0] = _closed_port()
    proc, fake, repo, home = _run(tmp_path, "step3", services={"SVC-07": "installed", "SVC-09": "installed"})
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-4000:]
    assert "SVC-06 was never installed on this platform" in out and "SVC-03 was never installed on this platform" in out
    assert not any("zitadel-" in c or "garage-bucket" in c for c in _child_calls(tmp_path))
    assert _calls(fake, "delete", "auth/approle/role/notes-workload"), "what OpenBao holds is still torn down"
@needs_ansible
def test_a_partially_installed_service_whose_guest_does_not_answer_is_skipped(tmp_path):
    SCOPE_PORT[0] = _closed_port()
    services = {**ALL_INSTALLED, "SVC-06": "partial-inventory"}
    proc, fake, repo, home = _run(tmp_path, "step3", services=services)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-4000:]
    assert "SVC-06 is partially installed and its guest does not answer" in out
    assert not any("zitadel-" in c for c in _child_calls(tmp_path))
@needs_ansible
def test_a_partially_installed_service_whose_guest_answers_is_torn_down(tmp_path, listening_port):
    SCOPE_PORT[0] = listening_port
    services = {**ALL_INSTALLED, "SVC-06": "partial-inventory"}
    proc, fake, repo, home = _run(tmp_path, "step4", services=services)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-4000:]
    calls = _child_calls(tmp_path)
    assert any("zitadel-user-provision.yml" in c for c in calls) and any("zitadel-org-provision.yml" in c for c in calls)
@needs_ansible
def test_an_installed_service_that_fails_its_teardown_stops_strict_with_a_redacted_cause(tmp_path):
    """Installed but unreachable is a failure in strict mode, and the hidden child output is summarised: task, status, host, rc, cause;
    never the token."""
    SCOPE_PORT[0] = _closed_port()
    proc, fake, repo, home = _run(tmp_path, "step4", child_env={"CHILD_FAIL": "zitadel-user-provision.yml"})
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, out[-3000:]
    assert "user-manager identity teardown" in out and "ZITADEL-user | Read provision_token from OpenBao" in out, out[-3000:]
    assert "UNREACHABLE" in out and "10.1.20.10" in out and "No route to host" in out and "exit 4" in out
    assert TOKEN not in out, "the token never reaches the log"
