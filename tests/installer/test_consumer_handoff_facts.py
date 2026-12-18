"""Run record to facts (consumer-handoff-artifact S12): HO-SVC-*, HO-STAT-*, HO-ERR-06, HO-STAT-07.

For each of the ten examples the run record is built from the example MANIFEST (through the real validator) and from the
values a run captures (ids, addresses, timestamps, probe results), taken from the facts fixtures. `assemble` must give the
fixture back. The fixtures were generated from the example handoffs, so this checks the derivation, not the examples. Offline.
"""
from __future__ import annotations
import copy
import json
import re
from pathlib import Path
import pytest
import consumer_handoff as ch
import consumer_handoff_facts as chf
import consumer_manifest as cm
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
FACTS = Path(__file__).resolve().parent / "fixtures" / "consumer-facts"
NAMES = sorted(p.name[: -len(".facts.json")] for p in FACTS.glob("*.facts.json"))


def fixture(name: str) -> dict:
    return json.loads((FACTS / f"{name}.facts.json").read_text(encoding="utf-8"))


def record_for(name: str) -> dict:
    """The run record a first run would produce, with the captures read from the fixture."""
    fx = fixture(name)
    result = cm.validate_text((EXAMPLES / f"{name}.yml").read_text(encoding="utf-8"), platform_domain=fx["platform_domain"])
    assert result.valid, [f.to_dict() for f in result.errors]
    blocks = fx["blocks"]
    cap: dict = {}
    if "database" in blocks:
        cap["db_host"] = blocks["database"]["data"]["endpoint"]["host"]
    if "sso" in blocks:
        sso = blocks["sso"]["data"]
        cap["sso_org_id"] = sso["org"]["id"]
        cap["sso_project_id"] = sso["project"]["id"]
        cap["sso_client_ids"] = {a["name"]: a["client_id"] for a in sso["applications"]}
    if "secrets" in blocks:
        sec = blocks["secrets"]["data"]
        cap["openbao_host"] = sec["endpoint"]["host"]
        issued = sec["credential"].get("secret_id")
        if issued:
            cap["secret_id_issued_at"], cap["secret_id_expires_at"] = issued["issued_at"], issued["expires_at"]
    if "object_storage" in blocks:
        cap["s3_host"] = blocks["object_storage"]["data"]["endpoints"]["internal"]["host"]
    record: dict = {"platform_index": 0,  # the run record always carries the index (AC-11); the fixtures are N = 0
                    "slug": fx["slug"], "vlan_id": fx["vlan_id"], "environment": fx["environment"], "platform_domain": fx["platform_domain"],
                    "manifest": fx["manifest"], "effective": result.effective, "captured": cap, "first_run": True,
                    "exit_code": fx["run"]["exit_code"], "platform": fx["platform"]}
    if "workload" in blocks:
        wl = blocks["workload"]["data"]
        cap.update(workload_hostname=wl["hostname"], workload_address=wl["address"], workload_vmid=wl["vmid"])
        record["ready"] = {"ready": wl["ready"], "ready_checks": wl["ready_checks"], "access": wl["access"]}
    if "expose" in blocks:
        ex = blocks["expose"]
        cap["ingress_host"] = ex["data"]["ingress"]["host"]
        wf = ex["waiting_for"]
        record["expose"] = {"registered": True, "pending": wf is not None, "probe_status": (wf or {}).get("observed", {}).get("http_status", 200),
                            "checked_at": (wf or {}).get("checked_at", "2026-01-01T00:00:00Z")}
    # Changes the roles report beyond the standard resources (a destructive role replacement, a login-policy update).
    extras = {}
    for section, block in blocks.items():
        if block["changes"] != _standard_changes(record, section):
            extras[section] = block["changes"]
    if extras:
        cap["changes"] = extras
    return record


def _standard_changes(record: dict, section: str):
    probe = copy.deepcopy(record)
    probe["captured"].pop("changes", None)
    return chf.assemble(probe)["blocks"][section]["changes"]


@pytest.mark.parametrize("name", NAMES)
def test_the_record_gives_the_fixture_back(name):
    got = chf.assemble(record_for(name))
    expected = fixture(name)
    for key in ("slug", "vlan_id", "environment", "platform_domain", "manifest", "platform"):
        assert got[key] == expected[key], key
    assert list(got["blocks"]) == list(expected["blocks"])
    for section, block in expected["blocks"].items():
        for key in ("attempted", "error", "waiting_for", "warnings", "notes", "data", "changes"):
            assert got["blocks"][section][key] == block[key], (section, key)


