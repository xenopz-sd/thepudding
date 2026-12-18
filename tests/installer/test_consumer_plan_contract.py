"""Plan and status (manifest-apply-entrypoint S14): AT-RD01 to RD04, AT-I03, AT-P05, AT-P06 (plan part), MT-84 to MT-88, HT-102.

The pure comparison (`consumer_plan.compute`, `observe`) is tested directly; the launcher actions `plan` and `status` run with a fake
playbook runner that writes the observed document the real readers would write; the role `consumer_status` is checked to be read-only.
Offline: no Ansible run, no cluster.
"""
from __future__ import annotations
import hashlib
import io
import json
import os
import shutil
import time
from pathlib import Path
import pytest
import yaml
import consumer_apply as ca
import consumer_apply_lock as lock
import consumer_handoff as ch
import consumer_manifest as cm
import consumer_plan as cp
import secret_stdin  # noqa: E402  token-not-on-argv: the secret-on-stdin prefix
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
STATUS_TASKS = REPO / "ansible" / "roles" / "consumer_status" / "tasks" / "main.yml"
ENV_TEXT = ("PROXMOX_ENDPOINT=https://192.0.2.1:8006\nPROXMOX_API_TOKEN=SENTINEL-token-ABC123\nPROXMOX_NODE_NAME=node1\n"
            "PROXMOX_LXC_TEMPLATE=local:vztmpl/debian-12.tar.zst\nPLATFORM_DOMAIN=platform.example.test\nPLATFORM_ENVIRONMENT=dev\n"
            "REGISTRATION_MODE=gitlab\n")  # v0.19.0 behaviour; local mode: test_local_mode_plan.py


