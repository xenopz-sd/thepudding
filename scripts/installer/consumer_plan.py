#!/usr/bin/env python3
"""Plan and status of a consumer manifest against the observed platform (manifest-v2-contract MC-LIFE-01 to 05, apply AP-RD, AP-IDEM-03).

Pure. The read-only readers (role ``consumer_status``) collect an **observed** document; :func:`compute` compares it with the effective
manifest and returns ``changes`` (what apply would do), ``orphaned`` (what exists and the manifest no longer declares) and ``blocks`` (one
state per declared block). Nothing here reads a file or the platform, and nothing is applied: ``applied`` is always false.

``observed`` has one entry per block. A value is ``True`` (present), ``False`` (absent) or ``None`` (the reader could not tell). A block
with an unreadable resource is ``unknown`` with a reason, never guessed (AP-IDEM-03):

    {"database": {"guest": bool, "bridge": bool}, "sso": {"oidc": {app: bool}, "org": bool},
     "secrets": {"policy": bool, "approle": bool}, "object_storage": {"s3_bridge": bool, "buckets": {purpose: bool}},
     "workload": {"guest": bool}, "expose": {"route": bool, "probe_status": int | None}}
"""
from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping
from jsonschema import Draft202012Validator
__all__ = ["SCHEMA_PATH", "compute", "observe", "classify_org", "classify_read", "validate_plan", "main", "STATES"]
SCHEMA_PATH = Path(__file__).resolve().with_name("consumer-plan-result.schema.json")
STATES = ("converged", "drifted", "absent", "pending", "unknown")
PENDING_STATUSES = (-1, 404, 502, 503, 504)
_VALIDATOR = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def _resource(block: str, resource: str, present: bool | None, path: str) -> tuple[dict[str, Any] | None, str | None]:
    """(change, unknown reason) for one resource. ``present`` None is unknown: no change is invented."""
    if present is None:
        return None, f"{resource} could not be read"
    return ({"block": block, "resource": resource, "action": "none" if present else "create", "destructive": False, "path": path}), None


def _block_state(changes: list[dict[str, Any]], unknown: list[str]) -> tuple[str, str]:
    if unknown:
        return "unknown", "; ".join(unknown)[:300]
    actions = {c["action"] for c in changes}
    if not changes or actions == {"none"}:
        return "converged", "every resource is present"
    if actions == {"create"}:
        return "absent", "no resource is present yet"
    return "drifted", "some resources are present and some are not"


def compute(effective: Mapping[str, Any], observed: Mapping[str, Any], slug: str, operation: str = "plan") -> dict[str, Any]:
    """The plan and block states. ``operation`` is ``plan`` or ``status``; the data is the same (MC-LIFE-05)."""
    changes: list[dict[str, Any]] = []
    orphaned: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []

    def block(name: str, items: list[tuple[str, bool | None, str]]) -> list[dict[str, Any]]:
        mine: list[dict[str, Any]] = []
        unknown: list[str] = []
        for resource, present, path in items:
            change, reason = _resource(name, resource, present, path)
            if change:
                mine.append(change)
            if reason:
                unknown.append(reason)
        state, detail = _block_state(mine, unknown)
        blocks.append({"block": name, "state": state, "detail": detail})
        return mine

    obs = observed
    if effective.get("database") is not None:
        d = obs.get("database") or {}
        changes += block("database", [("database guest", d.get("guest"), "/database"), (f"secret/data/{slug}/db", d.get("bridge"), "/database")])
    if effective.get("sso") is not None:
        s = obs.get("sso") or {}
        items: list[tuple[str, bool | None, str]] = [(f"organization {effective['sso']['org_name']}", s.get("org"), "/sso")]
        for i, app in enumerate(effective["sso"].get("app_registrations") or []):
            if app.get("app_type") == "confidential-web":
                items.append((f"secret/data/{slug}/oidc/{app['name']}", (s.get("oidc") or {}).get(app["name"]), f"/sso/app_registrations/{i}"))
        changes += block("sso", items)
    if effective.get("secrets") is not None:
        sec = obs.get("secrets") or {}
        changes += block("secrets", [(f"policy {effective['secrets']['policy']}", sec.get("policy"), "/secrets"),
                                     (f"approle {slug}-workload", sec.get("approle"), "/secrets")])
    if effective.get("object_storage") is not None:
        o = obs.get("object_storage") or {}
        items = [(f"secret/data/{slug}/s3", o.get("s3_bridge"), "/object_storage")]
        buckets = o.get("buckets")
        for i, purpose in enumerate(effective["object_storage"].get("buckets") or []):
            items.append((f"bucket proj-{slug}-{purpose}", (buckets or {}).get(purpose) if isinstance(buckets, Mapping) else None,
                          f"/object_storage/buckets/{i}"))
        changes += block("object_storage", items)
    workload = effective.get("workload") or {}
    if workload.get("enabled"):
        changes += block("workload", [(f"guest workload-{obs.get('vlan_id', '<vlan>')}-01", (obs.get("workload") or {}).get("guest"), "/workload")])
    expose = effective.get("expose")
    e = obs.get("expose") or {}
    route_name = f"route {(expose or {}).get('host', slug)}"
    if expose is not None and expose.get("enabled"):
        mine = block("expose", [(route_name, e.get("route"), "/expose")])
        changes += mine
        status = e.get("probe_status")
        if blocks[-1]["state"] == "converged" and status is not None and status in PENDING_STATUSES:
            blocks[-1] = {"block": "expose", "state": "pending", "detail": f"the route is registered and the app answers {status}"}
    elif expose is not None:  # explicit enabled: false (AP-EXP-06)
        if e.get("route"):
            changes.append({"block": "expose", "resource": route_name, "action": "reconcile-remove", "destructive": True, "path": "/expose/enabled"})
            blocks.append({"block": "expose", "state": "drifted", "detail": "the route exists and expose.enabled is false"})
        elif e.get("route") is None:
            blocks.append({"block": "expose", "state": "unknown", "detail": "the route could not be read"})
        else:
            blocks.append({"block": "expose", "state": "converged", "detail": "no route, as declared"})
    elif e.get("route"):  # no expose block: leave the route, list it (AP-EXP-06)
        orphaned.append({"block": "expose", "resource": f"route {slug}"})
    for name in ("database", "sso", "secrets", "object_storage"):
        # Records of a block the manifest no longer declares stay in place; list the ones the readers saw.
        if effective.get(name) is None:
            seen = (obs.get(name) or {})
            if any(v for v in seen.values() if v is True):
                orphaned.append({"block": name, "resource": f"{name} resources of {slug}"})
    return {"result_schema_version": 1, "operation": operation, "slug": slug, "changes": changes, "orphaned": orphaned, "blocks": blocks,
            "applied": False}


