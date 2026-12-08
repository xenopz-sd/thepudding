#!/usr/bin/env python3
"""Step and resource catalogue of the consumer apply path, and the facts file builder.

Spec: manifest-apply-entrypoint AP-PART-01, AP-PART-02 (step ids), AP-CS-03, AP-CS-04 (teardown parity),
design "The facts file". The catalogue is data (``consumer-apply-resources.yaml``); this module loads and
checks it and turns what the playbook recorded into the facts document that the launcher reads.

* :func:`load_catalogue` validates the data file against ``consumer-apply-resources.schema.json``.
* :func:`applicable_steps` selects the implemented steps that a manifest needs, in execution order.
* :func:`build_facts` assigns ``done``, ``failed`` or ``not_attempted`` to every applicable step. The
  failing step is the first applicable step of the failed phase that the playbook did not record
  (the playbook records a step only after it passed), and every later step is ``not_attempted``
  (HO-STAT-07).
* The CLI ``facts`` writes the facts file with mode 0600, atomically. The playbook calls it from
  ``consumer_facts_flush`` in every ``rescue`` and once at the end of a successful run.

The facts file carries ids, states and booleans only (HO-SEC-04). No secret reaches this module.
"""
from __future__ import annotations
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping
import yaml
from jsonschema import Draft202012Validator
__all__ = [
    "CATALOGUE_PATH",
    "SCHEMA_PATH",
    "FACTS_VERSION",
    "PHASES",
    "load_catalogue",
    "step_ids",
    "applicable_steps",
    "build_facts",
    "write_facts",
    "main",
]
CATALOGUE_PATH = Path(__file__).resolve().with_name("consumer-apply-resources.yaml")
SCHEMA_PATH = Path(__file__).resolve().with_name("consumer-apply-resources.schema.json")
FACTS_VERSION = 1
#: Phases in execution order. ``preflight`` has no step of its own: its failures are reported by the closure.
PHASES = ("preflight", "provision", "bootstrap", "handoff")
STATES = ("done", "failed", "not_attempted", "unrecorded")


class CatalogueError(ValueError):
    """The catalogue file does not match its schema."""


def load_catalogue(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    data = yaml.safe_load(Path(path or CATALOGUE_PATH).read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda e: [str(p) for p in e.absolute_path])
    if errors:
        e = errors[0]
        raise CatalogueError("/" + "/".join(str(p) for p in e.absolute_path) + ": " + e.message[:160])
    ids = [s["id"] for s in data["steps"]]
    if len(ids) != len(set(ids)):
        raise CatalogueError("duplicate step id")
    known = set(ids)
    for res in data["resources"]:
        if res["created_by"] not in known:
            raise CatalogueError(f"resource {res['id']} is created by an unknown step {res['created_by']!r}")
    return data


def step_ids(catalogue: Mapping[str, Any], implemented_only: bool = False) -> list[str]:
    return [s["id"] for s in catalogue["steps"] if s["implemented"] or not implemented_only]


def applicable_steps(catalogue: Mapping[str, Any], declared: Iterable[str]) -> list[dict[str, Any]]:
    """Implemented steps that apply to a manifest declaring ``declared`` blocks, in execution order."""
    blocks = set(declared)
    return [s for s in catalogue["steps"] if s["implemented"] and (not s["applies_when"] or blocks & set(s["applies_when"]))]


def build_facts(
    catalogue: Mapping[str, Any],
    *,
    slug: str,
    vlan_id: int | None,
    declared: Iterable[str],
    recorded: Mapping[str, Mapping[str, Any]],
    failed_phase: str | None = None,
    outcome_hint: str | None = None,
    preflight_errors: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The facts document (design, "The facts file"). Pure."""
    if failed_phase is not None and failed_phase not in PHASES:
        raise CatalogueError(f"unknown phase {failed_phase!r}")
    steps: list[dict[str, Any]] = []
    failure_seen = failed_phase == "preflight"
    for step in applicable_steps(catalogue, declared):
        entry: dict[str, Any] = {"id": step["id"], "sections": list(step["sections"])}
        rec = recorded.get(step["id"])
        if rec is not None:
            entry["state"] = rec.get("state", "done")
            entry["changed"] = bool(rec.get("changed", False))
        elif failed_phase is None:
            entry["state"] = "unrecorded"
            entry["changed"] = False
        elif not failure_seen and step["phase"] == failed_phase:
            entry["state"] = "failed"
            entry["changed"] = False
            entry["error"] = {"code": "provision_failed"}
            failure_seen = True
        elif failure_seen or PHASES.index(step["phase"]) > PHASES.index(failed_phase):
            entry["state"] = "not_attempted"
            entry["changed"] = False
        else:
            entry["state"] = "unrecorded"
            entry["changed"] = False
        steps.append(entry)
    hint = outcome_hint or ("succeeded" if failed_phase is None else "run_failed")
    return {
        "facts_version": FACTS_VERSION,
        "slug": slug,
        "vlan_id": vlan_id,
        "stopped_at": failed_phase or "none",
        "outcome_hint": hint,
        "steps": steps,
        "sections": {},
        "mutated": any(s["changed"] for s in steps),
        "preflight_errors": dict(preflight_errors or {}),
    }


def write_facts(path: str | os.PathLike[str], facts: Mapping[str, Any]) -> None:
    """Write the facts file atomically with mode 0600 (it is read by the launcher, then deleted)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".consumer-facts.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(facts, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fchmod(handle.fileno(), 0o600)
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="consumer_apply_resources", description="Step catalogue helper for the apply playbook.")
    sub = parser.add_subparsers(dest="command", required=True)
    f = sub.add_parser("facts", help="Write the facts file from what the playbook recorded.")
    f.add_argument("--out", required=True)
    f.add_argument("--slug", required=True)
    f.add_argument("--vlan-id", type=int, default=None)
    f.add_argument("--declared", default="", help="Comma separated manifest blocks (expose only when enabled).")
    f.add_argument("--recorded", default="{}", help="JSON object: step id to {state, changed}.")
    f.add_argument("--failed-phase", default=None, choices=PHASES)
    f.add_argument("--outcome-hint", default=None)
    f.add_argument("--preflight-errors", default="{}", help="JSON object: manifest block to the list of closure errors.")
    sub.add_parser("ids", help="Print the implemented step ids, one per line.")
    args = parser.parse_args(argv)
    try:
        catalogue = load_catalogue()
        if args.command == "ids":
            print("\n".join(step_ids(catalogue, implemented_only=True)))
            return 0
        recorded = json.loads(args.recorded)
        if not isinstance(recorded, dict):
            raise CatalogueError("--recorded must be a JSON object")
        facts = build_facts(
            catalogue,
            slug=args.slug,
            vlan_id=args.vlan_id,
            declared=[b for b in args.declared.split(",") if b],
            recorded=recorded,
            failed_phase=args.failed_phase,
            outcome_hint=args.outcome_hint,
            preflight_errors=json.loads(args.preflight_errors),
        )
        write_facts(args.out, facts)
        return 0
    except (CatalogueError, json.JSONDecodeError, OSError, yaml.YAMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
