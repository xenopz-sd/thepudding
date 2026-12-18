#!/usr/bin/env python3
"""What a project teardown has to reverse, from the platform's own evidence (AC-12, 2026-12-16).
A teardown must clean up whatever an apply left, also after an apply that stopped early. The run-2 teardown stopped on the user-manager
teardown of an ``sso`` block whose ZITADEL and OpenBao were never installed: the child tried to reach a guest that never existed. A
platform service is in one of four states, from the markers of fix MR !264 (``service_adopt``) and its generated inventory:
* ``installed``: the completion marker ``<service>.installed.json``;
* ``legacy``: the generated inventory without any marker (installed by an earlier release): treated as installed;
* ``partial``: the launcher's start marker ``<service>.install-started.json`` without the completion marker;
* ``never``: none of these.
Per teardown step, from the services it needs:
* a needed service ``never`` installed: nothing of the project can be in it: ``skip``, with the reason;
* a needed service ``partial``: when none of its guests answers on SSH (or it has no inventory yet), nothing of the project can be in
  it either: ``skip``; when a guest answers: ``run`` (the teardown tolerates "not there");
* otherwise ``run``. An installed service that does not answer is not skipped: its teardown runs and fails in strict mode.
A slug that is not in the registry has nothing remote (apply registers before it creates anything): every remote step is ``skip``. The
project's own guests (the DB, the workload) are torn down when their generated inventory or their local Terraform state with resources
exists, or a VMID is given; otherwise they were never created: ``skip``. Read-only; the only network access is a TCP connect to port 22.
    teardown_scope.py --repo-root <root> --slug <slug> --manifest <file> [--db-vmid N] [--ssh-port 22]   # one JSON document
"""
from __future__ import annotations
import argparse
import json
import socket
import sys
from pathlib import Path
from typing import Any, Callable, Mapping
import yaml
HERE = Path(__file__).resolve().parent
COMPLETION, STARTED = ".installed.json", ".install-started.json"
#: Each remote teardown step of the consumer clean-slate: the manifest blocks that make it apply, and the platform services it needs.
STEPS: dict[str, dict[str, Any]] = {
    "usermgr": {"blocks": ["sso"], "needs": ["SVC-07", "SVC-06"]},
    "org": {"blocks": ["sso"], "needs": ["SVC-07", "SVC-06"]},
    "object_storage": {"blocks": ["object_storage"], "needs": ["SVC-07", "SVC-03"]},
    "openbao": {"blocks": ["secrets", "database", "sso", "object_storage"], "needs": ["SVC-07"]},
    "route": {"blocks": ["expose"], "needs": ["SVC-09"]},
}
def load_graph(source_root: Path = HERE.parents[1]) -> dict[str, Any]:
    return yaml.safe_load((source_root / "scripts/installer/consumer-dependency-graph.yaml").read_text(encoding="utf-8"))
def _inventory(graph: Mapping[str, Any], node: str) -> str | None:
    evidence = (graph["nodes"].get(node) or {}).get("evidence") or {}
    return evidence.get("path") if evidence.get("type") == "file" else None
def service_state(graph: Mapping[str, Any], repo_root: Path, node: str) -> str:
    inventory = _inventory(graph, node)
    if not inventory:
        raise ValueError(f"{node} has no file evidence")
    stem = repo_root / inventory[: -len(".generated.yml")]
    if stem.with_name(stem.name + COMPLETION).exists():
        return "installed"
    if stem.with_name(stem.name + STARTED).exists():
        return "partial"
    return "legacy" if (repo_root / inventory).exists() else "never"
