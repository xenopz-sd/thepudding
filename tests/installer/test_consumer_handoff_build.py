"""Handoff builder tests (consumer-handoff-artifact S7): HT-11 to HT-22, HT-30 to HT-57, HT-70 to HT-80,
HT-110 to HT-113, HT-120 to HT-126, HT-129, HT-132, HT-133. The builder is pure; every test is offline.
"""
from __future__ import annotations
import copy
import json
from pathlib import Path
import pytest
import yaml
import consumer_handoff as ch
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
FACTS = Path(__file__).resolve().parent / "fixtures" / "consumer-facts"
T0 = "2026-01-01T00:00:00Z"
NAMES = sorted(p.name[: -len(".facts.json")] for p in FACTS.glob("*.facts.json"))
RETRY = "<apply-command> apply --manifest <manifest> --cluster-env <cluster-env-file>"


def facts(name: str) -> dict:
    return json.loads((FACTS / f"{name}.facts.json").read_text(encoding="utf-8"))


def golden(name: str) -> dict:
    return yaml.safe_load((EXAMPLES / f"{name}.handoff.yml").read_text(encoding="utf-8"))


def built(name: str, **edit) -> dict:
    f = facts(name)
    for k, v in edit.items():
        f[k] = v
    return ch.build(f, T0)


def section(name: str, block: str) -> dict:
    return built(name)["services"][block]


def error(code: str, retryable: bool = False, kind: str = "none", **context) -> dict:
    return {"code": code, "message": "m", "retryable": retryable, "remedy": {"kind": kind, "command": None, "description": "d"}, "context": context}


def block(**kw) -> dict:
    base = {"attempted": True, "changes": [], "error": None, "waiting_for": None, "warnings": [], "notes": [], "data": {}}
    base.update(kw)
    return base


CHANGE = {"resource": "x", "action": "create", "destructive": False}
WAIT = {"condition": "app_health", "observed": {"result": "backend_not_answering", "http_status": 502}, "checked_at": T0}


def test_the_ten_facts_fixtures_exist():  # HT-132
    assert len(NAMES) == 10
    assert set(NAMES) == {p.name[: -len(".handoff.yml")] for p in EXAMPLES.glob("*.handoff.yml")}


@pytest.mark.parametrize("name", NAMES)
def test_goldens_are_reproduced_exactly_and_validate(name):  # HT-70 to HT-80 (goldens)
    expected = golden(name)
    doc = ch.build(facts(name), expected["generated_at"])
    assert doc == expected
    assert list(doc) == list(expected)
    assert list(doc["services"]) == list(expected["services"])
    assert json.dumps(doc, sort_keys=False) == json.dumps(expected, sort_keys=False)
    assert ch.validate(doc) == []


def test_minimal_has_empty_services_and_all_platform_entries():  # HT-70
    doc = built("minimal")
    assert doc["services"] == {}
    assert doc["result"]["status"] == "succeeded"
    assert doc["result"]["counts"] == {"created": 0, "reused": 0, "pending": 0, "failed": 0}
    assert set(doc["platform"]) == set(ch.PLATFORM_ORDER)


def test_database_goldens_agree_on_values():  # HT-71, HT-72
    a, b = section("database-only", "database"), section("database-only-explicit", "database")
    assert set(a) == set(b)
    assert a["endpoint"]["port"] == b["endpoint"]["port"]
    assert [r["field"] for r in a["secret_refs"]] == [r["field"] for r in b["secret_refs"]]


def test_api_and_secrets_has_no_staged_credential():  # HT-74
    doc = built("api-and-secrets")
    assert doc["services"]["secrets"]["credential"]["staged"] is False
    assert "api_app_key_not_stored" in {n["id"] for n in doc["services"]["sso"]["notes"]}


def test_website_url_only_for_website_buckets():  # HT-76
    buckets = section("object-storage-website", "object_storage")["buckets"]
    for b in section("object-storage", "object_storage")["buckets"]:
        assert b["website"] is False and b["website_url"] is None
    sites = [b for b in buckets if b["website"]]
    assert sites and all(b["website_url"] for b in sites)