@pytest.mark.parametrize("name", NAMES)
def test_the_built_artefact_validates(name):
    doc = ch.build(chf.assemble(record_for(name)), "2026-01-01T00:00:00Z")
    assert ch.validate(doc) == []
    assert doc["result"]["status"] == "succeeded"


# --- failures, partial runs and the write entry ----------------------------------------------------------------------------


def failing_record(failed_step: str, phase: str = "bootstrap") -> dict:
    """full-acmefleet with the steps of the facts file: everything before `failed_step` done, it failed, the rest not attempted."""
    import consumer_apply_resources as car

    record = record_for("full-acmefleet")
    cat = car.load_catalogue()
    declared = ["database", "sso", "secrets", "object_storage", "workload", "expose"]
    steps = car.build_facts(cat, slug="dronefleet", vlan_id=100, declared=declared, recorded={}, failed_phase=None)["steps"]
    state = "done"
    out = []
    for step in steps:
        if step["id"] == failed_step:
            step = {**step, "state": "failed", "changed": False}
            state = "not_attempted"
        else:
            step = {**step, "state": state, "changed": state == "done"}
        out.append(step)
    record["facts"] = {"steps": out}
    record["exit_code"] = 5
    return record


def test_a_failed_step_fails_its_section_and_later_ones_are_not_attempted():  # HO-STAT-05, HO-STAT-07
    facts = chf.assemble(failing_record("workload_approle"))
    blocks = facts["blocks"]
    assert blocks["database"]["attempted"] is True and blocks["database"]["error"] is None and blocks["database"]["changes"]
    assert blocks["secrets"]["error"]["code"] == "secret_write_failed" and blocks["secrets"]["error"]["context"] == {"step": "workload_approle"}
    for later in ("object_storage", "workload", "expose"):
        assert blocks[later]["attempted"] is False and blocks[later]["blocked_by"] == "secrets"
    doc = ch.build(facts, "2026-01-01T00:00:00Z")
    assert ch.validate(doc) == []
    assert doc["result"]["status"] == "partial" and doc["result"]["exit_code"] == 5
    assert doc["services"]["object_storage"]["error"]["code"] == "not_attempted"
    assert doc["services"]["object_storage"]["error"]["context"] == {"blocked_by": "secrets"}


@pytest.mark.parametrize("step, code", [("credential_staging", "credential_stage_failed"), ("ready_checks", "guest_not_ready"),
                                        ("route_registration", "route_registration_failed"), ("db_infra", "provision_failed"),
                                        ("sso_org", "provision_failed")])
def test_each_failed_step_maps_to_its_error_code(step, code):  # HO-ERR-03
    facts = chf.assemble(failing_record(step))
    errors = [b["error"]["code"] for b in facts["blocks"].values() if b["error"]]
    assert errors == [code]
    assert ch.validate(ch.build(facts, "2026-01-01T00:00:00Z")) == []


def test_the_error_object_carries_the_retry_command_and_no_secret():  # HO-ERR-02, HO-SEC-01
    record = failing_record("db_infra")
    record["retry_command"] = "<apply-command> apply --manifest m --cluster-env c"
    err = chf.assemble(record)["blocks"]["database"]["error"]
    assert err["remedy"]["command"] == "<apply-command> apply --manifest m --cluster-env c" and err["retryable"] is True
    assert set(err["context"]) == {"step"}


def test_a_preflight_error_is_carried_by_one_section_and_the_rest_are_not_attempted():  # HO-ERR-06
    import yaml

    excerpt = yaml.safe_load((EXAMPLES / "missing-platform-service.errors.yml").read_text(encoding="utf-8"))["expected"]["handoff_excerpt"]
    record = record_for("full-acmefleet")
    record["preflight_error"] = {"section": "object_storage", "error": excerpt["services"]["object_storage"]["error"]}
    record["exit_code"] = 4
    doc = ch.build(chf.assemble(record), "2026-01-01T00:00:00Z")
    assert ch.validate(doc) == []
    assert doc["services"]["object_storage"]["error"]["code"] == "missing_platform_service"
    assert doc["services"]["database"]["error"]["code"] == "not_attempted"
    assert doc["result"]["status"] == "failed" and doc["result"]["exit_code"] == 4


