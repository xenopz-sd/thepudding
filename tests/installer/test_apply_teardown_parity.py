"""Teardown parity of the apply path (manifest-apply-entrypoint S9): AT-T04, AT-E03, AP-CS-03, AP-CS-04.
Every resource class that apply creates has a teardown, and a `role:` teardown names a task that exists in
`consumer_clean_slate`. `test_teardown_parity.py` (the existing guard) is not edited and runs on its own.
Offline.
"""
from __future__ import annotations
from pathlib import Path
import yaml
import consumer_apply_resources as car
REPO = Path(__file__).resolve().parents[2]
PLAYBOOKS = REPO / "ansible" / "playbooks"
CLEAN_SLATE = REPO / "ansible" / "roles" / "consumer_clean_slate" / "tasks"
CAT = car.load_catalogue()


def task_names(directory: Path) -> list[str]:
    names: list[str] = []

    def walk(tasks):
        for task in tasks or []:
            if isinstance(task, dict):
                if "name" in task:
                    names.append(str(task["name"]))
                for key in ("block", "rescue", "always"):
                    walk(task.get(key))

    for path in sorted(directory.glob("*.yml")):
        walk(yaml.safe_load(path.read_text(encoding="utf-8")))
    return names


def test_every_resource_class_has_a_teardown():  # AT-T04
    assert CAT["resources"]
    for res in CAT["resources"]:
        assert res["teardown"]["kind"] in ("role", "guest", "none-by-design"), res["id"]
        if res["teardown"]["kind"] == "none-by-design":
            assert res["teardown"]["reason"].strip(), res["id"]


def test_every_role_teardown_names_a_task_that_exists():  # AT-T04
    names = task_names(CLEAN_SLATE)
    assert names
    missing = [r["id"] for r in CAT["resources"] if r["teardown"]["kind"] == "role" and not any(r["teardown"]["task"] in n for n in names)]
    assert missing == []


def test_every_resource_is_created_by_a_catalogued_step():
    ids = set(car.step_ids(CAT))
    for res in CAT["resources"]:
        assert res["created_by"] in ids, res["id"]


def test_every_implemented_step_that_mutates_something_has_a_resource_or_none():
    """A step that changes shared state has at least one catalogued resource class, so a new step cannot slip past parity."""
    covered = {r["created_by"] for r in CAT["resources"]}
    uncovered = [
        s["id"] for s in CAT["steps"]
        if s["implemented"] and s["mutates"].lower() not in ("none", "known_hosts", "proxmox host", "the handoff file") and s["id"] not in covered
    ]
    # gateway mutates the Proxmox host and is idempotent infrastructure kept on purpose; workload_inventory writes a generated inventory
    allowed = {"db_inventory", "workload_inventory", "l3_reachability", "gateway", "sso_org_unused"}
    assert set(uncovered) <= allowed, uncovered


def test_the_negative_case_is_caught():  # AT-T04
    names = task_names(CLEAN_SLATE)
    fake = {"id": "x", "created_by": "network_slice", "where": "w", "teardown": {"kind": "role", "task": "A task that does not exist"}}
    assert not any(fake["teardown"]["task"] in n for n in names)


def test_exactly_one_consumer_bootstrap_playbook():  # AT-E03
    consumer = sorted(p.name for p in PLAYBOOKS.glob("*consumer*-bootstrap.yml"))
    assert consumer == ["project-consumer-bootstrap.yml"]
    play = yaml.safe_load((PLAYBOOKS / "project-consumer-bootstrap.yml").read_text(encoding="utf-8"))[0]
    assert play["vars"]["consumer_action"] == "apply"
    phases = [t["name"].split(" — ")[0] for t in play["tasks"] if str(t.get("name", "")).startswith("Phase ")]
    assert phases == ["Phase 1", "Phase 2", "Phase 3", "Phase 4"]
    for path in PLAYBOOKS.glob("*.yml"):
        if path.name != "project-consumer-bootstrap.yml":
            assert "consumer_action" not in path.read_text(encoding="utf-8"), path.name


def test_a_ready_playbook_is_not_a_bootstrap_playbook():  # AT-E03 (the file arrives with slice S10)
    assert not (PLAYBOOKS / "consumer-workload-ready-bootstrap.yml").exists()
    assert not list(PLAYBOOKS.glob("consumer-*-bootstrap.yml"))


def test_no_teardown_is_a_note():  # item 4 (clean per-slug reset): a NOTE debug task removes nothing
    catalogue = yaml.safe_load((REPO / "scripts" / "installer" / "consumer-apply-resources.yaml").read_text(encoding="utf-8"))
    notes = [r["id"] for r in catalogue["resources"] if r["teardown"].get("kind") == "role" and "NOTE" in r["teardown"]["task"]]
    assert notes == [], f"resources whose teardown is only a NOTE: {notes}"


def test_the_records_the_e2e_found_left_over_are_catalogued():  # live E2E residue after a consumer clean-slate
    catalogue = yaml.safe_load((REPO / "scripts" / "installer" / "consumer-apply-resources.yaml").read_text(encoding="utf-8"))
    where = " ".join(r["where"] for r in catalogue["resources"])
    for record in ("secret/proj-<slug>/postgres", "secret/proj-<slug>/zitadel/oidc/<app>", "secret/data/<slug>/db", "policy-<slug>",
                   "auth/approle/role/<slug>-workload", "auth/jwt/role/<slug>-ci"):
        assert record in where, record
