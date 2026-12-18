#!/usr/bin/env python3
"""Assemble the handoff facts document from a run record (consumer-handoff-artifact HO-SVC-*, HO-STAT-*, HO-FILE-03).

The apply playbook cannot compute the whole handoff in Jinja, and the builder (``consumer_handoff.py``) must stay pure. This
module sits between them. Its input is a **run record**: the effective manifest, what the run captured (ids, addresses,
timestamps, probe results) and the step states of the facts file. Its output is the **facts document** that
``consumer_handoff.build`` turns into the artefact. Everything that can be derived is derived here, once:

* names and paths from the slug (``secret/data/<slug>/db``, ``/etc/openbao-workload/<slug>/...``),
* the app-readable secret references (``consumer_secret_refs``),
* the section status inputs: ``changes`` from the step states, ``waiting_for`` from the expose probe, ``error`` from a failed step,
  ``not_attempted`` for a block after the failure,
* the notes that apply.

The record carries paths, names, ids, addresses, booleans and timestamps only. A secret value has no place in it (HO-SEC-04), and
the closed schema rejects an unknown key if one is added by mistake.

``write`` is the single entry the apply playbook calls: facts, build, validate, write atomically, and print the banner from the file.
"""
from __future__ import annotations
import argparse
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any, Mapping
import yaml
import consumer_apply_resources as car
import consumer_closure as cc
import consumer_handoff as ch
import consumer_secret_refs as csr

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "platform-foundation" / "scripts"))
from netfoundation import derivation  # noqa: E402
__all__ = ["assemble", "platform_view", "probe_platform", "main", "SECTION_STEPS"]
#: The steps that make up each section: any failed step fails the section; a changed step puts the section's resources in `changes`.
SECTION_STEPS = {
    "database": ("db_infra", "db_credential_bridge"),
    "sso": ("sso_org", "oidc_bridge"),
    "secrets": ("openbao_isolation", "workload_approle", "credential_staging"),
    "object_storage": ("object_storage", "s3_bridge"),
    "workload": ("workload_infra", "ready_guest", "agent_sidecar", "ready_checks"),
    "expose": ("route_registration", "app_probe"),
}
#: The error code a failed step gives its section (design, "Phase and step map").
STEP_ERROR_CODE = {
    "credential_staging": "credential_stage_failed",
    "ready_checks": "guest_not_ready",
    "route_registration": "route_registration_failed",
    "db_credential_bridge": "secret_write_failed",
    "s3_bridge": "secret_write_failed",
    "oidc_bridge": "secret_write_failed",
    "workload_approle": "secret_write_failed",
}
ENDPOINTS_PATH = Path(__file__).resolve().with_name("consumer-platform-endpoints.yaml")


def _resolve_targets(node: Any, platform_index: int) -> Any:
    """Replace each ``{vlan, host_index, ...}`` target by ``{host, ...}`` with the NET-00 address of the platform; keep explicit hosts."""
    if isinstance(node, Mapping):
        if "vlan" in node and "host_index" in node and "host" not in node:
            rest = {k: v for k, v in node.items() if k not in ("vlan", "host_index")}
            return {"host": derivation.host_ip(int(node["vlan"]), int(node["host_index"]), platform_index), **rest}
        return {k: _resolve_targets(v, platform_index) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve_targets(v, platform_index) for v in node]
    return node


