#!/usr/bin/env python3
"""Dependency closure over the platform services a manifest needs (manifest-apply-entrypoint AP-DEP).

Pure and stdlib-plus-PyYAML. The data is ``consumer-dependency-graph.yaml``; this module has no
service name, playbook or command of its own, so an install command exists in one place only
(AP-DEP-05, HO-ERR-02).

* :func:`compute` walks from the blocks a manifest declares through the graph and returns the
  platform services it needs, dependencies first.
* :func:`classify` turns the probe results (collected by Ansible) into ``missing`` and
  ``unreachable`` services. Missing wins: a service that is not installed is reported as such.
* :func:`install_command` renders the one install command of a service.
* :func:`errors_by_block` builds the HO-ERR-01 error objects, one per service on each block that
  needs it.

Internal nodes (the per-project database guest, the network slice) never appear in a closure, and
report-only nodes (DNS, PKI, observability, the mail catcher) are never a dependency (AP-DEP-03,
AP-DEG-05). Conditional edges are followed only when their condition is on in the posture of the
install command, which is the environment (choice A of the dependency appendix).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Sequence

__all__ = [
    "GRAPH_PATH",
    "GRAPH_SCHEMA_PATH",
    "ClosureError",
    "Required",
    "Classification",
    "load_graph",
    "compute",
    "classify",
    "install_command",
    "errors_by_block",
    "declared_blocks",
    "main",
]

_DIR = Path(__file__).resolve().parent
GRAPH_PATH = _DIR / "consumer-dependency-graph.yaml"
GRAPH_SCHEMA_PATH = _DIR / "consumer-dependency-graph.schema.json"

ENV_FILE_PLACEHOLDER = "<cluster-env-file>"


class ClosureError(Exception):
    """The graph is inconsistent (an unknown node, or a cycle among the edges that are followed)."""


class Required(NamedTuple):
    """One platform service a manifest needs.

    ``blocks`` are the manifest blocks that need it, directly or through another service.
    ``required_by`` maps each of those blocks to the immediate requirer: the block itself, or the
    service that needs this one (AP-DEP-02, "required_by naming the requiring node or block").
    """

    node: str
    blocks: tuple[str, ...]
    required_by: Mapping[str, str]


class Classification(NamedTuple):
    """The result of :func:`classify`. ``missing`` is in install order."""

    missing: tuple[str, ...]
    unreachable: tuple[str, ...]

    @property
    def outcome(self) -> str:
        return "missing" if self.missing else "unreachable" if self.unreachable else "ok"


def load_graph(path: str | Path = GRAPH_PATH) -> dict[str, Any]:
    """Read and schema-check the graph. Raises :class:`ClosureError` when it is not valid."""
    import yaml
    from jsonschema import Draft202012Validator

    graph = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    schema = json.loads(GRAPH_SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(graph), key=lambda e: list(map(str, e.absolute_path)))
    if errors:
        where = "/" + "/".join(str(p) for p in errors[0].absolute_path)
        raise ClosureError(f"the dependency graph breaks its schema ({errors[0].validator} at {where})")
    for node_id, node in graph["nodes"].items():
        for edge in node["requires"]:
            if edge["node"] not in graph["nodes"]:
                raise ClosureError(f"{node_id} requires unknown node {edge['node']!r}")
    return graph


def declared_blocks(manifest: Mapping[str, Any]) -> list[str]:
    """The graph blocks a (effective) manifest declares.

    ``workload`` and ``expose`` count only when ``enabled`` is true: a disabled block asks for nothing.
    ``object_storage.website`` counts when the list is not empty.
    """
    blocks: list[str] = []
    for name in ("database", "secrets", "sso", "object_storage"):
        if name in manifest:
            blocks.append(name)
    for name in ("workload", "expose"):
        block = manifest.get(name)
        if isinstance(block, Mapping) and block.get("enabled") is True:
            blocks.append(name)
    storage = manifest.get("object_storage")
    if isinstance(storage, Mapping) and storage.get("website"):
        blocks.append("object_storage.website")
    return blocks


def _edge_active(edge: Mapping[str, Any], environment: str, root_ca_present: bool) -> bool:
    if edge["strength"] == "hard":
        return True
    if environment not in edge.get("on_in", []):
        return False
    return edge.get("when") != "root_ca_present" or root_ca_present


def compute(
    manifest: Mapping[str, Any],
    graph: Mapping[str, Any],
    *,
    environment: str = "prod",
    root_ca_present: bool = False,
    skip: Sequence[str] = (),
) -> list[Required]:
    """The platform services ``manifest`` needs, dependencies first, each once.

    Pure: no probe, no file. ``manifest`` is the effective manifest. ``skip`` names services the
    caller knows are not needed in this run (for example OpenBao when it is not wired, a dev or
    offline run); a skipped service and the edges out of it are not followed. Raises
    :class:`ClosureError` on a cycle among followed edges.
    """
    nodes = graph["nodes"]
    required_by: dict[str, dict[str, str]] = {}
    order: list[str] = []
    state: dict[str, int] = {}  # 1 on the stack, 2 done

    def visit(node_id: str, block: str, requirer: str, stack: tuple[str, ...]) -> None:
        node = nodes[node_id]
        if node["kind"] != "platform" or node_id in skip:
            return  # internal: resolved silently; report_only: never a dependency; skipped by the caller
        required_by.setdefault(node_id, {}).setdefault(block, requirer)
        if state.get(node_id) == 2:
            for edge in node["requires"]:  # the block still reaches the service's own needs
                if _edge_active(edge, environment, root_ca_present):
                    visit(edge["node"], block, node_id, stack)
            return
        if state.get(node_id) == 1:
            raise ClosureError("dependency cycle: " + " -> ".join((*stack, node_id)))
        state[node_id] = 1
        for edge in node["requires"]:
            if _edge_active(edge, environment, root_ca_present):
                visit(edge["node"], block, node_id, (*stack, node_id))
        state[node_id] = 2
        order.append(node_id)

    for block in declared_blocks(manifest):
        for node_id, node in nodes.items():
            for entry in node["blocks"]:
                if entry["block"] == block and _edge_active(entry, environment, root_ca_present):
                    visit(node_id, block, block, ())
    return [
        Required(
            node_id,
            tuple(sorted(required_by[node_id])),
            {b: required_by[node_id][b] for b in sorted(required_by[node_id])},
        )
        for node_id in order
    ]


def classify(results: Sequence[Mapping[str, Any]], required: Sequence[Required]) -> Classification:
    """Sort probe results into missing and unreachable services.

    Each result is ``{"node": id, "evidence": bool, "probe": bool | None}``. A service whose
    evidence is absent is **missing**; one whose evidence is present and whose probe failed is
    **unreachable**; a service with no result is treated as missing (fail closed). Both lists keep
    the install order of ``required``.
    """
    by_node = {r["node"]: r for r in results}
    missing: list[str] = []
    unreachable: list[str] = []
    for req in required:
        result = by_node.get(req.node)
        if result is None or not result.get("evidence"):
            missing.append(req.node)
        elif result.get("probe") is False:
            unreachable.append(req.node)
    return Classification(tuple(missing), tuple(unreachable))


def install_command(
    graph: Mapping[str, Any],
    node_id: str,
    cluster_env_file: str = ENV_FILE_PLACEHOLDER,
    *,
    environment: str = "prod",
    root_ca_present: bool = False,
    present: Sequence[str] = (),
) -> str:
    """The exact install command of a service, with the cluster env path substituted (AP-DEP-05).

    ``present`` names the installed nodes: a variable marked ``unless_present: <node>`` (a stand-in for that node) is left out when
    the node is installed (consumer-local-mode LM-INS-11). The default (nothing known) keeps every stand-in, as before.
    """
    node = graph["nodes"][node_id]
    install = node.get("install")
    if install is None:
        raise ClosureError(f"{node_id} has no install command (it is an internal node)")
    parts = [graph["command_prefix"], f"ansible/playbooks/{install['playbook']}", f"-e cluster_env_file={cluster_env_file}"]
    for extra in install["extra_vars"]:
        if environment not in extra.get("environments", [environment]):
            continue
        when = extra.get("when")
        if (when == "root_ca_present" and not root_ca_present) or (when == "root_ca_absent" and root_ca_present):
            continue
        if extra.get("unless_present") in present:
            continue
        parts.append(f"-e {extra['value']}")
    return " ".join(parts)


def completion_marker(evidence_path: str) -> str:
    """The completion marker beside a generated inventory (the ``install_marker`` role): ``<service>.installed.json``. Only the marker
    means the install finished; the inventory alone means it started."""
    if not evidence_path.endswith(".generated.yml"):
        raise ClosureError(f"{evidence_path} is not a generated inventory path")
    return evidence_path[: -len(".generated.yml")] + ".installed.json"


def _check_text(node: Mapping[str, Any]) -> str:
    """What was probed, worded for the failure: the completion marker is absent."""
    evidence = node["evidence"]
    if evidence["type"] == "file":
        return f"completion marker {completion_marker(evidence['path'])} is absent - the install did not finish"
    return f"{evidence['check']}: not found"


def errors_by_block(
    graph: Mapping[str, Any],
    required: Sequence[Required],
    classification: Classification,
    cluster_env_file: str,
    *,
    environment: str = "prod",
    root_ca_present: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """HO-ERR-01 error objects keyed by the manifest block that needs the service.

    A service needed by two blocks is reported on each (HO-ERR-06). Missing services come first, in
    install order, so an agent can run the commands in sequence. An unreachable service is reported
    only when nothing is missing (missing wins).
    """
    out: dict[str, list[dict[str, Any]]] = {}
    by_node = {r.node: r for r in required}
    if classification.missing:
        for node_id in classification.missing:
            node = graph["nodes"][node_id]
            command = install_command(
                graph, node_id, cluster_env_file, environment=environment, root_ca_present=root_ca_present
            )
            for block, requirer in by_node[node_id].required_by.items():
                out.setdefault(block, []).append(
                    {
                        "code": "missing_platform_service",
                        "message": f"{node['title']} is not installed and the {block} block needs it.",
                        "retryable": False,
                        "remedy": {
                            "kind": "install",
                            "command": command,
                            "description": f"Install {node['title']} only through its own bootstrap playbook, then run apply again.",
                        },
                        "context": {"service": node_id, "required_by": requirer, "check": _check_text(node)},
                    }
                )
        return out
    for node_id in classification.unreachable:
        node = graph["nodes"][node_id]
        for block in by_node[node_id].required_by:
            out.setdefault(block, []).append(
                {
                    "code": "platform_service_unreachable",
                    "message": f"{node['title']} is installed but did not answer.",
                    "retryable": True,
                    "remedy": {
                        "kind": "retry",
                        "command": None,
                        "description": f"Check that {node['title']} is running, then run apply again.",
                    },
                    "context": {"service": node_id, "check": node["probe"]["id"]},
                }
            )
    return out


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="consumer_closure.py",
        description="Compute and classify the platform services a manifest needs. Pure: reads JSON on stdin, writes JSON on stdout.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    compute_p = sub.add_parser("compute", help="stdin: the effective manifest. stdout: the required services, dependencies first.")
    compute_p.add_argument("--environment", default="prod", choices=("dev", "ci", "acc", "prod"))
    compute_p.add_argument("--root-ca-present", action="store_true")
    compute_p.add_argument("--skip", action="append", default=[], metavar="NODE", help="a service this run does not need")
    classify_p = sub.add_parser(
        "classify",
        help="stdin: the output of compute. stdout: the outcome and the errors per block. A service with no "
        "--evidence is missing; with --probe-failed it is unreachable; with neither probe flag it was not probed.",
    )
    classify_p.add_argument("--evidence", action="append", default=[], metavar="NODE", help="installation evidence found")
    classify_p.add_argument("--probe-ok", action="append", default=[], metavar="NODE")
    classify_p.add_argument("--probe-failed", action="append", default=[], metavar="NODE")
    classify_p.add_argument("--cluster-env-file", required=True)
    classify_p.add_argument("--environment", default="prod", choices=("dev", "ci", "acc", "prod"))
    classify_p.add_argument("--root-ca-present", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI used by ``consumer_preflight``. Exit 0 with a JSON document; 2 on bad input."""
    args = _build_parser().parse_args(argv)
    try:
        graph = load_graph()
        document = json.load(sys.stdin)
        if args.command == "compute":
            required = compute(document, graph, environment=args.environment,
                               root_ca_present=args.root_ca_present, skip=args.skip)
            out: Any = [
                {
                    "node": r.node,
                    "blocks": list(r.blocks),
                    "required_by": dict(r.required_by),
                    "evidence": graph["nodes"][r.node]["evidence"],
                    "probe": graph["nodes"][r.node]["probe"],
                }
                for r in required
            ]
        else:
            required = [Required(r["node"], tuple(r["blocks"]), r["required_by"]) for r in document]
            results = [
                {
                    "node": r.node,
                    "evidence": r.node in args.evidence,
                    "probe": True if r.node in args.probe_ok else False if r.node in args.probe_failed else None,
                }
                for r in required
            ]
            classification = classify(results, required)
            out = {
                "outcome": classification.outcome,
                "missing": list(classification.missing),
                "unreachable": list(classification.unreachable),
                "errors_by_block": errors_by_block(
                    graph, required, classification, args.cluster_env_file,
                    environment=args.environment, root_ca_present=args.root_ca_present,
                ),
            }
    except (ClosureError, ValueError, KeyError, TypeError) as exc:
        print(f"consumer_closure: {exc}", file=sys.stderr)
        return 2
    json.dump(out, sys.stdout, sort_keys=True, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
