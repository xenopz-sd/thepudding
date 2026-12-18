#!/usr/bin/env python3
"""Pure builder of the consumer handoff artefact (consumer-handoff-artifact HO-TOP, HO-STAT, HO-ERR, HO-SEC).

Feature: consumer-handoff-artifact (``.kiro/specs/consumer-handoff-artifact/``). This module takes a
**facts document** (names, paths, ids, endpoints, booleans and timestamps, never a secret value) and
returns the artefact as a dict in canonical order. It reads no file, no environment variable and no
secret store. ``generated_at`` is a parameter, so the output is deterministic.

* :func:`derive_status` and :func:`derive_result` hold the status vocabulary (HO-STAT-01, HO-TOP-02).
* :func:`build` assembles the document: top-level fields, one section per declared block in the order
  ``database, sso, secrets, object_storage, workload, expose``, and the five platform entries.
* :func:`validate` checks a document against ``consumer-handoff.schema.json``. The schema is closed
  (``unevaluatedProperties: false`` everywhere), so a facts field that could carry a secret value
  cannot reach the file: a key the schema does not know is a violation, not a passenger.

* :func:`emit_yaml`, :func:`write_atomic` and :func:`render_banner` (slice S8) turn the artefact into
  the file and the completion banner. The banner is a pure function of the artefact (HO-FILE-10).
  :func:`write_atomic` is the only function in the code base that writes ``consumer-handoff.yml``
  (HO-FILE-03); the apply entry point calls it in slice S12.
The facts are collected by the roles in slices S9 to S12.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

import yaml
from jsonschema import Draft202012Validator

__all__ = [
    "SCHEMA_PATH",
    "SECTION_ORDER",
    "PLATFORM_ORDER",
    "NOTE_TEXT",
    "NOTE_PLACES",
    "HandoffError",
    "derive_status",
    "derive_result",
    "build",
    "validate",
    "load_schema",
    "HandoffWriteError",
    "FILE_MODE",
    "emit_yaml",
    "write_atomic",
    "render_banner",
    "promote_expose",
    "refresh_credential",
    "main",
]

SCHEMA_PATH = Path(__file__).resolve().with_name("consumer-handoff.schema.json")

#: Sections in canonical order (HO-TOP-03, HO-STAT-06).
SECTION_ORDER = ("database", "sso", "secrets", "object_storage", "workload", "expose")
#: Platform entries in canonical order (HO-PLT-04).
PLATFORM_ORDER = ("pki", "reverse_proxy", "dns", "observability", "mail")
ARTEFACT_SCHEMA_VERSION = 1

#: The sentence of every note, by id (HO-NOTE-01). One table, so the file and the banner say the same.
NOTE_TEXT = {
    "api_app_key_not_stored": "The JWT key of an api application is not stored by the platform.",
    "consume_via_rendered_secret_file": "The app reads environment variables from the sidecar-rendered file and never calls OpenBao.",
    "credential_unattended_lifetime": "An unattended app runs for about secret_id_ttl after the last mint unless the secret_id is refreshed.",
    "database_url_scheme_unverified": "The database URL scheme for MariaDB is not verified. Do not rely on the scheme of database_url until it is.",
    "db_credential_not_rotated": "Apply never rotates the database password.",
    "dns_not_used_by_containers_in_dev": "Containers on the guest do not use this resolver by default.",
    "expose_browser_reachability": "Resolve the platform domain through the internal DNS and, in dev, accept the self-signed certificate.",
    "expose_redirect_uri_match": "The OIDC redirect URI registered for the sso application must equal the exposed URL plus the app's callback path.",
    "no_per_project_scrape_or_log_shipping": "A project cannot declare its own scrape target or log shipping.",
    "oidc_browser_reachability": "The end user's browser must resolve and trust the issuer host and the app host. In dev see platform.dns and platform.pki.",
    "oidc_server_side_reachability": "The backend must resolve the issuer and trust its certificate to fetch discovery and JWKS. Read jwks_uri from the discovery document.",
    "openbao_tls_posture": "The OpenBao listener uses a self-signed certificate in dev.",
    "roles_claim_unverified_for_user_tokens": "The project-scoped roles claim was observed for client-credentials tokens. For browser users it is not yet confirmed.",
    "s3_buckets_not_deleted": "Removing a purpose from the manifest never deletes its bucket.",
    "s3_edge_tls_trust": "The edge endpoint presents the Traefik certificate. See platform.pki.",
    "s3_key_not_rotated_by_apply": "A re-run never rotates the key. Rotation is an operator action.",
    "s3_path_style_required": "Use path-style addressing. Virtual-host style does not work.",
    "self_registration_needs_mail": "Self-registration sends mail (see platform.mail, dev only). A new user lands in this org only with the org scope, and gets a role only through default_role.",
    "trust_ca_bundle": "No platform CA is published in this environment. Use the dev trust recipe in the consumer journey.",
}

#: Where each note may appear (HO-NOTE-02: a note belongs to the section it explains).
NOTE_PLACES = {
    "db_credential_not_rotated": "database", "database_url_scheme_unverified": "database",
    "oidc_browser_reachability": "sso", "oidc_server_side_reachability": "sso",
    "roles_claim_unverified_for_user_tokens": "sso", "api_app_key_not_stored": "sso", "self_registration_needs_mail": "sso",
    "consume_via_rendered_secret_file": "secrets", "credential_unattended_lifetime": "secrets", "openbao_tls_posture": "secrets",
    "s3_path_style_required": "object_storage", "s3_key_not_rotated_by_apply": "object_storage",
    "s3_buckets_not_deleted": "object_storage", "s3_edge_tls_trust": "object_storage",
    "expose_browser_reachability": "expose", "expose_redirect_uri_match": "expose",
    "trust_ca_bundle": "platform.pki", "dns_not_used_by_containers_in_dev": "platform.dns",
    "no_per_project_scrape_or_log_shipping": "platform.observability",
}

#: Default retry command text: the apply command of the entry point (HO-ERR-02).
DEFAULT_RETRY_COMMAND = "<apply-command> apply --manifest <manifest> --cluster-env <cluster-env-file>"


class HandoffError(ValueError):
    """The facts cannot be turned into an artefact (an unknown note, a missing key)."""


def load_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


_SCHEMA = load_schema()
_VALIDATOR = Draft202012Validator(_SCHEMA)


def _section_fields(section: str) -> tuple[str, ...]:
    """The section's own fields, in schema order (HO-FILE-06): what comes after the common ones."""
    definition = _SCHEMA["$defs"][section]
    props: list[str] = []
    for part in definition.get("allOf", [definition]):
        props += [k for k in part.get("properties", {}) if k not in _BASE_KEYS]
    return tuple(props)