def endpoints(platform_index: int, data: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The platform endpoint data with every guest address computed for the platform index (platform-address-plan R10).

    ``data`` is an endpoint document (the committed file by default); a target that already names a ``host`` is kept as it is (tests point targets at
    a closed local port)."""
    raw = data if data is not None else yaml.safe_load(ENDPOINTS_PATH.read_text(encoding="utf-8"))
    return _resolve_targets(raw, platform_index)
DEFAULT_ROLES = ["admin", "member", "viewer"]
ENGINE_PORT = {"postgres": 5432, "mariadb": 3306}
ENGINE_PROTOCOL = {"postgres": "postgresql", "mariadb": "mysql"}


def _change(resource: str, action: str = "create", destructive: bool = False) -> dict[str, Any]:
    return {"resource": resource, "action": action, "destructive": destructive}


def _ref(path: str, field: str, env: str, purpose: str, state: str) -> dict[str, Any]:
    return {"purpose": purpose, "path": path, "field": field, "env": env, "app_readable": True, "state": state}


def _step_state(steps: Mapping[str, Mapping[str, Any]], step_id: str) -> str:
    return steps.get(step_id, {}).get("state", "absent")


def _section_status(section: str, steps: Mapping[str, Mapping[str, Any]], retry_command: str | None):
    """(attempted, error, changed) for one section from its steps."""
    mine = [steps[s] for s in SECTION_STEPS[section] if s in steps]
    failed = next((s for s in mine if s["state"] == "failed"), None)
    if failed is not None:
        code = STEP_ERROR_CODE.get(failed["id"], "provision_failed")
        return True, {"code": code, "step": failed["id"]}, False
    if any(s["state"] == "not_attempted" for s in mine):
        # A section with a step the run never reached is not complete: its facts cannot be reported as done (HO-STAT-07).
        return False, None, False
    return True, None, any(s.get("changed") for s in mine)


def _error_object(code: str, step: str, retry_command: str) -> dict[str, Any]:
    retryable = code != "missing_platform_service"
    return {
        "code": code,
        "message": f"The step {step} did not complete.",
        "retryable": retryable,
        "remedy": {"kind": "retry", "command": retry_command, "description": "Fix the cause shown in the run output, then run apply again."},
        "context": {"step": step},
    }


# --- sections ------------------------------------------------------------------------------------------------------


def _database(eff: Mapping[str, Any], slug: str, cap: Mapping[str, Any], states: Mapping[str, str]) -> dict[str, Any]:
    db = eff["database"]
    engine = db.get("engine", "postgres")
    refs = [_ref(f"secret/data/{slug}/db", "database_url", "DATABASE_URL", "connection_url", states.get("db", "present"))]
    notes = ["db_credential_not_rotated"]
    if engine == "mariadb":
        notes.append("database_url_scheme_unverified")
    return {
        "data": {
            "engine": engine,
            "tier": db.get("tier", "small"),
            "endpoint": {"host": cap["db_host"], "port": ENGINE_PORT[engine], "scope": "internal", "protocol": ENGINE_PROTOCOL[engine]},
            "database_name": db["db_name"],
            "role_name": db["db_role"],
            "secret_refs": refs,
            "operator_refs": [{"path": f"secret/proj-{slug}/{engine}", "fields": ["app_role", "app_password", "host", "port", "db_name"],
                               "app_readable": False}],
        },
        "notes": notes,
        "changes": [_change(f"database {db['db_name']}"), _change("database guest"), _change(f"secret/data/{slug}/db")],
    }


def _sso(eff: Mapping[str, Any], slug: str, domain: str, cap: Mapping[str, Any], states: Mapping[str, str]) -> dict[str, Any]:
    sso = eff["sso"]
    org_id = cap.get("sso_org_id")
    project_id = cap.get("sso_project_id")
    clients = cap.get("sso_client_ids") or {}
    apps = []
    for reg in sso["app_registrations"]:
        secret = reg["app_type"] == "confidential-web"
        apps.append({
            "name": reg["name"], "app_type": reg["app_type"], "auth_method": reg["auth_method"],
            "client_id": clients.get(reg["name"]), "redirect_uris": list(reg.get("redirect_uris") or []), "has_client_secret": secret,
        })
    roles = sorted(r["key"] if isinstance(r, Mapping) else r for r in (sso.get("roles") or [])) or list(DEFAULT_ROLES)
    scopes = ["openid"]
    if project_id:
        scopes.append(f"urn:zitadel:iam:org:project:id:{project_id}:aud")
    scopes.append("urn:zitadel:iam:org:projects:roles")
    if org_id:
        scopes.append(f"urn:zitadel:iam:org:id:{org_id}")
    data: dict[str, Any] = {
        "issuer": f"https://auth.{domain}",
        "discovery_url": f"https://auth.{domain}/.well-known/openid-configuration",
        "endpoint": {"host": f"auth.{domain}", "port": 443, "scope": "edge", "protocol": "https"},
        "org": {"name": sso["org_name"], "id": org_id, "scope": f"urn:zitadel:iam:org:id:{org_id}" if org_id else None},
        "project": {"id": project_id},
        "applications": sorted(apps, key=lambda a: a["name"]),
        "roles": roles,
        "default_role": sso.get("default_role"),
        "project_role_assertion": bool(sso.get("project_role_assertion", True)),
        "token": {"scopes": scopes, "roles_claim": f"urn:zitadel:iam:org:project:{project_id}:roles" if project_id else None},
        "public_env": [{"env": "OIDC_ISSUER", "value": f"https://auth.{domain}"}],
    }
    secret_refs = [_ref(f"secret/data/{slug}/oidc/{a['name']}", "client_secret", env, "client_secret", states.get(f"oidc/{a['name']}", "present"))
                   for a, env in _oidc_envs(apps)]
    if secret_refs:
        data["secret_refs"] = secret_refs
        data["operator_refs"] = [{"path": f"secret/proj-{slug}/zitadel/oidc/{a['name']}", "fields": ["client_id", "client_secret"],
                                  "app_readable": False} for a, _ in _oidc_envs(apps)]
    notes = ["oidc_browser_reachability", "oidc_server_side_reachability", "roles_claim_unverified_for_user_tokens"]
    if any(a["app_type"] == "api" for a in apps):
        notes.append("api_app_key_not_stored")
    if (sso.get("login_policy") or {}).get("allow_register"):
        notes.append("self_registration_needs_mail")
    changes = [_change(f"application {a['name']}") for a in apps] + [_change(f"organization {sso['org_name']}")]
    return {"data": data, "notes": notes, "changes": changes}


def _oidc_envs(apps: list[Mapping[str, Any]]):
    secret_apps = [a for a in apps if a["has_client_secret"]]
    for a in secret_apps:
        yield a, ("OIDC_CLIENT_SECRET" if len(secret_apps) == 1 else "OIDC_CLIENT_SECRET_" + csr._env_suffix(a["name"]))


def _secrets(eff: Mapping[str, Any], slug: str, cap: Mapping[str, Any], refs: list[dict[str, Any]]) -> dict[str, Any]:
    sec = eff["secrets"]
    staged = bool((eff.get("workload") or {}).get("enabled"))
    role = f"{slug}-workload"
    ttl = {"token_ttl_seconds": sec["workload_token_ttl"], "token_max_ttl_seconds": sec["workload_token_max_ttl"],
           "secret_id_ttl_seconds": sec["secret_id_ttl"], "secret_id_num_uses": sec["secret_id_num_uses"]}
    credential: dict[str, Any] = {
        "mode": "approle_staged_files",
        "role_id_file": f"/etc/openbao-workload/{slug}/{role}-role-id",
        "secret_id_file": f"/etc/openbao-workload/{slug}/{role}-secret-id",
        "file_mode": "0600",
        "staged": staged,
        "consumer": "openbao-agent sidecar",
    }
    if cap.get("secret_id_issued_at"):
        credential["secret_id"] = {"ttl_seconds": sec["secret_id_ttl"], "num_uses": sec["secret_id_num_uses"],
                                   "issued_at": cap["secret_id_issued_at"], "expires_at": cap["secret_id_expires_at"]}
        credential["token"] = {"ttl_seconds": sec["workload_token_ttl"], "max_ttl_seconds": sec["workload_token_max_ttl"]}
        credential["on_expiry"] = {
            "symptom": "The sidecar logs an authentication failure, writes no rendered file, and the workload never becomes healthy.",
            "retry_interval_seconds": 30, "render_timeout_seconds": 120}
        # The launcher has no --slug: the refresh takes the same arguments as every other action.
        credential["refresh"] = {"mode": "command", "command": "<apply-command> refresh-credential --manifest <manifest> --cluster-env <cluster-env-file>",
                                 "needs_admin_token": False, "scope": f"update auth/approle/role/{role}/secret-id", "reload": "sidecar_restart"}
    app_refs = []
    for r in refs:
        entry = {k: r[k] for k in ("purpose", "path", "field", "env", "app_readable")}
        entry["state"] = cap.get("ref_states", {}).get(r["kv_subpath"], "present")
        if r["kv_subpath"] != "db":
            entry["agent_mapping"] = {"kv_subpath": r["kv_subpath"], "kv_field": r["field"], "env_key": r["env"]}
        app_refs.append(entry)
    notes = ["consume_via_rendered_secret_file", "credential_unattended_lifetime", "openbao_tls_posture"]
    changes = [_change(f"approle {role}")]
    if staged:
        changes.append(_change("credential files on guest"))
    changes.append(_change(f"policy {sec['policy']}"))
    return {
        "data": {
            "endpoint": {"host": cap["openbao_host"], "port": 8200, "scope": "internal", "protocol": "https"},
            "policy": sec["policy"],
            "approle": {"mount": "approle", "role": role, "login_path": "auth/approle/login"},
            "kv": {"mount": "secret", "version": 2, "prefix": sec["path"]},
            "ttl": ttl,
            "credential": credential,
            "app_secret_refs": app_refs,
        },
        "notes": notes,
        "changes": changes,
    }


def _object_storage(eff: Mapping[str, Any], slug: str, domain: str, cap: Mapping[str, Any]) -> dict[str, Any]:
    obj = eff["object_storage"]
    website = set(obj.get("website") or [])
    buckets = [{"purpose": p, "name": f"proj-{slug}-{p}", "website": p in website,
                "website_url": f"https://proj-{slug}-{p}.web.{domain}/" if p in website else None} for p in obj["buckets"]]
    refs = [_ref(f"secret/data/{slug}/s3", "access_key_id", "AWS_ACCESS_KEY_ID", "s3_access_key_id", "present"),
            _ref(f"secret/data/{slug}/s3", "secret_access_key", "AWS_SECRET_ACCESS_KEY", "s3_secret_access_key", "present")]
    changes = [_change(f"bucket {b['name']}") for b in buckets] + [_change(f"key proj-{slug}-cikey")]
    changes += [_change(f"website route {b['name']}.web") for b in buckets if b["website"]]
    return {
        "data": {
            "endpoints": {"edge": {"host": f"s3.{domain}", "port": 443, "scope": "edge", "protocol": "https"},
                          "internal": {"host": cap["s3_host"], "port": 3900, "scope": "internal", "protocol": "http"}},
            "region": "garage",
            "addressing": "path",
            "key_name": f"proj-{slug}-cikey",
            "buckets": sorted(buckets, key=lambda b: b["purpose"]),
            "public_env": [{"env": "AWS_REGION", "value": "garage"}, {"env": "AWS_ENDPOINT_URL_S3", "value": f"https://s3.{domain}"}],
            "secret_refs": refs,
            "operator_refs": [{"path": f"secret/proj-{slug}/garage",
                               "fields": ["access_key_id", "secret_access_key", "endpoint", "internal_endpoint", "region", "buckets"],
                               "app_readable": False}],
        },
        "notes": ["s3_buckets_not_deleted", "s3_edge_tls_trust", "s3_key_not_rotated_by_apply", "s3_path_style_required"],
        "changes": changes,
    }


def _workload(eff: Mapping[str, Any], slug: str, cap: Mapping[str, Any], ready: Mapping[str, Any]) -> dict[str, Any]:
    wl = eff["workload"]
    checks = ready.get("ready_checks") or []
    access = ready.get("access") or {"ssh": {"host": cap["workload_address"], "user": "root"}}
    return {
        "data": {
            "hostname": cap["workload_hostname"], "address": cap["workload_address"], "tier": wl.get("tier", "small"),
            "count": wl.get("count", 1), "tags": [f"proj-{slug}-workload"], "vmid": cap["workload_vmid"],
            "ready": bool(ready.get("ready", all(c["passed"] for c in checks))), "ready_checks": checks, "access": access,
            "stack_dir": f"/opt/compose/{slug}-workload",
        },
        "notes": [],
        "changes": [_change(f"guest {cap['workload_hostname']}")],
    }


def _expose(eff: Mapping[str, Any], domain: str, cap: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    ex = eff["expose"]
    host = ex["host"]
    fqdn = f"{host}.{domain}"
    return {
        "data": {
            "url": f"https://{fqdn}", "host": host,
            "endpoint": {"host": fqdn, "port": 443, "scope": "edge", "protocol": "https"},
            "ingress": {"host": cap["ingress_host"], "port": 443},
            "backend": {"port": ex["port"], "tls": ex.get("tls", "terminate"), "health_path": ex.get("health_path", "/")},
            "route": {"registered": bool(result.get("registered", True))},
        },
        "notes": ["expose_browser_reachability", "expose_redirect_uri_match"],
        "changes": [_change(f"route {host}")],
    }


def _endpoints_of(data: Mapping[str, Any] | None, platform_index: int) -> dict[str, Any]:
    # The parameter of the two callers is called ``endpoints``, which shadows the module function; resolve through the module.
    return sys.modules[__name__].endpoints(platform_index, data)


# --- the platform section (HO-PLT-01 to 04) ---------------------------------------------------------------------------


def platform_view(domain: str, environment: str, probes: Mapping[str, Any], root_published: bool, cluster_env_file: str = "cluster.env",
                  endpoints: Mapping[str, Any] | None = None, graph: Mapping[str, Any] | None = None, *,
                  platform_index: int) -> dict[str, Any]:
    """The five platform entries from the endpoint data and the read-only probe results.

    ``probes`` maps ``pki``, ``reverse_proxy``, ``dns``, ``observability``, ``mail`` to ``True`` (answers), ``False`` (does not) or
    ``None`` (not probed). An entry that does not answer is ``unavailable`` with the install command of its graph node, and never
    fails the run (AP-DEG-05, AP-DEG-06). The mail entry is shown for the environments the data names.
    """
    ep = _endpoints_of(endpoints, platform_index)
    graph = graph or cc.load_graph()
    mode = "platform_ca" if root_published else "self_signed_dev"

    def entry(name: str, data: dict[str, Any], notes: list[str]) -> dict[str, Any]:
        probe = probes.get(name)
        availability = "available" if probe is True else ("unavailable" if probe is False else "unknown")
        remedy = None
        if availability == "unavailable":
            command = cc.install_command(graph, ep[name]["node"], cluster_env_file, environment=environment, root_ca_present=root_published)
            remedy = {"kind": "install", "command": command, "description": f"Install {ep[name]['node']}, then run apply again."}
        return {"availability": availability, "remedy": remedy, "notes": notes, "data": data}

    pki = ep["pki"]
    return {
        "pki": entry("pki", {"trust_mode": mode, "ca_bundle": ({"control_node_path": pki["control_node_path"], "guest_path": pki["guest_path"]}
                                                                if root_published else None)}, [] if root_published else ["trust_ca_bundle"]),
        "reverse_proxy": entry("reverse_proxy", {"ingress": dict(ep["reverse_proxy"]["ingress"]), "wildcard": f"*.{domain}", "tls": mode}, []),
        "dns": entry("dns", {"resolver": dict(ep["dns"]["resolver"]), "zone": domain}, ["dns_not_used_by_containers_in_dev"]),
        "observability": entry("observability", {"grafana": {"url": ep["observability"]["grafana_url"].format(domain=domain)},
                                                 "prometheus": dict(ep["observability"]["prometheus"]), "loki": dict(ep["observability"]["loki"])},
                               ["no_per_project_scrape_or_log_shipping"]),
        "mail": entry("mail", {"smtp": dict(ep["mail"]["smtp"]), "ui": {"url": ep["mail"]["ui_url"].format(domain=domain)},
                               "environments": list(ep["mail"]["environments"])}, []),
    }


def probe_platform(environment: str, root_published: bool, timeout: float = 3.0, endpoints: Mapping[str, Any] | None = None,
                   connect=socket.create_connection, *, platform_index: int) -> dict[str, Any]:
    """Read-only TCP probes of the platform-wide services, each bounded by ``timeout`` seconds (HO-NFR-04, AP-DEG-05).

    The result feeds :func:`platform_view`. A probe never changes anything and never raises: a refusal, a timeout or a name
    error is ``False``. ``pki`` is ``True`` with a published root and in dev (self-signed), else unknown. ``mail`` is probed only in
    the environments the endpoint data names.
    """
    ep = _endpoints_of(endpoints, platform_index)

    def tcp(target: Mapping[str, Any]) -> bool:
        try:
            connection = connect((target["host"], int(target["port"])), timeout=timeout)
        except OSError:
            return False
        try:
            connection.close()
        except OSError:
            pass
        return True

    return {
        "pki": True if (root_published or environment == "dev") else None,
        "reverse_proxy": tcp(ep["reverse_proxy"]["ingress"]),
        "dns": tcp(ep["dns"]["resolver"]),
        "observability": tcp(ep["observability"]["prometheus"]),
        "mail": tcp(ep["mail"]["smtp"]) if environment in ep["mail"]["environments"] else None,
    }


# --- the document --------------------------------------------------------------------------------------------------


def assemble(record: Mapping[str, Any]) -> dict[str, Any]:
    """The facts document for ``consumer_handoff.build``. Pure. Raises ``KeyError`` for a record without a required capture."""
    eff = record["effective"]
    slug = record["slug"]
    domain = record["platform_domain"]
    cap = record.get("captured") or {}
    facts_doc = record.get("facts")
    if facts_doc is None and "recorded" in record:  # the playbook passes what it recorded; the catalogue turns it into step states
        facts_doc = car.build_facts(car.load_catalogue(), slug=slug, vlan_id=record.get("vlan_id"),
                                    declared=[n for n in ch.SECTION_ORDER if _declared(eff, n)],
                                    recorded=record["recorded"], failed_phase=record.get("failed_phase") or None)
    steps = {s["id"]: s for s in (facts_doc or {}).get("steps", [])}
    retry = record.get("retry_command") or ch.DEFAULT_RETRY_COMMAND
    refs = csr.app_secret_refs(eff, slug)
    blocks: dict[str, Any] = {}
    builders = {
        "database": lambda: _database(eff, slug, cap, cap.get("ref_states") or {}),
        "sso": lambda: _sso(eff, slug, domain, cap, cap.get("ref_states") or {}),
        "secrets": lambda: _secrets(eff, slug, cap, refs),
        "object_storage": lambda: _object_storage(eff, slug, domain, cap),
        "workload": lambda: _workload(eff, slug, cap, record.get("ready") or {}),
        "expose": lambda: _expose(eff, domain, cap, record.get("expose") or {}),
    }
    declared = [name for name in ch.SECTION_ORDER if _declared(eff, name)]
    blocked_by: str | None = None
    # A failure before anything ran (HO-ERR-06, AP-DEG-03): the sections that need the missing or unreachable service carry its error,
    # every other declared section is not attempted and names the first failed one.
    by_block = {k: v for k, v in (record.get("preflight_errors") or {}).items() if v}
    if record.get("preflight_error"):
        by_block = {record["preflight_error"]["section"]: [record["preflight_error"]["error"]]}
    if by_block:
        first = next((n for n in declared if n in by_block), None)
        for name in declared:
            if name in by_block:
                blocks[name] = {"attempted": True, "error": dict(by_block[name][0]), "waiting_for": None, "warnings": [], "notes": [],
                                "changes": [], "data": {}}
            else:
                blocks[name] = {"attempted": False, "error": None, "waiting_for": None, "warnings": [], "notes": [], "changes": [],
                                "data": {}, "blocked_by": first or "an earlier step"}
        declared = []
    for name in declared:
        attempted, error, changed = _section_status(name, steps, retry)
        block: dict[str, Any] = {"attempted": attempted, "error": None, "waiting_for": None, "warnings": [], "notes": [], "changes": [], "data": {}}
        if not attempted:
            block["blocked_by"] = blocked_by or "an earlier step"
        elif error is not None:
            block["error"] = _error_object(error["code"], error["step"], retry)
            blocked_by = blocked_by or name
        else:
            try:
                built = builders[name]()
            except KeyError as exc:  # a value the run did not capture: report the section as failed, never guess it (HO-ERR-04)
                block["attempted"] = True
                block["error"] = _error_object("provision_failed", "handoff_write", retry)
                block["error"]["context"] = {"step": "handoff_write", "reason": f"missing capture {exc.args[0]}"[:100]}
                blocks[name] = block
                blocked_by = blocked_by or name
                continue
            block["data"] = built["data"]
            block["notes"] = sorted(built["notes"])
            override = (cap.get("changes") or {}).get(name)
            if changed or record.get("first_run", True) and not steps:
                block["changes"] = override if override is not None else built["changes"]
            if name == "expose":
                result = record.get("expose") or {}
                if result.get("pending"):
                    block["waiting_for"] = {
                        "condition": "app_health",
                        "observed": {"result": "backend_not_answering" if result.get("probe_status") != 404 else "no_router_or_path",
                                     "http_status": result["probe_status"]},
                        "checked_at": result["checked_at"],
                    }
            block["warnings"] = list((cap.get("warnings") or {}).get(name, []))
        blocks[name] = block
    errors = [e for e in record.get("run_errors") or []]
    return {
        "slug": slug,
        "vlan_id": record["vlan_id"],
        "environment": record["environment"],
        "platform_domain": domain,
        "manifest": dict(record["manifest"]),
        "run": {"exit_code": record.get("exit_code", 0), "errors": errors, "retry_command": retry},
        "blocks": blocks,
        "platform": record.get("platform") or platform_view(
            domain, record["environment"], record.get("platform_probes") or {}, bool(record.get("root_published")),
            record.get("cluster_env_file", "cluster.env"), platform_index=_record_index(record)),
    }


def _record_index(record: Mapping[str, Any]) -> int:
    """The run record's platform index. It has no default: a record without it would describe the N = 0 platform's services
    (AC-11). Raises :class:`consumer_handoff.HandoffWriteError` with reason ``platform_index_missing``."""
    value = record.get("platform_index")
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip().isdigit() or int(value) > 255:
        raise ch.HandoffWriteError("platform_index_missing", PLATFORM_INDEX_REMEDY)
    return int(value)


#: The remedy of a run record or probe call without the platform index.
PLATFORM_INDEX_REMEDY = ("platform_index_missing: the run record has no platform_index (0 to 255). The handoff names the platform's "
                         "services at 10.<N>.x.x, so it needs the index of this platform: the play must import platform_address "
                         "and pass platform_index in the record and --platform-index to probes.")


def _declared(eff: Mapping[str, Any], section: str) -> bool:
    if section in ("workload", "expose"):
        return bool((eff.get(section) or {}).get("enabled"))
    return eff.get(section) is not None


def _leave_failure_marker(path: str | None, exc: "ch.HandoffWriteError") -> None:
    """Tell the launcher why the file was not written: ``reason`` (schema or io), the schema path of the first problem, a short message (non-secret).
    A schema failure repeats on every retry; the launcher reports it as not retryable (F-TP-25). Best effort: a failure here changes nothing else."""
    if not path:
        return
    first = exc.detail.split("; ", 1)[0]
    schema_path = first.split(": ", 1)[0] if exc.reason == "schema" and first.startswith("/") else ""
    marker = {"reason": exc.reason, "path": schema_path[:200], "message": exc.detail[:300]}
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(marker, handle)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="consumer_handoff_facts", description="Build and write the handoff from a run record.")
    parser.add_argument("command", choices=["write", "facts", "probes"])
    parser.add_argument("--stdin", action="store_true", help="Read the run record as JSON from stdin.")
    parser.add_argument("--out", help="Target path of consumer-handoff.yml (write).")
    parser.add_argument("--generated-at")
    parser.add_argument("--failure-out", help="write: a JSON marker (reason, schema path, short message) is left here when the file cannot be written.")
    parser.add_argument("--environment", default="prod")
    parser.add_argument("--root-published", action="store_true")
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--platform-index", type=int, default=None,
                        help="probes: the platform index N of 10.<N>.<vlan>.<host>; required, there is no default.")
    parser.add_argument("--endpoints", help="Endpoint data file for the probes (default: the committed one). Tests point it at a closed port.")
    args = parser.parse_args(argv)
    if args.command == "probes":
        if args.platform_index is None or not 0 <= args.platform_index <= 255:
            print("platform_index_missing: probes needs --platform-index N (0 to 255), the index of this platform; it has no "
                  "default, so a probe never reaches another platform's addresses.", file=sys.stderr)
            return 3
        endpoints = yaml.safe_load(Path(args.endpoints).read_text(encoding="utf-8")) if args.endpoints else None
        print(json.dumps(probe_platform(args.environment, args.root_published, args.timeout, endpoints=endpoints,
                                        platform_index=args.platform_index)))
        return 0
    if not args.stdin or not args.generated_at:
        parser.error("--stdin and --generated-at are required for write and facts")
    try:
        record = json.load(sys.stdin)
        facts = assemble(record)
        if args.command == "facts":
            print(json.dumps(facts, indent=2))
            return 0
        document = ch.build(facts, args.generated_at)
        ch.write_atomic(args.out, document)
        print("\n".join(ch.render_banner(ch._load_yaml(args.out))))
        return 0
    except ch.HandoffWriteError as exc:
        print(str(exc), file=sys.stderr)
        _leave_failure_marker(args.failure_out, exc)
        return {"schema": 1, "platform_index_missing": 3}.get(exc.reason, 2)
    except (ValueError, KeyError, TypeError, ch.HandoffError, OSError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