def validate_plan(result: Mapping[str, Any]) -> list[str]:
    found = sorted(_VALIDATOR.iter_errors(result), key=lambda e: [str(p) for p in e.absolute_path])
    return ["/" + "/".join(str(p) for p in e.absolute_path) + f": {e.message[:160]}" for e in found]


#: A failed read that means "absent". Anything else (403 permission denied, sealed, unreachable) is unknown, never absent.
#: `No policy named: <name>` is what `bao policy read` prints for a missing policy (live capture, tests/fixtures/live-shapes).
#: `NoSuchBucket (404)` is Garage's `bucket info` for a missing bucket (live shape garage-bucket-info).
NOT_FOUND = re.compile(r"(?i)no value found at|no policy named|no existing policy|policy .* does not exist|^\s*\* role .* does not exist|code: 404"
                       r"|nosuchbucket \(404\)")
DENIED = re.compile(r"(?i)permission denied|code: 403|sealed|connection refused|i/o timeout")


def classify_read(rc: int, stderr: str = "", not_found: bool | None = None) -> bool | None:
    """True when the read succeeded, False when it said the item does not exist, None for anything else."""
    if rc == 0:
        return True
    if not_found is not None:
        return False if not_found else None
    if DENIED.search(stderr or ""):
        return None
    return False if NOT_FOUND.search(stderr or "") else None


def classify_org(status: int, result_count: int) -> bool | None:
    """The ZITADEL org search (live shape zitadel-org-search): 200 with a match is present, 200 with none is absent, else unknown."""
    if status != 200:
        return None
    return result_count > 0


def _org(entry: Mapping[str, Any] | None) -> bool | None:
    if not isinstance(entry, Mapping):
        return None
    return classify_org(int(entry.get("status", -1)), int(entry.get("count", 0)))


def _buckets(entries: Any) -> dict[str, bool | None] | None:
    if not isinstance(entries, list):
        return None
    return {str(e["name"]): _tri(e) for e in entries if isinstance(e, Mapping) and "name" in e}


def _tri(entry: Mapping[str, Any] | None) -> bool | None:
    if entry is None:
        return None
    return classify_read(int(entry.get("rc", -1)), entry.get("stderr", ""), entry.get("not_found"))


def observe(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The observed document from the raw reads of ``consumer_status``: return codes and not-found flags only."""
    reads = {r["name"]: r for r in raw.get("bao") or []}
    inventories = raw.get("inventories") or {}
    oidc = {name[len("oidc/"):]: _tri(entry) for name, entry in reads.items() if name.startswith("oidc/")}
    route = bool(raw.get("route_exists")) if raw.get("route_known") else None
    return {
        "slug": raw.get("slug"), "vlan_id": raw.get("vlan_id"),
        "database": {"guest": bool(inventories.get("consumer")), "bridge": _tri(reads.get("db"))},
        "secrets": {"policy": _tri(reads.get("policy")), "approle": _tri(reads.get("approle"))},
        "sso": {"org": _org(raw.get("sso_org")), "oidc": oidc},
        "object_storage": {"s3_bridge": _tri(reads.get("s3")), "buckets": _buckets(raw.get("buckets"))},
        "workload": {"guest": bool(inventories.get("workload"))},
        "expose": {"route": route, "probe_status": raw.get("probe_status")},
    }


def main(argv: list[str] | None = None) -> int:
    """``observe --stdin``: raw reads (JSON on stdin) to the observed document (JSON on stdout)."""
    parser = argparse.ArgumentParser(prog="consumer_plan", description="Classify the raw reads of the read-only status role.")
    parser.add_argument("command", choices=["observe"])
    parser.add_argument("--stdin", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        raw = json.load(sys.stdin)
        print(json.dumps(observe(raw)))
        return 0
    except (ValueError, TypeError, KeyError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