_BASE_KEYS = ("status", "changes", "error", "waiting_for", "warnings", "notes")


def _note(note_id: str, place: str) -> dict[str, str]:
    if note_id not in NOTE_TEXT:
        raise HandoffError(f"unknown note id {note_id!r}")
    if NOTE_PLACES[note_id] != place:
        raise HandoffError(f"note {note_id!r} belongs to {NOTE_PLACES[note_id]}, not {place}")
    return {"id": note_id, "text": NOTE_TEXT[note_id]}


def _not_attempted(blocked_by: str, retry_command: str) -> dict[str, Any]:
    """The error of a block the run did not try (HO-STAT-07)."""
    return {
        "code": "not_attempted",
        "message": f"The run did not try this block because {blocked_by} stopped it.",
        "retryable": True,
        "remedy": {
            "kind": "retry",
            "command": retry_command,
            "description": "Fix the blocking problem, then run apply again.",
        },
        "context": {"blocked_by": blocked_by},
    }


def derive_status(block: Mapping[str, Any], retry_command: str = DEFAULT_RETRY_COMMAND) -> tuple[str, dict[str, Any] | None]:
    """The status of one block and its error, from the facts (HO-STAT-01, HO-STAT-07).

    ``failed`` when the block was not attempted or has an error; ``pending`` when the platform part is
    done and an app-side condition is open; ``created`` when something changed; else ``reused``.
    """
    if not block.get("attempted", True):
        return "failed", _not_attempted(str(block.get("blocked_by", "an earlier step")), retry_command)
    if block.get("error"):
        return "failed", dict(block["error"])
    if block.get("waiting_for"):
        return "pending", None
    if block.get("changes"):
        return "created", None
    return "reused", None