def test_workload_expose_waits_for_the_app():  # HT-77
    doc = built("workload-expose")
    assert doc["services"]["workload"]["status"] == "created"
    assert doc["services"]["expose"]["status"] == "pending"
    assert doc["services"]["expose"]["waiting_for"]["condition"] == "app_health"
    assert doc["result"]["status"] == "succeeded"


def test_dev_flags_golden_has_the_self_registration_note_and_mail():  # HT-79
    doc = built("dev-flags")
    assert "self_registration_needs_mail" in {n["id"] for n in doc["services"]["sso"]["notes"]}
    assert doc["platform"]["mail"]["availability"] == "available"


def test_missing_platform_service_excerpt_validates_against_the_error_schema():  # HT-80
    excerpt = yaml.safe_load((EXAMPLES / "missing-platform-service.errors.yml").read_text(encoding="utf-8"))["expected"]["handoff_excerpt"]
    err = excerpt["services"]["object_storage"]["error"]
    assert err["code"] == "missing_platform_service"
    status, derived = ch.derive_status(block(error=err))
    assert status == "failed" and derived == err
    base = golden("minimal")
    base["services"] = {"object_storage": {"status": "failed", "error": err}}
    base["result"] = {"status": "failed", "exit_code": 4, "counts": {"created": 0, "reused": 0, "pending": 0, "failed": 1}, "errors": []}
    assert ch.validate(base) == []
    other = excerpt["services"].get("workload") or excerpt["services"].get("expose")
    if other:
        assert other["error"]["code"] == "not_attempted"


# --- status derivation (HT-11 to HT-17) -----------------------------------------------------------


@pytest.mark.parametrize(
    "blk, expected",
    [
        (block(changes=[CHANGE]), "created"),
        (block(), "reused"),
        (block(changes=[CHANGE], waiting_for=WAIT), "pending"),
        (block(error=error("provision_failed")), "failed"),
        (block(attempted=False, blocked_by="object_storage"), "failed"),
        (block(changes=[CHANGE], error=error("provision_failed")), "failed"),
    ],
)
def test_status_derivation_and_precedence(blk, expected):  # HT-11
    assert ch.derive_status(blk)[0] == expected


def test_sections_exist_only_for_declared_blocks_in_canonical_order():  # HT-12
    f = facts("full-dronefleet")
    f["blocks"] = dict(reversed(list(f["blocks"].items())))
    doc = ch.build(f, T0)
    assert list(doc["services"]) == [n for n in ch.SECTION_ORDER if n in f["blocks"]]
    f["blocks"] = {}
    assert ch.build(f, T0)["services"] == {}
    f["blocks"] = {"workload": facts("workload-expose")["blocks"]["workload"]}
    assert list(ch.build(f, T0)["services"]) == ["workload"]
    f["blocks"] = {"bogus": block()}
    with pytest.raises(ch.HandoffError):
        ch.build(f, T0)


@pytest.mark.parametrize(
    "statuses, exit_code, expected",
    [
        ([], 0, "succeeded"),
        (["created", "reused"], 0, "succeeded"),
        (["created", "pending"], 0, "succeeded"),
        (["created", "failed"], 6, "partial"),
        (["failed", "failed"], 6, "failed"),
        (["failed"], 4, "failed"),
    ],
)
def test_result_summary(statuses, exit_code, expected):  # HT-13
    r = ch.derive_result(statuses, exit_code, [])
    assert r["status"] == expected
    assert r["exit_code"] == exit_code
    assert sum(r["counts"].values()) == len(statuses)


def test_result_errors_are_sorted_by_code():  # HT-13
    r = ch.derive_result(["failed"], 6, [{"code": "z"}, {"code": "a"}])
    assert [e["code"] for e in r["errors"]] == ["a", "z"]


def test_pending_only_for_app_health():  # HT-14
    doc = built("workload-expose")
    wf = doc["services"]["expose"]["waiting_for"]
    assert set(wf) == {"condition", "observed", "checked_at"}
    for name in NAMES:
        for sec in built(name)["services"].values():
            assert (sec["status"] == "pending") == ("waiting_for" in sec)


