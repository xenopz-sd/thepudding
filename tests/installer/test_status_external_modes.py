"""`status` with PLATFORM_ROUTE_MODE=external and PLATFORM_DNS_MODE=external (fix-status-route-external-schema).

The workstation's route path is `external` in that mode. `status` reported it in `workstation.route.path`, but the plan/status result
schema allowed only `nm`, `helper` and `announced`, so the result failed its own schema and status exited 9 `internal_error`. Every
result schema with that object must allow the same values. Offline: the real `Workstation.status` against the offline workstation of the
suite (conftest), with the route probe injected.
"""
from __future__ import annotations
import io
import json
from pathlib import Path

import consumer_apply as ca
import consumer_plan as cp
import platform_isolation as pi
import workstation_network as wn
import test_local_mode_registration as reg
from test_plan_platform_isolation import FirewallCluster, Readers, _registered, _xproj, repo  # noqa: F401 (fixture)

REPO = Path(__file__).resolve().parents[2]
SCHEMAS = sorted((REPO / "scripts" / "installer").glob("*result.schema.json"))


def _status(repo, env_extra: str):
    path = repo / "cluster.dev.env"
    path.write_text(path.read_text(encoding="utf-8") + env_extra, encoding="utf-8")
    out = io.StringIO()
    readers = Readers({"vlan_id": 140, "database": {"guest": True}, "secrets": {"policy": True, "approle": True}, "workload": {"guest": True}})
    cluster = FirewallCluster(rules=_xproj(",".join(pi.project_vlan_cidrs(prefix="10.0"))), vnets=["p20", "p140"])
    workstation = wn.Workstation()
    code = ca.run_read("status", _registered(repo), "cluster.dev.env", "json", False, 2, out=out, runner=readers,
                       state_dir=repo / ".apply-state", repo_root=repo, proxmox=cluster, today=reg.TODAY,
                       workstation_check=lambda env: workstation.status(env, route_probe=lambda _e, _v: (True, "VLAN 20: routed outside")))
    return code, json.loads(out.getvalue())


def test_status_with_both_external_modes_passes_its_schema_and_reports_external_paths(repo):
    code, doc = _status(repo, "PLATFORM_ROUTE_MODE=external\nPLATFORM_DNS_MODE=external\n")
    assert cp.validate_plan(doc) == [], cp.validate_plan(doc)
    assert code != 9 and doc["exit_code"] != 9 and not any(e.get("code") == "internal_error" for e in doc.get("errors", []))
    workstation = doc["workstation"]
    assert workstation["route"]["path"] == "external" and workstation["route"]["persistent"] is True
    assert workstation["dns"]["path"] == "external"


def test_status_in_managed_mode_is_unchanged(repo):
    code, doc = _status(repo, "")
    assert cp.validate_plan(doc) == [] and doc["exit_code"] != 9
    assert doc["workstation"]["route"]["path"] in ("nm", "helper", "announced")


# --- the guard: every result schema with workstation.route.path allows the same values ----------------------------------------------------
def _route_path_enums():
    found = {}
    for path in SCHEMAS:
        schema = json.loads(path.read_text(encoding="utf-8"))
        route = (((schema.get("properties") or {}).get("workstation") or {}).get("properties") or {}).get("route") or {}
        enum = ((route.get("properties") or {}).get("path") or {}).get("enum")
        if enum is not None:
            found[path.name] = set(enum)
    return found


def test_every_result_schema_with_workstation_route_path_allows_the_same_values():
    found = _route_path_enums()
    assert {"consumer-apply-result.schema.json", "consumer-plan-result.schema.json"} <= set(found), found  # non-vacuity
    values = set().union(*found.values())
    assert all(enum == values for enum in found.values()), found
    assert "external" in values


def test_the_values_are_every_path_the_workstation_module_reports():
    # route_plan's paths: nm, helper, announced (managed), external (PLATFORM_ROUTE_MODE=external)
    source = (REPO / "scripts" / "installer" / "workstation_network.py").read_text(encoding="utf-8")
    for value in set().union(*_route_path_enums().values()):
        assert f'"path": "{value}"' in source, value


def test_the_changelog_records_the_fix():
    unreleased = (REPO / "CHANGELOG.md").read_text(encoding="utf-8").split("## [0.25.0]", 1)[0]
    assert "workstation.route.path" in unreleased and "status" in unreleased
