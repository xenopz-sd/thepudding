"""Dependency closure tests (manifest-apply-entrypoint S5): AT-D01 to AT-D06, AT-D09, MT-94.

The graph is data (``consumer-dependency-graph.yaml``); the closure is pure. The Markdown appendix
``dependency-graph.md`` and the YAML must agree. Offline.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

import consumer_closure as cc
import consumer_manifest as cm

REPO = Path(__file__).resolve().parents[2]
APPENDIX = REPO / ".kiro" / "specs" / "manifest-apply-entrypoint" / "dependency-graph.md"
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
GRAPH = cc.load_graph()
ENVS = ("dev", "ci", "acc", "prod")


def effective(text: str) -> dict:
    result = cm.validate_text(text, platform_domain="platform.example.test")
    assert result.valid, [f.to_dict() for f in result.errors]
    return result.effective


def nodes(manifest, **kw) -> list[str]:
    return [r.node for r in cc.compute(manifest, GRAPH, **kw)]


# --- AT-D01: the graph file and its appendix ------------------------------------------------


def test_graph_validates_and_every_node_has_the_required_fields():
    assert GRAPH["schema_version"] == 1
    for node_id, node in GRAPH["nodes"].items():
        if node["kind"] in ("platform", "report_only"):
            assert node["evidence"] and node["probe"] and node["install"], node_id
        else:
            assert "install" not in node and "probe" not in node, node_id


def test_a_broken_graph_is_refused(tmp_path):
    broken = tmp_path / "g.yaml"
    data = yaml.safe_load(cc.GRAPH_PATH.read_text(encoding="utf-8"))
    data["nodes"]["SVC-03"]["requires"].append({"node": "SVC-99", "strength": "hard", "edge": "E99", "status": "V"})
    broken.write_text(yaml.safe_dump(data))
    with pytest.raises(cc.ClosureError, match="unknown node"):
        cc.load_graph(broken)
    data["nodes"]["SVC-03"]["extra"] = 1
    broken.write_text(yaml.safe_dump(data))
    with pytest.raises(cc.ClosureError, match="schema"):
        cc.load_graph(broken)


#: Appendix names to graph node ids.
ALIAS = {"foundation": "platform-foundation", "SVC-17/18": "SVC-17-18", "mail catcher": "mailcatcher",
         "SVC-01 (`shared-zitadel`)": "SVC-01"}


def _node_id(name: str) -> str:
    name = name.strip()
    return ALIAS.get(name, name)


def _appendix_edges() -> dict[str, dict]:
    text = APPENDIX.read_text(encoding="utf-8").split("## Edges and evidence", 1)[1].split("## Manifest blocks to nodes", 1)[0]
    edges: dict[str, dict] = {}
    for row in text.splitlines():
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        if len(cells) != 6 or not re.fullmatch(r"E\d+", cells[0]):
            continue
        source, targets = (part.strip() for part in cells[1].split("→"))
        edges[cells[0]] = {
            "from": _node_id(source), "to": [_node_id(t) for t in targets.split(",")],
            "strength": cells[2].split(",")[0].strip().strip("*"), "status": cells[5].replace("**", ""),
        }
    return edges


def test_yaml_and_appendix_agree_on_every_edge():
    appendix = _appendix_edges()
    assert len(appendix) == 27  # non-vacuity
    in_yaml: dict[str, list[tuple[str, str, str, str]]] = {}
    for node_id, node in GRAPH["nodes"].items():
        for edge in node["requires"]:
            in_yaml.setdefault(edge["edge"], []).append((node_id, edge["node"], edge["strength"], edge["status"].replace("**", "")))
    outside = {e["edge"]: e for e in GRAPH["outside_graph"]}
    assert set(appendix) == set(in_yaml) | set(outside)
    for edge_id, rows in in_yaml.items():
        wanted = appendix[edge_id]
        assert {r[0] for r in rows} == {wanted["from"]}, edge_id
        assert sorted(r[1] for r in rows) == sorted(wanted["to"]), edge_id
        assert all(r[3] == wanted["status"] for r in rows), (edge_id, rows, wanted["status"])
        strength = wanted["strength"]
        assert all(r[2] == ("hard" if strength in ("hard", "internal") else "conditional") for r in rows), (edge_id, strength)
    assert {"E26", "E27"} == set(outside)


def test_an_unverified_edge_condition_is_never_followed():
    """An edge whose own condition is unverified (U) is recorded with on_in: [] so apply cannot fail on a guess."""
    for node in GRAPH["nodes"].values():
        for edge in node["requires"]:
            if edge["status"].startswith("V (assert), U"):
                assert edge["strength"] == "conditional" and edge["on_in"] == []


# --- AT-D02, AT-D03: the closure ------------------------------------------------------------


def test_closure_for_each_block_and_all_blocks():  # AT-D02
    for text, expected in [
        ("schema_version: 2\nslug: a\ndatabase: {}\n", ["platform-foundation", "SVC-07"]),
        ("schema_version: 2\nslug: a\nsecrets: {}\n", ["platform-foundation", "SVC-07"]),  # SVC-07 needs the foundation (E1)
        ("schema_version: 2\nslug: a\nworkload: {enabled: true}\nsecrets: {}\n", ["platform-foundation", "SVC-07"]),
        ("schema_version: 2\nslug: a\nworkload: {enabled: false}\n", []),
        ("schema_version: 2\nslug: a\n", []),
    ]:
        assert nodes(effective(text), environment="prod") == expected, text
    full = effective((EXAMPLES / "full-dronefleet.yml").read_text(encoding="utf-8"))
    order = nodes(full, environment="prod")
    assert set(order) == {"platform-foundation", "SVC-07", "SVC-09", "SVC-06", "SVC-03"}
    assert len(order) == len(set(order))  # each once
    for req in cc.compute(full, GRAPH, environment="prod"):  # dependencies come first
        for edge in GRAPH["nodes"][req.node]["requires"]:
            if edge["node"] in order and cc._edge_active(edge, "prod", False):
                assert order.index(edge["node"]) < order.index(req.node)


def test_a_transitive_dependency_is_its_own_requirement():  # AT-D02
    manifest = effective((EXAMPLES / "missing-platform-service.yml").read_text(encoding="utf-8"))
    required = {r.node: r for r in cc.compute(manifest, GRAPH, environment="dev")}
    assert set(required) == {"platform-foundation", "SVC-03", "SVC-07", "SVC-09"}
    assert required["SVC-03"].required_by == {"object_storage": "object_storage"}
    assert required["SVC-07"].required_by["object_storage"] == "object_storage"  # the block needs it itself
    assert required["SVC-09"].required_by == {"object_storage": "SVC-03"}  # reached through SVC-03
    assert required["platform-foundation"].required_by["object_storage"] in ("SVC-03", "SVC-07")  # reached through a service


def test_a_service_needed_by_two_blocks_is_reported_on_each():  # AT-D02
    manifest = effective("schema_version: 2\nslug: a\ndatabase: {}\nsecrets: {}\n")
    (seven,) = [r for r in cc.compute(manifest, GRAPH) if r.node == "SVC-07"]
    assert seven.blocks == ("database", "secrets")
    classification = cc.classify([], cc.compute(manifest, GRAPH))
    errors = cc.errors_by_block(GRAPH, cc.compute(manifest, GRAPH), classification, "cluster.dev.env")
    assert {b for b, errs in errors.items() if any(e["context"]["service"] == "SVC-07" for e in errs)} == {"database", "secrets"}


def test_conditional_edges_follow_the_posture():
    spa = effective("schema_version: 2\nslug: a\nsso:\n  app_registrations: [{name: w, app_type: api}]\n")
    assert nodes(spa, environment="dev") == ["platform-foundation", "SVC-07", "SVC-06"]  # dev: the mock edge, no Traefik
    assert nodes(spa, environment="prod") == ["platform-foundation", "SVC-07", "SVC-09", "SVC-06"]
    storage = effective("schema_version: 2\nslug: a\nobject_storage: {buckets: [data]}\n")
    assert "SVC-09" in nodes(storage, environment="dev")
    # E16 turns on once the root CA exists on the control node.
    expose = effective("schema_version: 2\nslug: a\nsecrets: {}\nworkload: {enabled: true}\nexpose: {enabled: true}\n")
    assert nodes(expose, environment="dev") == ["platform-foundation", "SVC-07", "SVC-09"]
    assert nodes(expose, environment="dev", root_ca_present=True) == ["platform-foundation", "SVC-07", "SVC-09"]
    website = effective("schema_version: 2\nslug: a\nobject_storage: {buckets: [d], website: [d]}\n")
    assert "SVC-09" in nodes(website, environment="dev")


def test_the_website_sub_block_and_expose_need_the_proxy():
    assert "SVC-09" in nodes(effective("schema_version: 2\nslug: a\nobject_storage: {buckets: [d], website: [d]}\n"), environment="prod")
    assert nodes(effective("schema_version: 2\nslug: a\nobject_storage: {buckets: [d]}\n"), environment="acc")[-1] == "SVC-03"


def test_a_cycle_among_followed_edges_is_refused():
    import copy

    graph = copy.deepcopy(GRAPH)
    graph["nodes"]["SVC-07"]["requires"].append({"node": "SVC-03", "strength": "hard", "edge": "E98", "status": "V"})
    manifest = effective("schema_version: 2\nslug: a\nobject_storage: {buckets: [d]}\n")
    with pytest.raises(cc.ClosureError, match="cycle"):
        cc.compute(manifest, graph)


_blocks = st.lists(st.sampled_from(["database", "secrets", "sso", "object_storage", "workload", "expose", "website"]), unique=True)


@settings(max_examples=120, deadline=None)
@given(chosen=_blocks, environment=st.sampled_from(ENVS), root=st.booleans())
def test_internal_and_report_only_nodes_never_appear(chosen, environment, root):  # AT-D03
    manifest: dict = {"slug": "a"}
    for block in chosen:
        if block == "database":
            manifest["database"] = {}
        elif block == "secrets":
            manifest["secrets"] = {}
        elif block == "sso":
            manifest["sso"] = {"app_registrations": []}
        elif block == "object_storage":
            manifest["object_storage"] = {"buckets": ["d"]}
        elif block == "website":
            manifest["object_storage"] = {"buckets": ["d"], "website": ["d"]}
        else:
            manifest[block] = {"enabled": True}
    required = cc.compute(manifest, GRAPH, environment=environment, root_ca_present=root)
    for req in required:
        assert GRAPH["nodes"][req.node]["kind"] == "platform"
    names = [r.node for r in required]
    assert len(names) == len(set(names))
    for position, name in enumerate(names):  # dependencies first
        for edge in GRAPH["nodes"][name]["requires"]:
            if edge["node"] in names and cc._edge_active(edge, environment, root):
                assert names.index(edge["node"]) < position


# --- AT-D04: missing versus unreachable -----------------------------------------------------------


def test_missing_versus_unreachable_classification():
    manifest = effective((EXAMPLES / "missing-platform-service.yml").read_text(encoding="utf-8"))
    required = cc.compute(manifest, GRAPH, environment="dev")
    ok = {"evidence": True, "probe": True}
    results = [{"node": r.node, **ok} for r in required]
    assert cc.classify(results, required).outcome == "ok"
    results[-1] = {"node": "SVC-03", "evidence": False, "probe": None}
    assert cc.classify(results, required).missing == ("SVC-03",)
    results = [{"node": r.node, **ok} for r in required]
    results[0] = {"node": results[0]["node"], "evidence": True, "probe": False}
    unreachable = cc.classify(results, required)
    assert unreachable.outcome == "unreachable" and unreachable.unreachable == (required[0].node,)
    # Missing wins over unreachable, and a service with no result at all is missing (fail closed).
    both = cc.classify([{"node": "SVC-07", "evidence": True, "probe": False}], required)
    assert both.outcome == "missing" and "SVC-07" not in both.missing and "SVC-03" in both.missing
    errors = cc.errors_by_block(GRAPH, required, both, "cluster.dev.env", environment="dev")
    assert {e["code"] for errs in errors.values() for e in errs} == {"missing_platform_service"}
    only = cc.classify([{"node": r.node, **ok} for r in required[:-1]] + [{"node": "SVC-03", "evidence": True, "probe": False}], required)
    errs = cc.errors_by_block(GRAPH, required, only, "cluster.dev.env", environment="dev")
    (err,) = errs["object_storage"]
    assert err["code"] == "platform_service_unreachable" and err["retryable"] is True and err["remedy"]["kind"] == "retry"


# --- AT-D05: the example ----------------------------------------------------------------------------


def test_missing_platform_service_example():
    expected = yaml.safe_load((EXAMPLES / "missing-platform-service.errors.yml").read_text(encoding="utf-8"))["expected"]
    manifest = effective((EXAMPLES / "missing-platform-service.yml").read_text(encoding="utf-8"))
    required = cc.compute(manifest, GRAPH, environment="dev")
    assert {r.node for r in required} == set(expected["closure"]["required"])
    results = [{"node": r.node, "evidence": r.node != "SVC-03", "probe": True} for r in required]
    classification = cc.classify(results, required)
    errors = cc.errors_by_block(GRAPH, required, classification, "cluster.dev.env", environment="dev")
    (error,) = errors["object_storage"]
    wanted = expected["handoff_excerpt"]["services"]["object_storage"]["error"]
    assert error["code"] == wanted["code"] == "missing_platform_service"
    assert error["context"] == wanted["context"]
    assert error["remedy"]["kind"] == "install"
    command = " ".join(wanted["remedy"]["command"].split())
    assert error["remedy"]["command"] == command
    assert expected["closure"]["missing"][0]["service"] == "SVC-03" and error["retryable"] is False
    assert set(errors) == {"object_storage"}  # nothing else is declared, so nothing else is reported


# --- AT-D06: install commands and evidence equal the playbook headers --------------------------------


def test_seed_commands_equal_the_playbook_headers():
    for node_id, node in GRAPH["nodes"].items():
        if "install" not in node:
            continue
        playbook = REPO / "ansible" / "playbooks" / node["install"]["playbook"]
        assert playbook.is_file(), node_id
        header = playbook.read_text(encoding="utf-8")
        assert f"ansible/playbooks/{node['install']['playbook']}" in header, node_id
        assert "ansible/inventory/localhost.yml" in header, node_id
        assert "cluster_env_file=" in header, node_id
        command = cc.install_command(GRAPH, node_id, "cluster.dev.env", environment="prod")
        assert command.startswith(GRAPH["command_prefix"]) and "-e cluster_env_file=cluster.dev.env" in command
    for node_id, node in GRAPH["nodes"].items():
        if node.get("evidence", {}).get("type") == "file":
            assert node["evidence"]["path"].endswith(".generated.yml")


def test_install_commands_by_environment():
    prefix = GRAPH["command_prefix"]
    env = "-e cluster_env_file=cluster.dev.env"
    cmd = lambda n, **kw: cc.install_command(GRAPH, n, "cluster.dev.env", **kw)  # noqa: E731
    assert cmd("platform-foundation") == f"{prefix} ansible/playbooks/platform-bootstrap.yml {env} -e bootstrap_scope=host,api -e bootstrap_pve_identity=true"
    assert cmd("SVC-07") == f"{prefix} ansible/playbooks/svc-07-bootstrap.yml {env}"
    assert cmd("SVC-09", environment="dev") == f"{prefix} ansible/playbooks/svc-09-bootstrap.yml {env} -e traefik_dashboard_auth_disabled=true -e traefik_tls_self_signed=true"
    assert cmd("SVC-09", environment="dev", root_ca_present=True).endswith("-e traefik_dashboard_auth_disabled=true")
    assert cmd("SVC-09", environment="prod").endswith("-e traefik_dashboard_forward_auth_address=<address>")
    assert cmd("SVC-06", environment="prod").endswith("-e svc06_zitadel_vmid=1103")
    assert cmd("SVC-06", environment="dev").endswith("-e svc06_zitadel_vmid=1103 -e zitadel_tls_self_signed=true -e zitadel_mock_edge_network=true")
    assert cmd("SVC-17-18", environment="dev").endswith("-e obs_tls_self_signed=true")
    assert cmd("SVC-17-18", environment="dev", root_ca_present=True).endswith("svc-17-18-bootstrap.yml " + env)
    with pytest.raises(cc.ClosureError):
        cc.install_command(GRAPH, "SVC-01", "cluster.dev.env")


def test_install_table_of_the_appendix_equals_the_yaml():
    text = APPENDIX.read_text(encoding="utf-8").split("## Install command per platform service", 1)[1].split("## Installed evidence", 1)[0]
    ids = {"platform foundation": "platform-foundation", "SVC-17/18": "SVC-17-18", "mail catcher": "mailcatcher"}
    seen = 0
    for row in text.splitlines():
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        if len(cells) != 6 or cells[0] in ("Node", "---") or cells[0].startswith("---") or cells[1].startswith("not a platform"):
            continue
        node_id = ids.get(cells[0], cells[0])
        node = GRAPH["nodes"][node_id]
        assert f"`{node['install']['playbook']}`" == cells[1], node_id
        rendered = re.sub(r"`-e [^`]*` only when[^.]*\(not rendered\)", "", cells[2])  # a flag the command never carries
        tokens = set(re.findall(r"-e ([A-Za-z0-9_]+=[A-Za-z0-9_.,<>-]+)", rendered))
        assert tokens == {e["value"] for e in node["install"]["extra_vars"]}, (node_id, tokens)
        seen += 1
    assert seen == 9


def test_unverified_appendix_items_stay_marked():
    text = APPENDIX.read_text(encoding="utf-8")
    for needle in ("**U (that SVC-06 must be installed)**",):
        assert needle in text
    # The YAML keeps the same marker, so an unverified edge cannot become verified silently.
    flagged = [e for n in GRAPH["nodes"].values() for e in n["requires"] if "U" in re.findall(r"\bU\b", e["status"])]
    assert len(flagged) == 5  # E14, E15, E17, E22, E24


# --- AT-D09: no auto-install, MT-94: every block has a node --------------------------------------------


def test_the_closure_module_cannot_install_anything():  # AT-D09 (the launcher part arrives with S13)
    source = (REPO / "scripts" / "installer" / "consumer_closure.py").read_text(encoding="utf-8")
    for forbidden in ("subprocess", "os.system", "ansible-playbook -i", "Popen"):
        assert forbidden not in source.replace(GRAPH["command_prefix"], "")


def test_every_block_has_an_onboarder_and_a_graph_node():  # MT-94
    blocks = set(cm.CONSUMABLE_SERVICE_KEYS)
    graph_blocks = {entry["block"].split(".")[0] for node in GRAPH["nodes"].values() for entry in node["blocks"]}
    # workload and expose are blocks without an onboarder of their own that needs a service beyond the foundation and the proxy.
    assert blocks == graph_blocks
    bootstrap = (REPO / "ansible" / "roles" / "consumer_bootstrap" / "tasks" / "main.yml").read_text(encoding="utf-8")
    provision = (REPO / "ansible" / "roles" / "consumer_provision" / "tasks" / "main.yml").read_text(encoding="utf-8")
    playbook = (REPO / "ansible" / "playbooks" / "project-consumer-bootstrap.yml").read_text(encoding="utf-8")
    composed = bootstrap + provision + playbook
    for block in blocks:
        assert f"consumer_manifest.{block}" in composed, f"{block} is in the schema but no orchestrator role composes it"