def effective(name: str) -> dict:
    result = cm.validate_text((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"), platform_domain="platform.example.test")
    assert result.valid
    return result.effective


ALL_PRESENT = {
    "vlan_id": 100,
    "database": {"guest": True, "bridge": True}, "secrets": {"policy": True, "approle": True},
    "sso": {"org": True, "oidc": {}}, "object_storage": {"s3_bridge": True, "buckets": {"artifacts": True}},
    "workload": {"guest": True}, "expose": {"route": True, "probe_status": 200},
}


# --- the pure comparison -------------------------------------------------------------------------------------------------------------


def test_nothing_present_plans_creates_only():  # MT-84
    plan = cp.compute(effective("full-acmefleet"), {}, "dronefleet")
    assert plan["applied"] is False
    actions = {c["action"] for c in plan["changes"]}
    assert actions <= {"create"} or all(b["state"] == "unknown" for b in plan["blocks"])
    for change in plan["changes"]:
        assert change["destructive"] is False


def test_everything_present_plans_only_none_and_converged():  # MT-85, AT-I03 (MC-LIFE-06)
    plan = cp.compute(effective("full-acmefleet"), ALL_PRESENT, "dronefleet")
    assert {c["action"] for c in plan["changes"]} == {"none"}
    assert {b["block"]: b["state"] for b in plan["blocks"]} == {
        "database": "converged", "sso": "converged", "secrets": "converged", "object_storage": "converged", "workload": "converged", "expose": "converged"}
    assert plan["orphaned"] == []


def test_an_unreadable_resource_is_unknown_and_never_guessed():  # AT-RD03, AP-IDEM-03
    observed = json.loads(json.dumps(ALL_PRESENT))
    observed["sso"]["org"] = None
    observed["object_storage"]["buckets"] = None
    plan = cp.compute(effective("full-acmefleet"), observed, "dronefleet")
    states = {b["block"]: b for b in plan["blocks"]}
    assert states["sso"]["state"] == "unknown" and "could not be read" in states["sso"]["detail"]
    assert states["object_storage"]["state"] == "unknown"
    assert not [c for c in plan["changes"] if c["resource"].startswith("organization") or c["resource"].startswith("bucket")]


def test_a_partly_present_block_is_drifted():  # MT-86
    observed = json.loads(json.dumps(ALL_PRESENT))
    observed["database"]["bridge"] = False
    plan = cp.compute(effective("full-acmefleet"), observed, "dronefleet")
    assert {b["block"]: b["state"] for b in plan["blocks"]}["database"] == "drifted"
    assert {"block": "database", "resource": "secret/data/dronefleet/db", "action": "create", "destructive": False, "path": "/database"} in plan["changes"]


def test_a_registered_route_whose_app_does_not_answer_is_pending():  # AT-P05 (status part)
    observed = json.loads(json.dumps(ALL_PRESENT))
    observed["expose"]["probe_status"] = 502
    states = {b["block"]: b["state"] for b in cp.compute(effective("full-acmefleet"), observed, "dronefleet", "status")["blocks"]}
    assert states["expose"] == "pending"


def test_disable_and_orphan():  # AT-P06 (plan part)
    eff = effective("workload-expose")
    eff["expose"]["enabled"] = False
    plan = cp.compute(eff, {"expose": {"route": True}}, "example-web")
    removal = [c for c in plan["changes"] if c["action"] == "reconcile-remove"]
    assert removal == [{"block": "expose", "resource": "route example-shop", "action": "reconcile-remove", "destructive": True, "path": "/expose/enabled"}]
    plan = cp.compute(effective("minimal"), {"expose": {"route": True}}, "example-minimal")
    assert plan["orphaned"] == [{"block": "expose", "resource": "route example-minimal"}] and plan["changes"] == []
    plan = cp.compute(eff, {"expose": {"route": False}}, "example-web")
    assert not [c for c in plan["changes"] if c["action"] == "reconcile-remove"], "removing a missing route is a no-op"


def test_records_of_a_block_no_longer_declared_are_orphaned_not_removed():  # MT-87 (MC-LIFE-01, MC-LIFE-02)
    plan = cp.compute(effective("minimal"), {"database": {"guest": True, "bridge": True}}, "example-minimal")
    assert plan["orphaned"] == [{"block": "database", "resource": "database resources of example-minimal"}]
    assert not [c for c in plan["changes"] if c["action"] == "reconcile-remove"]


@pytest.mark.parametrize("name", sorted(p.name[: -len(".yml")] for p in EXAMPLES.glob("*.yml") if not p.name.endswith((".handoff.yml", ".errors.yml", ".invalid.yml"))))
def test_every_example_plans_into_a_valid_result(name):  # MT-88
    eff = effective(name)
    computed = cp.compute(eff, ALL_PRESENT, eff["slug"])
    result = ca._plan_result("plan", eff["slug"], "dev", 0, None, computed, [], [])
    assert cp.validate_plan(result) == []


def test_observe_classifies_return_codes_and_not_found():  # AT-RD02
    raw = {"slug": "x", "vlan_id": 101, "inventories": {"consumer": True, "workload": False},
           "bao": [{"name": "db", "rc": 0, "not_found": False}, {"name": "s3", "rc": 2, "not_found": True},
                   {"name": "policy", "rc": 2, "not_found": False}, {"name": "oidc/web", "rc": 0, "not_found": False}],
           "route_known": False, "route_exists": False, "probe_status": None}
    obs = cp.observe(raw)
    assert obs["database"] == {"guest": True, "bridge": True}
    assert obs["object_storage"]["s3_bridge"] is False and obs["secrets"]["policy"] is None and obs["secrets"]["approle"] is None
    assert obs["sso"]["oidc"] == {"web": True} and obs["expose"]["route"] is None and obs["workload"]["guest"] is False


# --- the readers are read-only -------------------------------------------------------------------------------------------------------

WRITING_MODULES = ("ansible.builtin.template", "ansible.builtin.file", "ansible.builtin.lineinfile", "ansible.builtin.blockinfile",
                   "ansible.builtin.include_role", "ansible.builtin.import_role", "community.docker")


def test_the_readers_only_read():  # AT-RD01, MT-84
    tasks = yaml.safe_load(STATUS_TASKS.read_text(encoding="utf-8"))
    text = "\n".join(l for l in STATUS_TASKS.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
    for task in tasks:
        for module in WRITING_MODULES:
            assert module not in task, (task["name"], module)
        if "ansible.builtin.copy" in task:
            assert task["ansible.builtin.copy"]["dest"] == "{{ consumer_observed_out }}" and task["delegate_to"] == "localhost"
        if "ansible.builtin.command" in task:
            argv = json.dumps(task["ansible.builtin.command"]["argv"])
            for verb in ("'put'", "'write'", "'delete'", "'create'", "'patch'", "terraform", "'token'"):
                assert verb not in argv, (task["name"], verb)
        if "ansible.builtin.uri" in task:
            uri = task["ansible.builtin.uri"]
            # A search is a POST that only reads (ZITADEL v2); nothing else may use a method other than GET.
            assert uri["method"] == "GET" or (uri["method"] == "POST" and str(uri["url"]).endswith("/_search")), task["name"]
    for verb in ("kv put", "kv delete", "terraform init", "terraform plan", "secret-id", "token create"):
        assert verb not in text
    loops = [t for t in tasks if t.get("loop") and isinstance(t["loop"], list) and t["loop"] and isinstance(t["loop"][0], dict) and "argv" in t["loop"][0]]
    for task in loops:
        for item in task["loop"]:
            assert item["argv"][0] in ("kv", "policy", "read") and ("get" in item["argv"] or item["argv"][0] in ("policy", "read"))
            assert item["argv"][:2] != ["kv", "put"] and "write" not in item["argv"]


def test_the_readers_pass_the_token_by_name_only():  # AT-SEC03
    for task in yaml.safe_load(STATUS_TASKS.read_text(encoding="utf-8")):
        if "ansible.builtin.command" in task and "BAO_TOKEN" in json.dumps(task):
            # By name on the argv, the value on stdin, never in `environment:` (token-not-on-argv).
            assert task["no_log"] is True
            assert secret_stdin.stdin_value(task, "BAO_TOKEN").startswith("{{ consumer_openbao_admin_token")
            assert "environment" not in task
            assert "BAO_TOKEN=" not in json.dumps(task["ansible.builtin.command"]["argv"])


def test_the_playbook_runs_only_preflight_and_the_readers_for_plan_and_status():  # AT-RD04
    play = yaml.safe_load((REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml").read_text(encoding="utf-8"))[0]
    phases = {t["name"][:7]: t for t in play["tasks"] if str(t.get("name", "")).startswith("Phase ")}
    for key in ("Phase 2", "Phase 3", "Phase 4"):
        assert "consumer_action == 'apply'" in phases[key]["when"]
    readers = next(t for t in play["tasks"] if str(t.get("name", "")).startswith("Plan and status"))
    assert readers["ansible.builtin.include_role"]["name"] == "consumer_status"
    assert "consumer_action == 'apply'" not in json.dumps(phases["Phase 1"].get("when"))


# --- the launcher actions ------------------------------------------------------------------------------------------------------------


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "infra" / "platform-foundation").mkdir(parents=True)
    shutil.copy(REPO / "infra" / "platform-foundation" / "consumer-policy.yaml", root / "infra" / "platform-foundation" / "consumer-policy.yaml")
    (root / "cluster.dev.env").write_text(ENV_TEXT, encoding="utf-8")
    monkeypatch.chdir(root)
    return root


def put(root: Path, name: str) -> str:
    slug = yaml.safe_load((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"))["slug"]
    (root / "infra" / "projects" / slug).mkdir(parents=True, exist_ok=True)
    (root / "infra" / "projects" / slug / "consumer-manifest.yml").write_text((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"), encoding="utf-8")
    return f"infra/projects/{slug}/consumer-manifest.yml"


class Readers:
    def __init__(self, observed, rc=0, facts=None):
        self.observed, self.rc = observed, rc
        self.facts = facts or {"facts_version": 1, "slug": "x", "vlan_id": 108, "stopped_at": "none", "outcome_hint": "succeeded", "steps": [],
                               "sections": {}, "mutated": False, "preflight_errors": {}}
        self.argv = None

    def __call__(self, argv, env, pass_fds, cwd):
        self.argv, self.pass_fds = list(argv), list(pass_fds)
        values = dict(a.split("=", 1) for a in argv if "=" in a and not a.startswith("-"))
        Path(values["consumer_facts_out"]).write_text(json.dumps(self.facts), encoding="utf-8")
        if self.observed is not None:
            Path(values["consumer_observed_out"]).write_text(json.dumps(self.observed), encoding="utf-8")
        return self.rc


def read(repo, operation, manifest, readers, **kw):
    out = io.StringIO()
    code = ca.run_read(operation, manifest, "cluster.dev.env", "json", kw.pop("update_handoff", False), 2, out=out, runner=readers,
                       state_dir=repo / ".apply-state", repo_root=repo)
    doc = json.loads(out.getvalue())
    assert cp.validate_plan(doc) == [], cp.validate_plan(doc)
    return code, doc


def test_plan_runs_the_readers_and_returns_the_changes(repo):  # AT-RD01
    manifest = put(repo, "workload-expose")
    readers = Readers({"vlan_id": 108, "secrets": {"policy": True, "approle": False}, "sso": {"org": None, "oidc": {}}, "workload": {"guest": True},
                       "expose": {"route": True, "probe_status": 502}})
    code, doc = read(repo, "plan", manifest, readers)
    assert code == 0 and doc["applied"] is False and doc["operation"] == "plan"
    assert "consumer_action=plan" in readers.argv and readers.pass_fds == [], "plan never holds the lock"
    assert {"block": "secrets", "resource": "approle example-web-workload", "action": "create", "destructive": False, "path": "/secrets"} in doc["changes"]


def test_plan_writes_nothing_and_takes_no_lock(repo):  # HT-102, AT-RD01
    manifest = put(repo, "workload-expose")
    handoff = repo / "infra" / "projects" / "example-web" / "consumer-handoff.yml"
    handoff.write_text("schema_version: 1\n", encoding="utf-8")
    before = (handoff.read_bytes(), handoff.stat().st_mtime_ns)
    for operation in ("plan", "status"):
        read(repo, operation, manifest, Readers(dict(ALL_PRESENT)))
    assert (handoff.read_bytes(), handoff.stat().st_mtime_ns) == before
    assert lock.probe(repo / ".apply-state") is None


def test_a_held_lock_is_a_warning_for_plan_and_status(repo):  # AP-LOCK-01
    manifest = put(repo, "database-only")
    with lock.ApplyLock(repo / ".apply-state", "other", "apply").acquire(1):
        code, doc = read(repo, "status", manifest, Readers(dict(ALL_PRESENT)))
    assert code == 0 and doc["warnings"][0]["code"] == "apply_in_progress"


def test_status_exits_0_on_a_missing_service_and_reports_unknown_blocks(repo):  # AP-DEG-03
    manifest = put(repo, "database-only")
    err = {"code": "missing_platform_service", "message": "not installed", "context": {"service": "SVC-07"}}
    facts = {"facts_version": 1, "slug": "example-db", "vlan_id": 102, "stopped_at": "preflight", "outcome_hint": "missing_platform_service",
             "steps": [], "sections": {}, "mutated": False, "preflight_errors": {"database": [err]}}
    code, doc = read(repo, "status", manifest, Readers(None, rc=2, facts=facts))
    assert code == 0 and {b["state"] for b in doc["blocks"]} == {"unknown"} and doc["errors"][0]["code"] == "missing_platform_service"
    code, doc = read(repo, "plan", manifest, Readers(None, rc=2, facts=facts))
    assert code == 4 and doc["changes"] == []


def test_an_invalid_manifest_stops_plan_with_its_validation_exit(repo):
    manifest = put(repo, "database-only")
    (repo / manifest).write_text((repo / manifest).read_text(encoding="utf-8") + "\nextra: 1\n", encoding="utf-8")
    readers = Readers(dict(ALL_PRESENT))
    code, doc = read(repo, "plan", manifest, readers)
    assert code == 1 and doc["changes"] == [] and readers.argv is None


def write_handoff(repo: Path, name: str, manifest: str) -> Path:
    doc = yaml.safe_load((EXAMPLES / f"{name}.handoff.yml").read_text(encoding="utf-8"))
    doc["manifest"]["sha256"] = hashlib.sha256((repo / manifest).read_bytes()).hexdigest()
    path = repo / manifest.replace("consumer-manifest.yml", "consumer-handoff.yml")
    ch.write_atomic(path, doc)
    return path


def test_promote_expose_changes_only_named_keys(repo):  # AT-P05
    manifest = put(repo, "workload-expose")
    path = write_handoff(repo, "workload-expose", manifest)
    before = yaml.safe_load(path.read_text(encoding="utf-8"))
    observed = dict(ALL_PRESENT, expose={"route": True, "probe_status": 200})
    code, doc = read(repo, "status", manifest, Readers(observed), update_handoff=True)
    assert code == 0
    after = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert ch.validate(after) == []
    assert after["services"]["expose"]["status"] == "created" and "waiting_for" not in after["services"]["expose"]
    for key in before:
        if key not in ("generated_at", "result", "services"):
            assert after[key] == before[key], key
    for name in before["services"]:
        if name != "expose":
            assert after["services"][name] == before["services"][name]
    expose_before = {k: v for k, v in before["services"]["expose"].items() if k not in ("status", "waiting_for")}
    assert {k: v for k, v in after["services"]["expose"].items() if k != "status"} == expose_before
    assert after["result"]["counts"]["pending"] == 0 and after["result"]["status"] == "succeeded"
    assert lock.probe(repo / ".apply-state") is None, "the lock is released after the update"


def test_a_stale_handoff_is_refused_with_handoff_stale(repo):  # AT-P05
    manifest = put(repo, "workload-expose")
    path = write_handoff(repo, "workload-expose", manifest)
    before = path.read_bytes()
    (repo / manifest).write_text((repo / manifest).read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    code, doc = read(repo, "status", manifest, Readers(dict(ALL_PRESENT)), update_handoff=True)
    assert code == 2 and doc["errors"][0]["code"] == "handoff_stale" and path.read_bytes() == before


def test_plain_status_writes_nothing(repo):  # AT-P05
    manifest = put(repo, "workload-expose")
    path = write_handoff(repo, "workload-expose", manifest)
    before = path.read_bytes()
    read(repo, "status", manifest, Readers(dict(ALL_PRESENT, expose={"route": True, "probe_status": 200})))
    assert path.read_bytes() == before


def test_update_handoff_is_a_status_option_only(capsys):
    assert ca.main(["plan", "--manifest", "m", "--cluster-env", "c", "--update-handoff"]) == 2


def test_promote_expose_back_to_pending():  # HO-STAT-04
    doc = yaml.safe_load((EXAMPLES / "workload-expose.handoff.yml").read_text(encoding="utf-8"))
    up = ch.promote_expose(doc, 200, "2026-01-02T00:00:00Z", "2026-01-02T00:00:00Z")
    down = ch.promote_expose(up, 404, "2026-01-03T00:00:00Z", "2026-01-03T00:00:00Z")
    assert ch.validate(up) == [] and ch.validate(down) == []
    assert down["services"]["expose"]["waiting_for"]["observed"] == {"result": "no_router_or_path", "http_status": 404}
    assert list(down["services"]["expose"]) == list(doc["services"]["expose"])


def test_the_captured_read_errors_are_classified_as_recorded():  # live shape, AT-RD02
    shape = json.loads((REPO / "tests" / "fixtures" / "live-shapes" / "openbao-read-errors.json").read_text(encoding="utf-8"))
    expected = {"unknown": None, "absent": False}
    for key in ("permission_denied", "policy_permission_denied", "not_found", "policy_not_found", "approle_not_found"):
        case = shape[key]
        assert cp.classify_read(case["rc"], "\n".join(case["stderr_lines"])) is expected[case["classification"]], key
    assert cp.classify_read(0) is True
    assert cp.classify_read(2, "connection refused") is None and cp.classify_read(2, "") is None


def test_a_denied_read_is_never_absent():  # live finding: a 403 for every path
    for text in ("Code: 403. Errors:\n* permission denied", "Error: Vault is sealed", "dial tcp: i/o timeout"):
        assert cp.classify_read(2, text) is None


# --- the sso and object_storage readers (live shapes captured 2026-12-02) -----------------------------------------------------------

SHAPES = REPO / "tests" / "fixtures" / "live-shapes"


def test_the_org_search_shapes_are_classified_as_recorded():
    shape = json.loads((SHAPES / "zitadel-org-search.json").read_text(encoding="utf-8"))
    expected = {"present": True, "absent": False, "unknown": None}
    for key in ("present", "absent", "denied"):
        case = shape[key]
        assert cp.classify_org(case["status"], case.get("result_count", 0)) is expected[case["classification"]], key
    assert cp.classify_org(-1, 0) is None and cp.classify_org(503, 0) is None


def test_the_bucket_info_shapes_are_classified_as_recorded():
    shape = json.loads((SHAPES / "garage-bucket-info.json").read_text(encoding="utf-8"))
    assert cp.classify_read(shape["present"]["rc"], "") is True
    assert cp.classify_read(shape["absent"]["rc"], "\n".join(shape["absent"]["stderr_lines"])) is False
    assert cp.classify_read(255, "ssh: connect to host 10.0.20.22 port 22: No route to host") is None


def test_observe_reads_the_org_and_each_bucket():
    raw = {"slug": "x", "vlan_id": 101, "inventories": {}, "bao": [], "route_known": False, "route_exists": False, "probe_status": None,
           "sso_org": {"status": 200, "count": 1},
           "buckets": [{"name": "attachments", "rc": 0, "stderr": ""},
                       {"name": "files", "rc": 1, "stderr": "Error: GetBucketInfo returned NoSuchBucket (404): Bucket not found: proj-x-files"},
                       {"name": "media", "rc": 255, "stderr": "ssh: connect to host"}]}
    obs = cp.observe(raw)
    assert obs["sso"]["org"] is True
    assert obs["object_storage"]["buckets"] == {"attachments": True, "files": False, "media": None}
    unread = cp.observe({**raw, "sso_org": None, "buckets": None})
    assert unread["sso"]["org"] is None and unread["object_storage"]["buckets"] is None


def test_the_new_readers_are_read_only_and_send_the_token_only_in_a_header():
    tasks = yaml.safe_load(STATUS_TASKS.read_text(encoding="utf-8"))
    org = next(t for t in tasks if "ansible.builtin.uri" in t and "_search" in str(t["ansible.builtin.uri"]["url"]))
    assert org["ansible.builtin.uri"]["method"] == "POST" and org["no_log"] is True
    assert "Authorization" in org["ansible.builtin.uri"]["headers"] and "token" not in str(org["ansible.builtin.uri"]["url"]).lower()
    bucket = next(t for t in tasks if "ansible.builtin.command" in t and "bucket" in json.dumps(t["ansible.builtin.command"]["argv"]))
    assert "info" in json.dumps(bucket["ansible.builtin.command"]["argv"]) and bucket.get("failed_when") is False
