#!/usr/bin/env python3
"""Local mode of the consumer launcher (consumer-local-mode): registration in the working tree and the VLAN collision check.

In ``REGISTRATION_MODE=local`` the launcher writes into this clone exactly what a registration merge request holds (AP-REG-02): one
registry row, the host-index rows the manifest needs, and the ``_TEMPLATE/`` copy. The id and row logic is imported
(``onboard_project.allocate``, ``append_entry``; ``consumer_ledger``), never copied. The cluster is read first (``proxmox_read``):
the VLAN id is allocated above every project VNet that exists there (LM-REG-02), and a VLAN whose guests belong to another slug stops
the run before anything is written (LM-VLAN-01). Every file is written atomically (temporary file in the same directory, rename).
Nothing is committed: that is the user's choice.
"""
from __future__ import annotations
import datetime as dt
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Sequence

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "infra" / "platform-foundation" / "scripts"))
import onboard_project  # noqa: E402
from netfoundation.derivation import VlanExhaustionError  # noqa: E402
import consumer_ledger  # noqa: E402
import proxmox_read as pr  # noqa: E402

__all__ = ["LocalError", "Cluster", "Plan", "read_cluster", "plan_registration", "apply_registration", "template_files",
           "REGISTRY", "LEDGER", "TEMPLATE"]
REGISTRY = "infra/platform-foundation/projects.yaml"
LEDGER = "infra/platform-foundation/host-indices.yaml"
TEMPLATE = "infra/projects/_TEMPLATE/"


class LocalError(Exception):
    """A local registration that cannot proceed. ``code`` and ``exit_code`` are apply result values; ``context`` is non-secret."""

    def __init__(self, code: str, message: str, exit_code: int, **context: Any):
        super().__init__(message)
        self.code, self.exit_code, self.context = code, exit_code, {k: str(v)[:200] for k, v in context.items()}


class Cluster(NamedTuple):
    """What the cluster holds, read once per run: the project VLANs with a VNet, and every guest with its tags."""

    project_vlans: tuple[int, ...]
    guests: tuple[pr.Guest, ...]


class Plan(NamedTuple):
    """What :func:`apply_registration` will write. ``new_row`` is the registry allocation, or None for a registered slug."""

    slug: str
    vlan_id: int
    new_row: onboard_project.Allocation | None
    ledger_rows: tuple[dict[str, Any], ...]
    template: Mapping[str, bytes]


def read_cluster(reader: pr.ProxmoxRead) -> Cluster:
    """Read the VNets and the guests. A failure is ``LocalError`` exit 8: nothing is decided on a cluster that cannot be read."""
    try:
        return Cluster(tuple(pr.project_vlans(reader.vnets())), tuple(reader.guests()))
    except pr.ProxmoxReadError as exc:
        raise LocalError("platform_service_unreachable", f"The cluster cannot be read: {exc}.", 8, service="proxmox-api") from None


def template_files(repo_root: Path) -> dict[str, bytes]:
    """The tracked files of ``_TEMPLATE/`` (what a registration merge request copies), keyed by their repository path.

    Outside a git checkout, every regular file except Terraform working files (``.terraform/``, ``*_override.tf``, state files).
    """
    root = repo_root / TEMPLATE
    listed = subprocess.run(["git", "ls-files", "-z", "--", TEMPLATE], cwd=repo_root, capture_output=True, check=False)  # noqa: S603, S607
    if listed.returncode == 0 and listed.stdout:
        paths = [p for p in listed.stdout.decode().split("\0") if p]
    else:
        paths = []
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(repo_root).as_posix()
            if (path.is_file() and not path.is_symlink() and "/.terraform/" not in rel and not rel.endswith("_override.tf")
                    and ".tfstate" not in rel):
                paths.append(rel)
    return {p: (repo_root / p).read_bytes() for p in sorted(paths)}


def _read_mapping(repo_root: Path, rel: str, list_key: str) -> dict[str, Any]:
    """A registry file as a mapping whose ``list_key`` is a list (or absent). Fails closed with ``registry_unreadable`` (exit 2): an
    unreadable or malformed registry must stop the run with a remedy, never allocate from a guess."""
    try:
        data = yaml.safe_load((repo_root / rel).read_text(encoding="utf-8"))
    except OSError as exc:
        raise LocalError("registry_unreadable", f"{rel} cannot be read: {exc.strerror or exc}.", 2, path=rel, reason="io") from None
    except yaml.YAMLError as exc:
        raise LocalError("registry_unreadable", f"{rel} is not valid YAML: {str(exc).splitlines()[0]}.", 2, path=rel,
                         reason="yaml") from None
    data = data or {}
    if not isinstance(data, dict) or not isinstance(data.get(list_key) or [], list):
        raise LocalError("registry_unreadable", f"{rel} is not a mapping with a {list_key} list.", 2, path=rel, reason="shape")
    return data