def derive_result(statuses: list[str], exit_code: int, errors: list[dict[str, Any]]) -> dict[str, Any]:
    """The run summary (HO-TOP-02). No sections means ``succeeded`` with zero counts."""
    counts = Counter(statuses)
    if counts["failed"] == 0:
        status = "succeeded"
    elif counts["failed"] == len(statuses):
        status = "failed"
    else:
        status = "partial"
    return {
        "status": status,
        "exit_code": exit_code,
        "counts": {k: counts[k] for k in ("created", "reused", "pending", "failed")},
        "errors": sorted(errors, key=lambda e: e["code"]),
    }


def _sorted_lists(section: str, data: dict[str, Any]) -> dict[str, Any]:
    """Sort the lists whose order is part of the contract (HO-FILE-06)."""
    out = dict(data)
    keyed = {
        "applications": lambda x: x["name"],
        "buckets": lambda x: x["purpose"],
        "secret_refs": lambda x: (x["path"], x["field"]),
        "app_secret_refs": lambda x: (x["path"], x["field"]),
        "operator_refs": lambda x: x["path"],
        "ready_checks": lambda x: x["id"],
    }
    for key, fn in keyed.items():
        if isinstance(out.get(key), list):
            out[key] = sorted(out[key], key=fn)
    if section == "sso" and isinstance(out.get("roles"), list):
        out["roles"] = sorted(out["roles"])
    return out


def _section(name: str, block: Mapping[str, Any], retry_command: str) -> dict[str, Any]:
    status, error = derive_status(block, retry_command)
    out: dict[str, Any] = {"status": status}
    attempted = block.get("attempted", True)
    out["changes"] = sorted(block.get("changes") or [], key=lambda c: c["resource"])
    if error is not None:
        out["error"] = error
    if status == "pending":
        out["waiting_for"] = dict(block["waiting_for"])
    data = _sorted_lists(name, block.get("data") or {}) if attempted and not block.get("error") else {}
    for field in _section_fields(name):  # schema order (HO-FILE-06)
        if field in data:
            out[field] = data[field]
    extra = [k for k in data if k not in out]
    for key in extra:  # unknown keys are kept so the schema, not the builder, rejects them
        out[key] = data[key]
    if block.get("warnings"):
        out["warnings"] = sorted(block["warnings"], key=lambda w: w["path"])
    if block.get("notes"):
        out["notes"] = sorted((_note(n, name) for n in block["notes"]), key=lambda n: n["id"])
    return out


def _platform_entry(name: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"availability": entry["availability"]}
    out.update(entry.get("data") or {})
    if entry.get("remedy"):
        out["remedy"] = dict(entry["remedy"])
    if entry.get("notes"):
        out["notes"] = sorted((_note(n, f"platform.{name}") for n in entry["notes"]), key=lambda n: n["id"])
    return out


def build(facts: Mapping[str, Any], generated_at: str) -> dict[str, Any]:
    """Build the artefact from facts. Pure. Raises :class:`HandoffError` on an unusable facts document.

    The result is NOT validated here; call :func:`validate` (the writer does) so a violation is
    reported as one, with its pointer.
    """
    try:
        retry = (facts.get("run") or {}).get("retry_command") or DEFAULT_RETRY_COMMAND
        blocks = facts.get("blocks") or {}
        unknown = sorted(set(blocks) - set(SECTION_ORDER))
        if unknown:
            raise HandoffError(f"unknown block {unknown[0]!r}")
        services = {name: _section(name, blocks[name], retry) for name in SECTION_ORDER if name in blocks}
        platform = {name: _platform_entry(name, facts["platform"][name]) for name in PLATFORM_ORDER if name in facts["platform"]}
        run = facts["run"]
        return {
            "schema_version": ARTEFACT_SCHEMA_VERSION,
            "generated_at": generated_at,
            "slug": facts["slug"],
            "vlan_id": facts["vlan_id"],
            "environment": facts["environment"],
            "platform_domain": facts["platform_domain"],
            "manifest": dict(facts["manifest"]),
            "result": derive_result([s["status"] for s in services.values()], run["exit_code"], list(run.get("errors") or [])),
            "services": services,
            "platform": platform,
        }
    except KeyError as exc:
        raise HandoffError(f"the facts have no {exc.args[0]!r}") from None