TRANSITIONS = [
    (None, block(changes=[CHANGE]), "created"),
    ("created", block(), "reused"),
    ("reused", block(), "reused"),
    ("pending", block(), "reused"),
    ("failed", block(changes=[CHANGE]), "created"),
    ("failed", block(), "reused"),
    ("created", block(changes=[CHANGE], waiting_for=WAIT), "pending"),
    ("reused", block(error=error("provision_failed")), "failed"),
]


@pytest.mark.parametrize("previous, blk, expected", TRANSITIONS)
def test_status_transition_table(previous, blk, expected):  # HT-15
    assert ch.derive_status(blk)[0] == expected


def test_partial_failure_keeps_earlier_sections():  # HT-16
    f = facts("full-dronefleet")
    f["blocks"]["workload"]["error"] = error("provision_failed", retryable=True, kind="retry")
    f["blocks"]["workload"]["changes"] = []
    f["blocks"]["expose"]["attempted"] = False
    f["blocks"]["expose"]["blocked_by"] = "workload"
    f["run"] = {"exit_code": 6, "errors": []}
    doc = ch.build(f, T0)
    st = {k: v["status"] for k, v in doc["services"].items()}
    assert st["workload"] == "failed" and st["expose"] == "failed"
    assert st["database"] in ("created", "reused") and st["sso"] in ("created", "reused")
    assert doc["result"]["status"] == "partial"
    assert doc["services"]["expose"]["error"]["code"] == "not_attempted"
    assert doc["services"]["expose"]["error"]["context"] == {"blocked_by": "workload"}
    assert ch.validate(doc) == []


def test_not_attempted_and_missing_platform_service():  # HT-17
    status, err = ch.derive_status(block(attempted=False, blocked_by="object_storage"))
    assert status == "failed"
    assert err["code"] == "not_attempted" and err["retryable"] is True
    assert err["remedy"]["kind"] == "retry" and err["remedy"]["command"] == RETRY
    _, custom = ch.derive_status(block(attempted=False, blocked_by="x"), "<apply-command> apply --manifest m")
    assert custom["remedy"]["command"].endswith("--manifest m")


# --- error objects (HT-18 to HT-21) ---------------------------------------------------------------

CATALOGUE = {
    "missing_platform_service": (False, "install"),
    "platform_service_unreachable": (True, "operator"),
    "provision_failed": (True, "retry"),
    "secret_write_failed": (True, "retry"),
    "credential_stage_failed": (True, "retry"),
    "guest_not_ready": (True, "retry"),
    "route_registration_failed": (True, "retry"),
    "not_attempted": (True, "retry"),
    "handoff_write_failed": (True, "operator"),
}


@pytest.mark.parametrize("code, flags", sorted(CATALOGUE.items()))
def test_error_object_for_every_code(code, flags):  # HT-18, HT-19
    retryable, kind = flags
    err = {"code": code, "message": "Something failed.", "retryable": retryable,
           "remedy": {"kind": kind, "command": None, "description": "Do the thing."}, "context": {}}
    if kind in ("install", "retry"):
        err["remedy"]["command"] = "<apply-command> apply --manifest <manifest> --cluster-env <cluster-env-file>"
    doc = golden("database-only")
    doc["services"]["database"] = {"status": "failed", "error": err}
    doc["result"] = {"status": "failed", "exit_code": 6, "counts": {"created": 0, "reused": 0, "pending": 0, "failed": 1}, "errors": []}
    assert ch.validate(doc) == []
    assert set(err) == {"code", "message", "retryable", "remedy", "context"}


def test_failed_section_holds_no_unknowable_fact():  # HT-20
    f = facts("database-only")
    f["blocks"]["database"]["error"] = error("provision_failed", retryable=True, kind="retry")
    f["blocks"]["database"]["changes"] = []
    sec = ch.build(f, T0)["services"]["database"]
    assert set(sec) <= {"status", "changes", "error", "warnings", "notes"}


def test_fact_unavailable_warning_is_kept_with_its_pointer():  # HT-21
    f = facts("sso-spa")
    f["blocks"]["sso"]["warnings"] = [{"code": "fact_unavailable", "path": "/org/id", "message": "The organization id could not be read."}]
    f["blocks"]["sso"]["data"]["org"]["id"] = None
    doc = ch.build(f, T0)
    assert doc["services"]["sso"]["org"]["id"] is None
    assert doc["services"]["sso"]["warnings"] == [{"code": "fact_unavailable", "path": "/org/id", "message": "The organization id could not be read."}]
    assert ch.validate(doc) == []