def _hosts(repo_root: Path, inventory: str) -> list[str]:
    try:
        data = yaml.safe_load((repo_root / inventory).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    out: list[str] = []
    def walk(group: Mapping[str, Any]) -> None:
        for name, host in ((group or {}).get("hosts") or {}).items():
            out.append(str((host or {}).get("ansible_host") or name))
        for child in ((group or {}).get("children") or {}).values():
            walk(child)
    for group in data.values() if isinstance(data, dict) else []:
        walk(group)
    return out
def _answers(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
def _registered(repo_root: Path, slug: str) -> bool:
    try:
        rows = (yaml.safe_load((repo_root / "infra/platform-foundation/projects.yaml").read_text(encoding="utf-8")) or {}).get("projects") or []
    except (OSError, yaml.YAMLError):
        return False
    return any(r.get("slug") == slug and r.get("status") != "decommissioned" for r in rows if isinstance(r, dict))
def _state_has_resources(path: Path) -> bool:
    try:
        return bool((json.loads(path.read_text(encoding="utf-8")) or {}).get("resources"))
    except (OSError, ValueError):
        return False
def scope(source_root: Path, repo_root: Path, slug: str, manifest: Mapping[str, Any], *, db_vmid: int = 0, ssh_port: int = 22,
          answers: Callable[[str, int], bool] = _answers) -> dict[str, Any]:
    graph = load_graph(source_root)
    states = {node: service_state(graph, repo_root, node) for node in sorted({n for s in STEPS.values() for n in s["needs"]})}
    registered = _registered(repo_root, slug)
    reachable: dict[str, bool] = {}
    def partial_answers(node: str) -> bool:
        if node not in reachable:
            inventory = _inventory(graph, node)
            hosts = _hosts(repo_root, inventory) if inventory and (repo_root / inventory).exists() else []
            reachable[node] = any(answers(h, ssh_port) for h in hosts)
        return reachable[node]
    steps: dict[str, dict[str, str]] = {}
    for name, spec in STEPS.items():
        if not any(b in manifest for b in spec["blocks"]):
            steps[name] = {"action": "not_declared", "reason": f"the manifest declares none of {', '.join(spec['blocks'])}"}
            continue
        if not registered:
            steps[name] = {"action": "skip", "reason": f"'{slug}' is not in the registry: apply registers a project before it creates anything"}
            continue
        never = [n for n in spec["needs"] if states[n] == "never"]
        silent = [n for n in spec["needs"] if states[n] == "partial" and not partial_answers(n)]
        partial = [n for n in spec["needs"] if states[n] == "partial" and n not in silent]
        if never:
            steps[name] = {"action": "skip", "reason": f"{', '.join(never)} was never installed on this platform: nothing of the project can be in it"}
        elif silent:
            steps[name] = {"action": "skip", "reason": (f"{', '.join(silent)} is partially installed and its guest does not answer: nothing of "
                                                        "the project can be in it")}
        elif partial:
            steps[name] = {"action": "run", "reason": f"{', '.join(partial)} is partially installed: torn down, 'not there' tolerated"}
        else:
            steps[name] = {"action": "run", "reason": "installed"}
    project = repo_root / "infra" / "projects" / slug
    for name, block, inventory, state in (
            ("db", "database", f"ansible/inventory/{slug}-consumer.generated.yml", project / "db" / f"{slug}-db.tfstate"),
            ("workload", "workload", f"ansible/inventory/{slug}-workload.generated.yml", project / "workload" / f"{slug}-workload.tfstate")):
        declared = block in manifest and (block != "workload" or bool((manifest.get("workload") or {}).get("enabled")))
        if not declared:
            steps[name] = {"action": "not_declared", "reason": f"the manifest declares no {'enabled ' if block == 'workload' else ''}{block}"}
        elif not registered:
            steps[name] = {"action": "skip", "reason": f"'{slug}' is not in the registry: its {block} guest was never created"}
        elif (repo_root / inventory).exists() or _state_has_resources(state) or (name == "db" and db_vmid > 0):
            steps[name] = {"action": "run", "reason": "the guest's inventory or Terraform state exists" if not db_vmid else "a VMID was given"}
        else:
            steps[name] = {"action": "skip", "reason": f"the {block} guest was never created (no inventory, no Terraform state with resources)"}
    return {"slug": slug, "registered": registered, "services": states, "steps": steps}
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="What a project teardown has to reverse (read-only).")
    ap.add_argument("--repo-root", required=True)
    ap.add_argument("--slug", required=True)
    ap.add_argument("--manifest", default="")
    ap.add_argument("--db-vmid", type=int, default=0)
    ap.add_argument("--ssh-port", type=int, default=22)
    a = ap.parse_args(argv)
    try:
        manifest = (yaml.safe_load(Path(a.manifest).read_text(encoding="utf-8")) or {}) if a.manifest and Path(a.manifest).is_file() else {}
    except yaml.YAMLError:
        manifest = {}
    json.dump(scope(HERE.parents[1], Path(a.repo_root), a.slug, manifest, db_vmid=a.db_vmid, ssh_port=a.ssh_port), sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    return 0
if __name__ == "__main__":
    sys.exit(main())