def validate(document: Mapping[str, Any]) -> list[str]:
    """Violations of the artefact schema, as ``<pointer>: <message>`` lines, in a stable order."""
    errors = sorted(_VALIDATOR.iter_errors(document), key=lambda e: [str(p) for p in e.absolute_path])
    return ["/" + "/".join(str(p) for p in e.absolute_path) + f": {e.message[:160]}" for e in errors]


# --- Writer (HO-FILE-05 to HO-FILE-09, HO-SEC-07, HO-NFR-05) --------------------------------------------

#: The file mode (HO-SEC-07). Set with ``fchmod`` so the umask does not change it.
FILE_MODE = 0o644
LOG = logging.getLogger("consumer_handoff")
HEADER_LINES = (
    "# GENERATED by the manifest apply. Edits are lost on the next run.",
    "# artefact schema_version: {version}",
    "# yaml-language-server: $schema={schema_ref}",
)


class HandoffWriteError(Exception):
    """The file was not written. ``reason`` is ``schema``, ``io`` or ``platform_index_missing`` (error ``handoff_write_failed``)."""

    def __init__(self, reason: str, detail: str):
        super().__init__(f"handoff_write_failed ({reason}): {detail}")
        self.reason = reason
        self.detail = detail


class _PlainDumper(yaml.SafeDumper):
    """Plain YAML only: no anchors or aliases, even when two values are the same object (HO-FILE-09)."""

    def ignore_aliases(self, data: Any) -> bool:  # noqa: D401
        return True


def emit_yaml(document: Mapping[str, Any], schema_ref: str | None = None) -> str:
    """The file text: three comment lines, then the document in its own key order (HO-FILE-06, 08, 09)."""
    ref = schema_ref or os.path.relpath(SCHEMA_PATH, Path("infra") / "projects" / str(document.get("slug", "x")))
    header = "\n".join(HEADER_LINES).format(version=document["schema_version"], schema_ref=ref)
    body = yaml.dump(
        json.loads(json.dumps(document)),  # plain dict/list/str/int/bool/None only
        Dumper=_PlainDumper,
        default_flow_style=False,
        sort_keys=False,
        allow_unicode=True,
        width=100000,
    )
    return f"{header}\n{body}"


def write_atomic(path: str | os.PathLike[str], document: Mapping[str, Any]) -> Path:
    """Validate, then write the whole file atomically (HO-TOP-06, HO-FILE-05, HO-FILE-07).

    The content goes to a temporary file in the same directory, is flushed and synced, gets mode
    :data:`FILE_MODE`, then is renamed over the target. On any failure the previous file stays and no
    temporary file is left. Raises :class:`HandoffWriteError`.
    """
    target = Path(path)
    problems = validate(document)
    if problems:
        raise HandoffWriteError("schema", "; ".join(problems[:3]))
    text = emit_yaml(document, os.path.relpath(SCHEMA_PATH, target.resolve().parent))
    tmp_name = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".consumer-handoff.", suffix=".tmp", dir=target.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fchmod(handle.fileno(), FILE_MODE)
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
    except OSError as exc:
        raise HandoffWriteError("io", f"{type(exc).__name__}: {exc.strerror or exc}") from exc
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    counts = document["result"]["counts"]
    LOG.info(
        "handoff written: path=%s status=%s created=%d reused=%d pending=%d failed=%d",
        target, document["result"]["status"], counts["created"], counts["reused"], counts["pending"], counts["failed"],
    )
    return target


# --- Banner (HO-FILE-10) --------------------------------------------------------------------------------

RULE = "=" * 60


def _endpoint(ep: Mapping[str, Any]) -> str:
    return f"{ep['host']}:{ep['port']}"


def _failure_line(name: str, section: Mapping[str, Any]) -> str:
    err = section["error"]
    context = err.get("context") or {}
    tail = f" (blocked by {context['blocked_by']})" if err["code"] == "not_attempted" and "blocked_by" in context else ""
    return f"{name}: failed, {err['code']}{tail}"