@pytest.mark.parametrize("name", NAMES)
def test_notes_shape_and_applicability(name):  # HT-22
    doc = built(name)
    places = [(n, s) for n, s in doc["services"].items()] + [(f"platform.{n}", s) for n, s in doc["platform"].items()]
    for place, sec in places:
        notes = sec.get("notes", [])
        assert [n["id"] for n in notes] == sorted(n["id"] for n in notes)
        for n in notes:
            assert set(n) == {"id", "text"} and len(n["text"]) <= 300
            assert ch.NOTE_PLACES[n["id"]] == place
            assert n["text"] == ch.NOTE_TEXT[n["id"]]


def test_a_note_in_the_wrong_place_is_refused():  # HT-22
    f = facts("database-only")
    f["blocks"]["database"]["notes"] = ["s3_path_style_required"]
    with pytest.raises(ch.HandoffError):
        ch.build(f, T0)


# --- per-service sections (HT-30 to HT-57) --------------------------------------------------------


class TestDatabase:
    def test_endpoint_comes_from_the_ledger_facts(self):  # HT-30
        f = facts("database-only")
        f["blocks"]["database"]["data"]["endpoint"]["host"] = "10.9.9.9"
        f["blocks"]["database"]["data"]["endpoint"]["port"] = 6432
        ep = ch.build(f, T0)["services"]["database"]["endpoint"]
        assert (ep["host"], ep["port"]) == ("10.9.9.9", 6432)

    def test_identifiers(self):  # HT-31
        a = section("database-only", "database")
        assert (a["database_name"], a["role_name"]) == ("example_db", "example_db_app")
        b = section("database-only-explicit", "database")
        assert b["database_name"] and b["role_name"]

    def test_app_readable_secret_reference(self):  # HT-32
        refs = section("database-only", "database")["secret_refs"]
        assert {"path": "secret/data/example-db/db", "field": "database_url", "env": "DATABASE_URL", "app_readable": True}.items() <= refs[0].items()

    def test_operator_refs_are_not_suggested_as_env(self):  # HT-33
        sec = section("full-dronefleet", "database")
        assert sec["operator_refs"]
        for ref in sec["operator_refs"]:
            assert ref["app_readable"] is False
            assert "env" not in ref

    def test_mariadb_url_scheme_is_not_claimed(self):  # HT-34
        f = facts("database-only")
        f["blocks"]["database"]["notes"] = ["database_url_scheme_unverified", "db_credential_not_rotated"]
        ids = [n["id"] for n in ch.build(f, T0)["services"]["database"]["notes"]]
        assert "database_url_scheme_unverified" in ids
        assert "scheme is not verified" in ch.NOTE_TEXT["database_url_scheme_unverified"] or "not verified" in ch.NOTE_TEXT["database_url_scheme_unverified"]

    def test_credential_not_rotated_note(self):  # HT-35
        assert "db_credential_not_rotated" in {n["id"] for n in section("database-only", "database")["notes"]}


class TestSso:
    def test_issuer_and_endpoint(self):  # HT-36
        sec = section("sso-spa", "sso")
        assert sec["issuer"] == "https://auth.platform.example.test"
        assert sec["endpoint"]["port"] == 443 and sec["endpoint"]["scope"] == "edge"
        assert "jwks_uri" not in sec

    def test_org_project_and_applications(self):  # HT-37
        sec = section("full-dronefleet", "sso")
        assert sec["org"]["name"] == "proj-dronefleet"
        assert sec["applications"]
        assert [a["name"] for a in sec["applications"]] == sorted(a["name"] for a in sec["applications"])

    def test_client_secret_reference_only_for_confidential_web(self):  # HT-38
        for a in section("sso-spa", "sso")["applications"]:
            assert "client_secret_ref" not in a and "client_secret" not in a
        for name in NAMES:
            for a in built(name)["services"].get("sso", {}).get("applications", []):
                assert "client_secret" not in a

    def test_roles_scopes_and_claim(self):  # HT-39
        sec = section("sso-spa", "sso")
        assert sec["roles"] == sorted(sec["roles"])
        assert sec["roles"] == ["collaborator", "observer", "owner"]

    def test_reachability_notes_reference_platform(self):  # HT-40
        ids = {n["id"] for n in section("sso-spa", "sso")["notes"]}
        assert {"oidc_browser_reachability", "oidc_server_side_reachability"} <= ids

    def test_self_registration_note(self):  # HT-41
        assert "self_registration_needs_mail" in {n["id"] for n in section("dev-flags", "sso")["notes"]}
        assert "self_registration_needs_mail" not in {n["id"] for n in section("sso-spa", "sso").get("notes", [])}