def _registry(repo_root: Path) -> dict[str, Any]:
    return _read_mapping(repo_root, REGISTRY, "projects")


def plan_registration(repo_root: Path, effective: Mapping[str, Any], cluster: Cluster, *,
                      today: dt.date | None = None) -> Plan:
    """Decide what to write, read-only. Raises ``LocalError`` for a decommissioned slug, an exhausted space or a VLAN in use."""
    slug = str(effective["slug"])
    registry = _registry(repo_root)
    row = next((r for r in registry.get("projects") or [] if isinstance(r, dict) and r.get("slug") == slug), None)
    new_row = None
    if row is not None:
        if row.get("status") == "decommissioned":
            raise LocalError("slug_not_registered", f"The slug '{slug}' is decommissioned and cannot be applied again.", 7,
                             reason="decommissioned")
        vlan = int(row["vlan_id"])
    else:
        # Allocate above the registry AND the cluster (LM-REG-02): the VNets present count as taken ids.
        seen = dict(registry)
        seen["projects"] = list(registry.get("projects") or []) + [
            {"slug": f"__cluster_p{v}", "vlan_id": v, "status": "active"} for v in cluster.project_vlans]
        try:
            new_row = onboard_project.allocate(seen, slug, today=today)
        except VlanExhaustionError:
            raise LocalError("registry_exhausted", "No VLAN id is left (the space ends at 254).", 3) from None
        vlan = new_row.vlan_id
    foreign = pr.foreign_guests(pr.guests_on_vlan(list(cluster.guests), vlan), slug)
    if foreign:
        tags = sorted({t for g in foreign for t in g.tags}) or ["(untagged)"]
        raise LocalError("vlan_in_use", f"VLAN {vlan} already holds guests of another project ({', '.join(tags)[:120]}).", 2,
                         vlan_id=vlan, guests=",".join(str(g.vmid) for g in foreign), tags=",".join(tags))
    try:
        ledger = yaml.safe_load((repo_root / LEDGER).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise LocalError("registry_unreadable", f"{LEDGER} cannot be read as YAML: {str(exc).splitlines()[0]}.", 2, path=LEDGER,
                         reason="yaml") from None
    if not isinstance(ledger, dict):
        raise LocalError("registry_unreadable", f"{LEDGER} is not a mapping of VLAN ids.", 2, path=LEDGER, reason="shape")
    missing = consumer_ledger.missing_ledger_rows(dict(effective), vlan, ledger)
    project = repo_root / "infra" / "projects" / slug
    template = {} if row is not None else {p: b for p, b in template_files(repo_root).items()
                                            if not (project / p[len(TEMPLATE):]).exists()}
    return Plan(slug, vlan, new_row, tuple(missing), template)


def _write_atomic(path: Path, content: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def apply_registration(repo_root: Path, plan: Plan) -> dict[str, Any]:
    """Write the plan: the template copy, then the ledger rows, then the registry row (last, so a crash before it is redone).

    Returns the ``registration`` object of the apply result.
    """
    project = repo_root / "infra" / "projects" / plan.slug
    registry_path = repo_root / REGISTRY
    registry_content = None
    if plan.new_row is not None:  # computed before anything is written: a registry that cannot be updated changes nothing
        try:
            registry_content = onboard_project.registry_with_entry(registry_path.read_text(encoding="utf-8"), plan.new_row)
        except onboard_project.OnboardingError as exc:
            raise LocalError("registry_unreadable", f"{REGISTRY}: {exc}", 2, path=REGISTRY, reason="update") from None
    for source, content in sorted(plan.template.items()):
        target = project / source[len(TEMPLATE):]
        mode = (repo_root / source).stat().st_mode & 0o777 if (repo_root / source).exists() else 0o644
        _write_atomic(target, content, mode)
    if plan.ledger_rows:
        ledger_path = repo_root / LEDGER
        text = consumer_ledger.extend_ledger_text(ledger_path.read_text(encoding="utf-8"), plan.vlan_id, list(plan.ledger_rows))
        _write_atomic(ledger_path, text.encode("utf-8"))
    if registry_content is not None:
        _write_atomic(registry_path, registry_content.encode("utf-8"))
    return {"slug": plan.slug, "vlan_id": plan.vlan_id, "merge_request": None, "merged": False,
            "registered_locally": plan.new_row is not None, "ledger_rows_added": len(plan.ledger_rows)}


def paths_written(plan: Plan) -> Sequence[str]:
    out = [f"infra/projects/{plan.slug}/{p[len(TEMPLATE):]}" for p in sorted(plan.template)]
    if plan.ledger_rows:
        out.append(LEDGER)
    if plan.new_row is not None:
        out.append(REGISTRY)
    return out


# --- auto-install planning (consumer-local-mode LM-INS-01 to 11) ---------------------------------------------------------------------

FOUNDATION = "platform-foundation"


def present_nodes(graph: Mapping[str, Any], repo_root: Path, *, foundation_present: bool) -> set[str]:
    """The installed nodes, from the same evidence as the preflight: the completion marker its bootstrap writes as its last step
    (``<service>.installed.json`` beside the generated inventory); the prerequisites from the cluster (``foundation_present``: the API
    token is set and the shared VNet ``p20`` exists). A generated inventory without the marker is a partial install, not present."""
    import consumer_closure as cc

    out = {FOUNDATION} if foundation_present else set()
    for node_id, node in graph["nodes"].items():
        evidence = node.get("evidence") or {}
        if evidence.get("type") == "file" and (repo_root / cc.completion_marker(evidence["path"])).exists():
            out.add(node_id)
    return out


def _unfinished(graph: Mapping[str, Any], repo_root: Path) -> list[tuple[str, str, bool]]:
    """``(node, inventory path, started)`` for each generated inventory without its completion marker; ``started``: this clone's
    launcher started the install (its start marker exists)."""
    import consumer_closure as cc
    import service_adopt as sa

    out = []
    for node_id, node in graph["nodes"].items():
        evidence = node.get("evidence") or {}
        if (evidence.get("type") == "file" and (repo_root / evidence["path"]).exists()
                and not (repo_root / cc.completion_marker(evidence["path"])).exists()):
            out.append((node_id, evidence["path"], (repo_root / sa.started_marker(evidence["path"])).exists()))
    return out


def partial_nodes(graph: Mapping[str, Any], repo_root: Path) -> list[tuple[str, str]]:
    """The partly installed nodes: ``(node, inventory path)`` for each install this clone's launcher started (its start marker exists)
    that did not reach its completion marker. ``apply --install-missing`` runs the bootstrap again to finish it."""
    return [(n, inv) for n, inv, started in _unfinished(graph, repo_root) if started]


def legacy_nodes(graph: Mapping[str, Any], repo_root: Path) -> list[tuple[str, str]]:
    """The nodes installed by an earlier release (or by hand): a generated inventory, no completion marker, no start marker. Apply
    adopts them after their health checks (``service_adopt``); it never reinstalls them."""
    return [(n, inv) for n, inv, started in _unfinished(graph, repo_root) if not started]


def install_plan(effective: Mapping[str, Any], graph: Mapping[str, Any], *, environment: str, present: set[str],
                 root_ca_present: bool) -> list[str]:
    """The nodes to install, in the proven order (``install_order``), that are not present.

    Needed = the platform closure of the manifest (``consumer_closure.compute``) plus the ``local_auto_install`` nodes of the declared
    blocks (DNS and PKI for ``expose`` and ``sso``, the edge for ``sso``), each with its hard requirements. Pure.
    """
    import consumer_closure as cc

    nodes = graph["nodes"]
    needed = {r.node for r in cc.compute(effective, graph, environment=environment, root_ca_present=root_ca_present)}
    blocks = set(cc.declared_blocks(effective))

    seen: set[str] = set()

    def with_requirements(node_id: str) -> None:
        if node_id in seen:
            return
        seen.add(node_id)
        needed.add(node_id)
        for edge in nodes[node_id]["requires"]:
            if edge["strength"] == "hard" and "install" in nodes[edge["node"]]:
                with_requirements(edge["node"])

    for node_id, node in nodes.items():
        if blocks & set((node.get("local_auto_install") or {}).get("blocks", [])):
            with_requirements(node_id)
    order = list(graph.get("install_order") or [])
    unordered = sorted(n for n in needed if n not in order)
    if unordered:
        raise ValueError(f"install_order lacks {', '.join(unordered)}")
    return [n for n in order if n in needed and n not in present]