def render_banner(document: Mapping[str, Any]) -> list[str]:
    """The completion banner as lines. A pure function of the artefact: same document, same lines.

    Secrets appear by path and name only. A reference whose state is not ``present`` shows its state
    as it is (``absent`` or ``not_verified``), never as stored (fix-handoff-banner-openbao-path-honesty).
    Only an ``app_readable`` reference is named as readable by the app.
    """
    services = document.get("services") or {}
    result = document["result"]
    lines = [
        RULE,
        f"Consumer onboarding for project '{document['slug']}': {result['status']} (exit {result['exit_code']})",
        RULE,
        f"Project:            {document['slug']}",
        f"VLAN:               {document['vlan_id']}",
        f"Environment:        {document['environment']}",
        "Sections:           " + ", ".join(f"{k} {v}" for k, v in result["counts"].items()),
    ]
    db = services.get("database")
    if db and db["status"] != "failed":
        refs = [r for r in db.get("secret_refs", []) if r.get("app_readable")]
        lines.append(f"Database:           {_endpoint(db['endpoint'])} ({db['engine']}, private)")
        for ref in refs:
            lines.append(f"DB credentials:     {ref['path']} field {ref['field']} - {ref['state']} (by name only, never shown)")
    sso = services.get("sso")
    if sso and sso["status"] != "failed":
        names = ", ".join(a["name"] for a in sso["applications"])
        lines.append(f"SSO applications:   {names}  (org {sso['org']['name']})")
        org_id = sso["org"].get("id")
        lines.append(f"SSO org id:         {org_id} (scope {sso['org']['scope']})" if org_id else "SSO org id:         not reported by this run")
        for app in sso["applications"]:
            lines.append(f"SSO client:         {app['name']}: {app['app_type']}, client id {app.get('client_id') or 'not reported'}")
    sec = services.get("secrets")
    if sec and sec["status"] != "failed":
        lines.append(f"Secrets policy:     {sec['policy']} ; AppRole {sec['approle']['role']}")
        cred = sec.get("credential")
        if cred:
            lines.append(f"Credential files:   {cred['role_id_file']} and {cred['secret_id_file']} (staged: {str(cred['staged']).lower()})")
    obj = services.get("object_storage")
    if obj and obj["status"] != "failed":
        lines.append("Object storage:     " + ", ".join(b["name"] for b in obj["buckets"]) + f" (region {obj['region']}, path-style)")
        for ref in (r for r in obj.get("secret_refs", []) if r.get("app_readable", True)):
            lines.append(f"S3 credentials:     {ref['path']} field {ref['field']} - {ref['state']} (by name only, never shown)")
    wl = services.get("workload")
    if wl and wl["status"] != "failed":
        lines.append(f"Workload:           {wl['hostname']} at {wl['address']} (ready: {str(wl['ready']).lower()})")
    exp = services.get("expose")
    if exp and exp["status"] != "failed":
        suffix = " (pending: waiting for the app to answer)" if exp["status"] == "pending" else ""
        lines.append(f"Ingress (expose):   {exp['url']}{suffix}")
    failed = [(n, services[n]) for n in SECTION_ORDER if n in services and services[n]["status"] == "failed"]
    for err in result.get("errors", []):
        lines.append(f"Run error:          {err['code']}: {err['message']}")
    if failed:
        lines.append("")
        lines.append("Failed sections:")
        lines += [f"  {_failure_line(n, s)}" for n, s in failed]
    lines += ["", f"Handoff file:       infra/projects/{document['slug']}/consumer-handoff.yml", RULE]
    return lines


# --- status --update-handoff (manifest-apply-entrypoint AP-EXP-05, HO-STAT-04) ----------------------------------------------------