def test_a_second_run_with_nothing_changed_is_reused_and_a_pending_expose_stays_pending():  # HO-STAT-04
    import consumer_apply_resources as car

    record = record_for("workload-expose")
    cat = car.load_catalogue()
    steps = car.build_facts(cat, slug="x", vlan_id=108, declared=["sso", "secrets", "workload", "expose"], recorded={}, failed_phase=None)["steps"]
    record["facts"] = {"steps": [{**s, "state": "done", "changed": False} for s in steps]}
    record["captured"].pop("changes", None)
    doc = ch.build(chf.assemble(record), "2026-01-02T00:00:00Z")
    assert ch.validate(doc) == []
    assert {k: v["status"] for k, v in doc["services"].items()} == {"sso": "reused", "secrets": "reused", "workload": "reused", "expose": "pending"}


def test_the_expose_probe_answering_gives_a_section_that_is_not_pending():  # HO-SVC-EXP-04
    record = record_for("workload-expose")
    record["expose"] = {"registered": True, "pending": False, "probe_status": 200, "checked_at": "2026-01-01T00:00:00Z"}
    doc = ch.build(chf.assemble(record), "2026-01-01T00:00:00Z")
    assert doc["services"]["expose"]["status"] == "created" and "waiting_for" not in doc["services"]["expose"]


def test_a_404_is_reported_as_no_router_or_path():  # HO-SVC-EXP-04
    record = record_for("workload-expose")
    record["expose"] = {"registered": True, "pending": True, "probe_status": 404, "checked_at": "2026-01-01T00:00:00Z"}
    wf = chf.assemble(record)["blocks"]["expose"]["waiting_for"]
    assert wf["observed"] == {"result": "no_router_or_path", "http_status": 404}


def test_write_builds_validates_writes_and_prints_the_banner_from_the_file(tmp_path, monkeypatch, capsys):  # HO-FILE-10
    import io

    out = tmp_path / "infra" / "projects" / "dronefleet" / "consumer-handoff.yml"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(record_for("full-acmefleet"))))
    assert chf.main(["write", "--stdin", "--out", str(out), "--generated-at", "2026-01-01T00:00:00Z"]) == 0
    banner = capsys.readouterr().out.splitlines()
    import yaml

    written = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert banner == ch.render_banner(written)
    assert ch.validate(written) == [] and oct(out.stat().st_mode & 0o777) == "0o644"


def test_write_refuses_a_record_that_the_schema_rejects_and_writes_nothing(tmp_path, monkeypatch, capsys):  # HO-TOP-06
    import io

    record = record_for("full-acmefleet")
    record["slug"] = "Bad Slug"
    out = tmp_path / "consumer-handoff.yml"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(record)))
    assert chf.main(["write", "--stdin", "--out", str(out), "--generated-at", "2026-01-01T00:00:00Z"]) == 1
    assert not out.exists() and "handoff_write_failed" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    assert chf.main(["write", "--stdin", "--out", str(out), "--generated-at", "2026-01-01T00:00:00Z"]) == 2


def test_the_record_holds_no_secret_value():  # HO-SEC-04
    text = json.dumps(record_for("full-acmefleet"))
    for forbidden in ('"client_secret": "', '"secret_id": "', "BEGIN ", "hvs."):
        assert forbidden not in text


# --- the platform section ---------------------------------------------------------------------------------------------------


def test_platform_view_reproduces_the_example_platform_section():  # HO-PLT-01 to 03
    for name in NAMES:
        fx = fixture(name)
        view = chf.platform_view(fx["platform_domain"], fx["environment"], {k: True for k in fx["platform"]}, False, platform_index=0)
        assert view == fx["platform"], name


def test_an_unanswering_service_is_unavailable_with_its_install_command_and_the_run_still_succeeds():  # AT-DEG06
    import consumer_closure as cc

    fx = fixture("minimal")
    view = chf.platform_view(fx["platform_domain"], "dev", {"pki": True, "reverse_proxy": True, "dns": False, "observability": None, "mail": True}, False,
                             cluster_env_file="cluster.dev.env", platform_index=0)
    assert view["dns"]["availability"] == "unavailable" and view["observability"]["availability"] == "unknown"
    graph = cc.load_graph()
    assert view["dns"]["remedy"]["command"] == cc.install_command(graph, "SVC-10", "cluster.dev.env", environment="dev")
    record = record_for("minimal")
    record["platform"] = view
    doc = ch.build(chf.assemble(record), "2026-01-01T00:00:00Z")
    assert ch.validate(doc) == [] and doc["result"]["status"] == "succeeded" and doc["result"]["exit_code"] == 0