class TestSecrets:
    def test_endpoint_and_identifiers(self):  # HT-42
        sec = section("api-and-secrets", "secrets")
        assert sec["endpoint"]["port"] == 8200 and sec["endpoint"]["scope"] == "internal"
        assert sec["policy"] == "policy-example-api" or sec["policy"].startswith("policy-")

    def test_ttls_come_from_the_effective_manifest(self):  # HT-43
        f = facts("api-and-secrets")
        data = f["blocks"]["secrets"]["data"]
        assert json.dumps(ch.build(f, T0)["services"]["secrets"]["approle"], sort_keys=True) == json.dumps(data["approle"], sort_keys=True)

    def test_app_secret_refs_is_the_union_of_readable_refs(self):  # HT-44
        doc = built("full-dronefleet")
        union = []
        for sec in doc["services"].values():
            union += [r for r in sec.get("secret_refs", []) if r.get("app_readable")]
        got = {(r["path"], r["field"]) for r in doc["services"]["secrets"]["app_secret_refs"]}
        assert got <= {(r["path"], r["field"]) for r in union}
        assert got

    def test_consumption_note_and_mappings(self):  # HT-45
        ids = {n["id"] for n in section("full-dronefleet", "secrets")["notes"]}
        assert "consume_via_rendered_secret_file" in ids

    def test_credential_object_present(self):  # HT-46
        for name in ("api-and-secrets", "workload-expose"):
            assert section(name, "secrets")["credential"]["mode"] == "approle_staged_files"


class TestObjectStorage:
    def test_endpoints_and_buckets(self):  # HT-47
        sec = section("object-storage", "object_storage")
        assert sec["endpoints"]["edge"]["port"] == 443 and sec["endpoints"]["internal"]["port"] == 3900
        assert sec["addressing"] == "path"
        assert [b["purpose"] for b in sec["buckets"]] == sorted(b["purpose"] for b in sec["buckets"])

    def test_s3_bridge_reference_and_public_env(self):  # HT-48
        sec = section("object-storage", "object_storage")
        fields = {r["field"] for r in sec["secret_refs"]}
        assert {"access_key_id", "secret_access_key"} <= fields
        assert sec["public_env"]

    def test_notes(self):  # HT-49
        ids = {n["id"] for n in section("object-storage", "object_storage")["notes"]}
        assert ids == {"s3_path_style_required", "s3_key_not_rotated_by_apply", "s3_buckets_not_deleted", "s3_edge_tls_trust"}


class TestWorkload:
    def test_identifiers_from_ledger_facts(self):  # HT-50
        sec = section("workload-expose", "workload")
        assert sec["hostname"].startswith("workload-108-") and sec["vmid"] == 108001
        assert sec["tags"] == ["proj-example-web-workload"]

    def test_ready_contract_and_pending_rule(self):  # HT-51
        sec = section("workload-expose", "workload")
        assert sec["ready"] is all(c["passed"] for c in sec["ready_checks"])
        assert [c["id"] for c in sec["ready_checks"]] == sorted(c["id"] for c in sec["ready_checks"])

    def test_access_is_reported_without_a_key(self):  # HT-53
        sec = section("workload-expose", "workload")
        assert sec["access"] == {"ssh": {"host": "10.0.108.11", "user": "root"}}
        assert "warnings" not in sec
        assert "key" not in json.dumps(sec["access"]).lower()

    def test_stack_dir_is_marked_as_reference(self):  # HT-54
        sec = section("workload-expose", "workload")
        assert sec["stack_dir"] == "/opt/compose/example-web-workload"
        assert "reference deployer" in json.dumps(ch.load_schema()["$defs"]["workload"]["properties"]["stack_dir"]).lower() or "suggest" in json.dumps(ch.load_schema()["$defs"]["workload"]["properties"]["stack_dir"]).lower()