def promote_expose(document: Mapping[str, Any], probe_status: int, checked_at: str, generated_at: str,
                   pending_statuses: tuple[int, ...] = (-1, 404, 502, 503, 504)) -> dict[str, Any]:
    """A copy of the artefact with only ``services.expose.status``, ``waiting_for``, ``generated_at`` and the run summary recomputed.

    Every other key is unchanged. ``expose`` is ``pending`` while the probe gives a pending status, else ``reused`` (the route was
    created by an earlier apply). Only an ``expose`` section in ``pending``, ``created`` or ``reused`` can be promoted. The caller
    validates the result before it writes it.
    """
    out = json.loads(json.dumps(document))
    expose = (out.get("services") or {}).get("expose")
    if expose is None or expose.get("status") not in ("pending", "reused", "created"):
        raise HandoffError("the handoff has no expose section that a probe can promote")
    order = list(expose.keys())
    if probe_status in pending_statuses:
        expose["status"] = "pending"
        expose["waiting_for"] = {"condition": "app_health",
                                 "observed": {"result": "no_router_or_path" if probe_status == 404 else "backend_not_answering",
                                              "http_status": probe_status},
                                 "checked_at": checked_at}
        if "waiting_for" not in order:
            order.insert(order.index("changes") + 1 if "changes" in order else 1, "waiting_for")
    else:
        expose["status"] = "created" if expose.get("changes") else "reused"
        expose.pop("waiting_for", None)
    out["services"]["expose"] = {k: expose[k] for k in order if k in expose}
    out["generated_at"] = generated_at
    result = out["result"]
    out["result"] = derive_result([s["status"] for s in out["services"].values()], result["exit_code"], list(result.get("errors") or []))
    return out


def refresh_credential(document: Mapping[str, Any], issued_at: str, ttl_seconds: int, generated_at: str) -> dict[str, Any]:
    """A copy of the artefact with only ``credential.secret_id.issued_at``, ``expires_at`` and ``generated_at`` changed (HO-CRED-07)."""
    from datetime import datetime, timedelta, timezone

    out = json.loads(json.dumps(document))
    credential = ((out.get("services") or {}).get("secrets") or {}).get("credential")
    if not credential or "secret_id" not in credential:
        raise HandoffError("the handoff has no staged credential to update")
    issued = datetime.strptime(issued_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    credential["secret_id"]["issued_at"] = issued_at
    credential["secret_id"]["expires_at"] = (issued + timedelta(seconds=int(ttl_seconds))).strftime("%Y-%m-%dT%H:%M:%SZ")
    out["generated_at"] = generated_at
    return out


# --- Command line ---------------------------------------------------------------------------------------


def _load_yaml(path: str) -> Any:
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def main(argv: list[str] | None = None) -> int:
    """``build`` (facts to file), ``validate`` (file against the schema), ``banner`` (file to text)."""
    parser = argparse.ArgumentParser(prog="consumer_handoff", description="Build, validate or print the consumer handoff artefact.")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="Build the artefact from a facts file and write it atomically.")
    b.add_argument("--facts", required=True, help="Facts document (JSON or YAML).")
    b.add_argument("--out", required=True, help="Target path, infra/projects/<slug>/consumer-handoff.yml.")
    b.add_argument("--generated-at", required=True, help="RFC 3339 UTC timestamp for generated_at.")
    v = sub.add_parser("validate", help="Validate a handoff file against the schema.")
    v.add_argument("file")
    n = sub.add_parser("banner", help="Print the completion banner of a handoff file.")
    n.add_argument("file")
    r = sub.add_parser("refresh-credential", help="Update only the credential times of a handoff file (refresh-credential).")
    r.add_argument("file")
    r.add_argument("--issued-at", required=True)
    r.add_argument("--ttl", type=int, required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stderr)
    try:
        if args.command == "build":
            document = build(_load_yaml(args.facts), args.generated_at)
            write_atomic(args.out, document)
            return 0
        document = _load_yaml(args.file)
        if args.command == "refresh-credential":
            if validate(document):
                print("error: the handoff file does not match its schema; run apply", file=sys.stderr)
                return 2
            write_atomic(args.file, refresh_credential(document, args.issued_at, args.ttl, args.issued_at))
            return 0
        if args.command == "validate":
            problems = validate(document)
            for line in problems:
                print(line)
            print("VALID" if not problems else "INVALID")
            return 1 if problems else 0
        problems = validate(document)
        if problems:
            print("INVALID: " + problems[0], file=sys.stderr)
            return 1
        print("\n".join(render_banner(document)))
        return 0
    except HandoffWriteError as exc:
        print(str(exc), file=sys.stderr)
        return 1 if exc.reason == "schema" else 2
    except (HandoffError, OSError, yaml.YAMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