def test_a_published_root_gives_platform_ca_trust():  # HO-PLT-03
    view = chf.platform_view("platform.example.test", "dev", {}, True, platform_index=0)
    assert view["pki"]["data"]["trust_mode"] == "platform_ca" and view["pki"]["data"]["ca_bundle"]["guest_path"].endswith("platform-root-ca.crt")
    assert view["reverse_proxy"]["data"]["tls"] == "platform_ca" and view["pki"]["notes"] == []


def test_the_record_may_carry_probes_instead_of_a_finished_platform_section():  # HO-PLT-04
    record = record_for("minimal")
    record.pop("platform")
    record["platform_probes"] = {k: True for k in ("pki", "reverse_proxy", "dns", "observability", "mail")}
    assert chf.assemble(record)["platform"] == fixture("minimal")["platform"]


def test_every_platform_node_named_in_the_endpoint_data_exists_in_the_graph():  # HT-130
    import consumer_closure as cc
    import yaml

    ep = yaml.safe_load(chf.ENDPOINTS_PATH.read_text(encoding="utf-8"))
    graph = cc.load_graph()
    for name in ("pki", "reverse_proxy", "dns", "observability", "mail"):
        assert ep[name]["node"] in graph["nodes"] and graph["nodes"][ep[name]["node"]]["install"]


def test_probes_are_bounded_read_only_tcp_connects_and_never_raise():  # HT-134, AP-DEG-05
    import consumer_handoff_facts as module

    calls = []

    def fake_connect(address, timeout):
        calls.append((address, timeout))
        if address[1] == 53:
            raise OSError("refused")

        class Conn:
            def close(self):
                pass

        return Conn()

    got = module.probe_platform("dev", False, timeout=2.5, connect=fake_connect, platform_index=0)
    assert got == {"pki": True, "reverse_proxy": True, "dns": False, "observability": True, "mail": True}
    assert all(t == 2.5 for _a, t in calls) and len(calls) == 4
    got = module.probe_platform("prod", False, connect=fake_connect, platform_index=0)
    assert got["pki"] is None and got["mail"] is None
    assert module.probe_platform("prod", True, connect=fake_connect, platform_index=0)["pki"] is True


def test_the_probes_command_prints_json(capsys, monkeypatch):
    import consumer_handoff_facts as module

    seen = {}
    monkeypatch.setattr(module, "probe_platform", lambda env, root, timeout, endpoints=None, *, platform_index: seen.update(index=platform_index) or {"pki": True, "dns": False})
    assert module.main(["probes", "--environment", "dev", "--timeout", "1", "--platform-index", "0"]) == 0
    assert json.loads(capsys.readouterr().out) == {"pki": True, "dns": False} and seen == {"index": 0}


def test_a_missing_capture_fails_that_section_instead_of_guessing():  # HO-ERR-04
    record = record_for("database-only")
    del record["captured"]["db_host"]
    doc = ch.build(chf.assemble(record), "2026-01-01T00:00:00Z")
    assert ch.validate(doc) == []
    assert doc["services"]["database"]["status"] == "failed" and doc["services"]["database"]["error"]["code"] == "provision_failed"
    assert "endpoint" not in doc["services"]["database"]


# --- The platform section names this platform's addresses (AC-11 of platform-address-plan: an N = 1 handoff named N = 0's) ---
def test_an_n1_handoff_names_no_10_0_address():
    record = record_for("full-acmefleet")
    record.pop("platform", None)
    record["platform_index"] = 1
    record["platform_probes"] = {k: True for k in ("pki", "reverse_proxy", "dns", "observability", "mail")}
    text = json.dumps(chf.assemble(record)["platform"])
    assert re.search(r"(?<![\d.])10\.0\.(?!0\.0/8)\d", text) is None, text
    assert "10.1.20.12" in text and "10.1.20.25" in text


def test_a_record_without_the_index_is_platform_index_missing():
    record = record_for("minimal")
    record.pop("platform", None)
    record.pop("platform_index")
    with pytest.raises(ch.HandoffWriteError) as exc:
        chf.assemble(record)
    assert exc.value.reason == "platform_index_missing" and "import platform_address" in exc.value.detail


def test_the_probes_command_has_no_default_index(capsys):
    assert chf.main(["probes", "--environment", "dev", "--timeout", "1"]) == 3
    assert capsys.readouterr().err.startswith("platform_index_missing:")