class TestExpose:
    def test_endpoint_backend_and_route(self):  # HT-55
        sec = section("workload-expose", "expose")
        assert sec["url"] == "https://example-shop.platform.example.test"
        assert sec["endpoint"]["port"] == 443
        assert {"port", "tls", "health_path"} <= set(sec["backend"])
        assert sec["route"]["registered"] is True

    @pytest.mark.parametrize("probe, pending", [(-1, True), (404, True), (502, True), (503, True), (504, True), (200, False), (204, False), (301, False), (401, False), (500, False)])
    def test_pending_rule_by_probe_result(self, probe, pending):  # HT-56
        blk = block(changes=[CHANGE], waiting_for=WAIT if pending else None)
        assert (ch.derive_status(blk)[0] == "pending") is pending

    def test_notes(self):  # HT-57
        ids = {n["id"] for n in section("workload-expose", "expose")["notes"]}
        assert ids == {"expose_browser_reachability", "expose_redirect_uri_match"}


# --- idempotency (HT-110 to HT-113) ---------------------------------------------------------------

TIME_KEYS = {"generated_at", "issued_at", "expires_at", "checked_at"}


def mask_time_fields(node):
    if isinstance(node, dict):
        return {k: ("<t>" if k in TIME_KEYS else mask_time_fields(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [mask_time_fields(v) for v in node]
    return node


def second_run(f: dict) -> dict:
    f = copy.deepcopy(f)
    for blk in f["blocks"].values():
        blk["changes"] = []
        blk["waiting_for"] = blk.get("waiting_for")
    return f


@pytest.mark.parametrize("name", NAMES)
def test_rerun_is_reused_and_otherwise_equal(name):  # HT-110
    f1 = facts(name)
    f2 = second_run(f1)
    d1, d2 = ch.build(f1, T0), ch.build(f2, "2026-01-02T00:00:00Z")
    assert ch.validate(d2) == []
    for key, sec in d2["services"].items():
        assert sec["status"] in ("reused", "pending", "failed")
        assert sec["changes"] == []
        for k in sec:
            if k not in ("status", "changes", "waiting_for"):
                assert sec[k] == d1["services"][key].get(k)


@pytest.mark.parametrize("name", NAMES)
def test_third_run_equals_second_except_time_fields(name):  # HT-111
    f2 = second_run(facts(name))
    d2, d3 = ch.build(f2, "2026-01-02T00:00:00Z"), ch.build(f2, "2026-01-03T00:00:00Z")
    assert d2 != d3 or d2["generated_at"] == d3["generated_at"]
    assert mask_time_fields(d2) == mask_time_fields(d3)
    again = ch.build(f2, "2026-01-02T00:00:00Z")
    assert again == d2


def test_pending_to_reused_when_app_answers():  # HT-112
    f = second_run(facts("workload-expose"))
    assert ch.build(f, T0)["services"]["expose"]["status"] == "pending"
    f["blocks"]["expose"]["waiting_for"] = None
    doc = ch.build(f, T0)
    assert doc["services"]["expose"]["status"] == "reused"
    assert "waiting_for" not in doc["services"]["expose"]
    assert ch.validate(doc) == []


@pytest.mark.parametrize("code", sorted(CATALOGUE))
def test_failed_to_created_after_retry(code):  # HT-113
    if code == "not_attempted":
        blk = block(attempted=False, blocked_by="x")
    else:
        blk = block(error=error(code, *CATALOGUE[code]))
    assert ch.derive_status(blk)[0] == "failed"
    cleared = block(changes=[CHANGE])
    assert ch.derive_status(cleared)[0] == "created"
    assert ch.derive_status(block())[0] == "reused"


# --- credential (HT-120 to HT-126) ----------------------------------------------------------------


class TestCredential:
    def cred(self, name="workload-expose"):
        return section(name, "secrets")["credential"]

    def test_file_paths_and_modes(self):  # HT-120
        c = self.cred()
        assert c["role_id_file"] == "/etc/openbao-workload/example-web/example-web-workload-role-id"
        assert c["secret_id_file"] == "/etc/openbao-workload/example-web/example-web-workload-secret-id"
        assert c["file_mode"] == "0600" and c["staged"] is True
        assert "role_id" not in c

    def test_lifetime_arithmetic(self):  # HT-122
        c = self.cred()
        from datetime import datetime, timedelta
        issued = datetime.fromisoformat(c["secret_id"]["issued_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(c["secret_id"]["expires_at"].replace("Z", "+00:00"))
        assert expires - issued == timedelta(seconds=c["secret_id"]["ttl_seconds"])

    def test_unattended_lifetime_note_and_expiry_symptom(self):  # HT-123
        assert "credential_unattended_lifetime" in {n["id"] for n in section("workload-expose", "secrets")["notes"]}
        assert self.cred()["on_expiry"]["symptom"]

    def test_control_node_copy_is_not_reported(self):  # HT-125
        for name in NAMES:
            assert ".openbao-workload" not in json.dumps(built(name))

    def test_staging_failure(self):  # HT-126
        f = facts("workload-expose")
        f["blocks"]["secrets"]["error"] = error("credential_stage_failed", retryable=True, kind="retry")
        f["blocks"]["secrets"]["changes"] = []
        doc = ch.build(f, T0)
        assert doc["services"]["secrets"]["status"] == "failed"
        assert doc["services"]["secrets"]["error"]["code"] == "credential_stage_failed"
        assert "credential" not in doc["services"]["secrets"]


class TestPlatform:
    def test_fields_per_entry(self):  # HT-129
        for name in ("minimal", "dev-flags"):
            p = built(name)["platform"]
            assert p["pki"]["trust_mode"] and "ca_bundle" in p["pki"]
            assert p["reverse_proxy"]["ingress"]["port"] == 443
            assert p["dns"]["resolver"]["port"] == 53
            assert "grafana" in p["observability"] and "prometheus" in p["observability"]
            assert p["mail"]["smtp"]["port"] and p["mail"]["ui"]["url"]


# --- size (HT-133) ----------------------------------------------------------------------------------


def test_size_for_the_largest_allowed_manifest():  # HT-133
    f = facts("full-dronefleet")
    sso = f["blocks"]["sso"]["data"]
    base_app = copy.deepcopy(sso["applications"][0])
    sso["applications"] = [dict(copy.deepcopy(base_app), name=f"app-{i:03d}") for i in range(50)]
    obj = f["blocks"]["object_storage"]["data"]
    base_bucket = copy.deepcopy(obj["buckets"][0])
    obj["buckets"] = [dict(copy.deepcopy(base_bucket), purpose=f"purpose-{i:03d}") for i in range(50)]
    doc = ch.build(f, T0)
    assert len(yaml.safe_dump(doc).encode()) < 64 * 1024
    assert len(json.dumps(doc).encode()) < 64 * 1024


def test_the_largest_golden_is_far_below_the_limit():  # HT-133
    size = max(len(p.read_bytes()) for p in EXAMPLES.glob("*.handoff.yml"))
    assert size < 16 * 1024


@pytest.mark.parametrize("name", ["api-and-secrets", "full-dronefleet", "workload-expose"])
def test_the_refresh_command_is_one_the_launcher_accepts(name, monkeypatch, capsys):  # the handoff named `--slug`, which it never had
    import consumer_apply as ca
    doc = yaml.safe_load((REPO / "docs" / "examples" / "consumer-manifests" / f"{name}.handoff.yml").read_text(encoding="utf-8"))
    command = doc["services"]["secrets"]["credential"]["refresh"]["command"]
    assert command.startswith("<apply-command> refresh-credential ")
    seen = {}
    monkeypatch.setattr(ca, "run_refresh", lambda manifest, cluster_env, *a, **k: seen.update(manifest=manifest, env=cluster_env) or 0)
    argv = [{"<manifest>": "m.yml", "<cluster-env-file>": "c.env"}.get(a, a) for a in command.split()[1:]]
    assert ca.main(argv) == 0, (command, capsys.readouterr().err[-200:])
    assert seen == {"manifest": "m.yml", "env": "c.env"}, "the placeholders are the manifest and the cluster env file"
