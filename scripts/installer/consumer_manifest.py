#!/usr/bin/env python3
"""Consumer_Manifest validator: the contract's structure stage and CLI.

Feature: manifest-v2-contract (MC-VER, MC-CAN, MC-SCH, MC-OUT, MC-XF, MC-NFR;
``.kiro/specs/manifest-v2-contract/``). Earlier feature: project-consumer-onboarding
(Requirements 1.2 to 1.7), whose first-offender wrapper :func:`validate_manifest` is kept.

The contract lives in data:

- ``consumer-manifest.schema.json`` is authoritative for structure: types, enums,
  patterns, bounds, defaults, required sets and closed objects (MC-SCH-02, MC-SCH-03).
  The constants exported below (``SLUG_RE``, ``DATABASE_ENGINES``, ...) are READ from that
  file at import. This module holds no second copy of them.
- ``consumer-validation-result.schema.json`` is the result document and the stable
  error-code catalogue (see :mod:`consumer_findings`).

The validator is a pipeline that COLLECTS findings instead of stopping at the first
(MC-OUT-01): load (YAML, source positions, duplicate keys at every depth), version, structure
(the JSON Schema, each failed keyword mapped to a stable code), then the Python rules for what
a schema cannot say. This slice implements the rules that were already enforced before the
contract (default role in roles, unique role keys, token TTL order, bucket name length,
website subset of buckets). Derivation, substitution, the new cross-field rules and policy
arrive in later slices of ``implementation-plan.md``.

Offline and side-effect free (MC-NFR-01): the CLI reads the manifest file and writes
stdout and stderr only. Importable without Ansible (MC-NFR-03); PyYAML and ``jsonschema``
are the only third-party imports.

Per ``testing-strategy.md`` "Verification Scope", a change to the signatures, return types or
raised exceptions below is a shared-symbol change: it needs a repo-wide caller search and the
FULL offline suite. The old entry point :func:`validate_manifest` keeps its signature and its
exception (a thin wrapper over the pipeline).

Invoke the offline ``--check`` surface via the venv binary by absolute path, e.g.::

    ~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \\
      --check infra/projects/<slug>/consumer-manifest.yml [--format json]
"""

from __future__ import annotations

import argparse
import ast
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, ValidationError, validators

import consumer_derivation
import consumer_policy
import consumer_substitution
from consumer_findings import (
    Finding,
    Result,
    dotted,
    make_finding,
    pointer,
    render_json,
    render_text,
    split_pointer,
)

__all__ = [
    "ManifestValidationError",
    "SCHEMA_PATH",
    "SCHEMA",
    "SUPPORTED_SCHEMA_VERSIONS",
    "TOP_LEVEL_KEYS",
    "CONSUMABLE_SERVICE_KEYS",
    "DATABASE_ENGINES",
    "DATABASE_TIERS",
    "WORKLOAD_TIERS",
    "APP_TYPES",
    "AUTH_METHODS",
    "SLUG_RE",
    "SSO_ROLE_KEY_RE",
    "DEFAULT_PROJECT_ROLE_ASSERTION",
    "EXPOSE_TLS_MODES",
    "EXPOSE_HOST_LABEL_RE",
    "EXPOSE_HEALTH_PATH_RE",
    "EXPOSE_HEALTH_PATH_MAX",
    "OBJECT_STORAGE_PURPOSE_RE",
    "OBJECT_STORAGE_KEYS",
    "ENVIRONMENTS",
    "DEFAULT_ENVIRONMENT",
    "validate_document",
    "validate_text",
    "validate_manifest",
    "main",
]


class ManifestValidationError(ValueError):
    """Raised by :func:`validate_manifest` when a manifest fails validation.

    A subclass of :class:`ValueError`. The message is the FIRST finding's message, in
    source order (the first offending field or service entry, Requirements 1.6, 1.7).
    """


# --- The schema, and the constants read from it (MC-SCH-03) --------------

SCHEMA_PATH = Path(__file__).resolve().with_name("consumer-manifest.schema.json")
SCHEMA: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

_PROPS: dict[str, Any] = SCHEMA["properties"]


def _py_pattern(pattern: str) -> str:
    """Turn an ECMA-262 style anchored pattern into a Python one.

    In Python ``$`` also matches before a trailing newline, so ``abc\\n`` would pass a
    ``^[a-z]+$`` pattern. A final ``$`` becomes ``\\Z`` so a newline cannot slip into a
    value that reaches a command line or a path (MC-SEC-08).
    """
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        return pattern[:-1] + r"\Z"
    return pattern


def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(_py_pattern(pattern))


#: Contract versions this validator supports (the schema's ``enum``; MC-VER-02).
SUPPORTED_SCHEMA_VERSIONS: tuple[int, ...] = tuple(_PROPS["schema_version"]["enum"])

#: Every permitted top-level key, in schema order (MC-CAN-02).
TOP_LEVEL_KEYS: tuple[str, ...] = tuple(_PROPS)

#: The consumable service blocks: every top-level key except ``schema_version`` and ``slug``.
CONSUMABLE_SERVICE_KEYS: tuple[str, ...] = tuple(
    k for k in _PROPS if k not in ("schema_version", "slug")
)

#: The keys that were permitted before ``schema_version`` existed (kept for existing callers).
_ALLOWED_TOP_LEVEL_KEYS: tuple[str, ...] = ("slug",) + CONSUMABLE_SERVICE_KEYS

#: The slug rule (MC-CAN-03): the schema pattern plus the schema's length limit, as one regex.
_SLUG_SCHEMA = _PROPS["slug"]
SLUG_RE = re.compile(
    "^(?=.{1,%d}\\Z)%s" % (_SLUG_SCHEMA["maxLength"], _py_pattern(_SLUG_SCHEMA["pattern"])[1:])
)

DATABASE_ENGINES: tuple[str, ...] = tuple(_PROPS["database"]["properties"]["engine"]["enum"])
DATABASE_TIERS: tuple[str, ...] = tuple(_PROPS["database"]["properties"]["tier"]["enum"])
WORKLOAD_TIERS: tuple[str, ...] = tuple(_PROPS["workload"]["properties"]["tier"]["enum"])
EXPOSE_TLS_MODES: tuple[str, ...] = tuple(_PROPS["expose"]["properties"]["tls"]["enum"])

_APP_REG = _PROPS["sso"]["properties"]["app_registrations"]["items"]["properties"]
APP_TYPES: tuple[str, ...] = tuple(_APP_REG["app_type"]["enum"])
AUTH_METHODS: tuple[str, ...] = tuple(_APP_REG["auth_method"]["enum"])

SSO_ROLE_KEY_RE = _compile(SCHEMA["$defs"]["roleKey"]["pattern"])
DEFAULT_PROJECT_ROLE_ASSERTION: bool = _PROPS["sso"]["properties"]["project_role_assertion"]["default"]

EXPOSE_HOST_LABEL_RE = _compile(_PROPS["expose"]["properties"]["host"]["pattern"])
EXPOSE_HEALTH_PATH_RE = _compile(_PROPS["expose"]["properties"]["health_path"]["pattern"])
EXPOSE_HEALTH_PATH_MAX: int = _PROPS["expose"]["properties"]["health_path"]["maxLength"]

_OBJECT_STORAGE = _PROPS["object_storage"]["properties"]
OBJECT_STORAGE_PURPOSE_RE = _compile(_OBJECT_STORAGE["buckets"]["items"]["pattern"])
OBJECT_STORAGE_KEYS: tuple[str, ...] = tuple(_OBJECT_STORAGE)

#: S3 bucket-name length limit.
_BUCKET_NAME_MAX = 63

#: ZITADEL's auto-created project roles, which onboarding keeps when ``sso.roles`` is omitted.
_SSO_DEFAULT_ROLE_VOCABULARY = ("admin", "member", "viewer")

#: The environments a run may evaluate. ``prod`` is the default and the strictest (MC-SEC-09).
ENVIRONMENTS = ("dev", "ci", "acc", "prod")
DEFAULT_ENVIRONMENT = "prod"


# --- JSON Schema validator: strict integers, newline-safe patterns -------


def _is_strict_integer(_checker: Any, instance: Any) -> bool:
    """An integer is a Python ``int`` and not a ``bool`` or a float such as ``2.0``."""
    return isinstance(instance, int) and not isinstance(instance, bool)


def _pattern_keyword(validator: Any, pattern: str, instance: Any, schema: Any):
    if validator.is_type(instance, "string") and not re.search(_py_pattern(pattern), instance):
        yield ValidationError(f"{instance!r} does not match {pattern!r}")


_SchemaValidator = validators.extend(
    Draft202012Validator,
    validators={"pattern": _pattern_keyword},
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", _is_strict_integer),
)
_VALIDATOR = _SchemaValidator(SCHEMA)


# --- Findings: construction helpers --------------------------------------


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dict):
        return "mapping"
    if isinstance(value, list):
        return "list"
    return type(value).__name__


#: JSON Schema type names as the documentation says them.
_HUMAN_TYPE = {"object": "mapping", "array": "list"}


def _bound_text(keyword: str, limit: Any) -> str:
    return {
        "minimum": f">= {limit}",
        "maximum": f"<= {limit}",
        "exclusiveMinimum": f"> {limit}",
        "exclusiveMaximum": f"< {limit}",
    }[keyword]


def _length_text(keyword: str, limit: Any) -> str:
    return {
        "minLength": "must not be shorter than %s character(s)" % limit,
        "maxLength": "must not be longer than %s character(s)" % limit,
        "minItems": "must hold at least %s item(s)" % limit,
        "maxItems": "must hold at most %s item(s)" % limit,
    }[keyword]


def _first_sentence(schema: dict[str, Any]) -> str:
    """The first sentence of a field's schema description, for a readable message."""
    text = str(schema.get("description", "")).strip()
    return text.split(". ")[0].rstrip(".") + "." if text else "see the schema."


def _unique_findings(error: ValidationError, base: str) -> list[Finding]:
    """One ``duplicate_value`` per repeated item, at the SECOND occurrence."""
    out: list[Finding] = []
    seen: dict[str, int] = {}
    for i, item in enumerate(error.instance):
        key = json.dumps(item, sort_keys=True, default=str)
        if key in seen:
            first = pointer([*split_pointer(base), seen[key]])
            here = pointer([*split_pointer(base), i])
            out.append(
                make_finding(
                    "duplicate_value",
                    here,
                    f"Field '{dotted(here)}' repeats the entry at '{dotted(first)}'.",
                    "remove the repeated entry",
                    {"first": first},
                )
            )
        else:
            seen[key] = i
    return out


def _map_error(error: ValidationError) -> list[Finding]:
    """Map one failed JSON Schema keyword to stable findings (design "Keyword to code mapping")."""
    keyword = error.validator
    base = pointer(error.absolute_path)
    field = dotted(base)
    if keyword == "type":
        expected = error.validator_value
        names = expected if isinstance(expected, list) else [expected]
        expected_text = " or ".join(_HUMAN_TYPE.get(n, n) for n in names)
        return [
            make_finding(
                "type_mismatch",
                base,
                f"Field '{field}' must be a {expected_text}, got {_type_name(error.instance)}.",
                f"use a value of type {expected_text}",
                {"expected": expected, "actual": _type_name(error.instance)},
            )
        ]
    if keyword == "required":
        match = re.match(r"^(.*) is a required property$", error.message)
        key = ast.literal_eval(match.group(1)) if match else str(error.validator_value)
        here = pointer([*error.absolute_path, key])
        return [
            make_finding(
                "required_missing",
                here,
                f"Field '{dotted(here)}' is required.",
                f'add "{key}"',
                {"key": key},
            )
        ]
    if keyword == "additionalProperties":
        allowed = list(error.schema.get("properties", {}))
        out = []
        for key in sorted((k for k in error.instance if k not in allowed), key=str):
            here = pointer([*error.absolute_path, key])
            out.append(
                make_finding(
                    "unknown_key",
                    here,
                    f"Key '{dotted(here)}' is not allowed (unknown key).",
                    f'remove "{key}" or check the spelling; allowed keys: {", ".join(allowed)}',
                    {"allowed": allowed},
                )
            )
        return out
    if keyword in ("enum", "const"):
        allowed = list(error.validator_value) if keyword == "enum" else [error.validator_value]
        return [
            make_finding(
                "enum_violation",
                base,
                f"Field '{field}' must be one of {allowed}, got {error.instance!r}.",
                f"use one of {allowed}",
                {"allowed": allowed, "actual": error.instance},
            )
        ]
    if keyword == "pattern":
        pattern = error.validator_value
        return [
            make_finding(
                "pattern_violation",
                base,
                f"Field '{field}' does not match the required pattern: {_first_sentence(error.schema)}",
                f"value must match {pattern}",
                {"pattern": pattern},
            )
        ]
    if keyword in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        bound = _bound_text(keyword, error.validator_value)
        return [
            make_finding(
                "range_violation",
                base,
                f"Field '{field}' must be {bound}, got {error.instance}.",
                f"value must be {bound}",
                {"limit": error.validator_value, "actual": error.instance},
            )
        ]
    if keyword in ("minLength", "maxLength", "minItems", "maxItems"):
        return [
            make_finding(
                "length_violation",
                base,
                f"Field '{field}' {_length_text(keyword, error.validator_value)}.",
                f"value {_length_text(keyword, error.validator_value)}",
                {"limit": error.validator_value},
            )
        ]
    if keyword == "uniqueItems":
        return _unique_findings(error, base)
    raise RuntimeError(f"JSON Schema keyword {keyword!r} has no stable error code (MC-SCH-04)")


def _structure_findings(document: dict[str, Any]) -> list[Finding]:
    """Run the schema and map every failure. A type error hides the other findings at and below it."""
    found: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    for error in _VALIDATOR.iter_errors(document):
        for finding in _map_error(error):
            ident = (finding.code, finding.path)
            if ident not in seen:
                seen.add(ident)
                found.append(finding)
    mismatched = [f.path for f in found if f.code == "type_mismatch"]
    return [
        f
        for f in found
        if f.code == "type_mismatch" or not any(f.path == p or f.path.startswith(p + "/") for p in mismatched)
    ]


# --- Python rules: what a schema cannot say -------------------------------


class _Ctx:
    """What a rule reads: the working document, the findings so far, and resolved strings."""

    def __init__(self, document: dict[str, Any], found: list[Finding], resolved: dict[str, str], version: int):
        self.document = document
        self.found = found
        self.resolved = resolved
        self.version = version


def _blocked(findings: list[Finding], *pointers: str) -> bool:
    """True when a finding sits at, above or below one of ``pointers`` (the rule is skipped).

    Skipping avoids a cascade of follow-on errors from one mistake (MC-XF-03).
    """
    for f in findings:
        for p in pointers:
            if f.path == "" or f.path == p or f.path.startswith(p + "/") or p.startswith(f.path + "/"):
                return True
    return False


def _at_or_above(findings: list[Finding], ptr: str) -> bool:
    """True when a finding sits at ``ptr`` or above it (the value itself or its container is wrong)."""
    return any(f.path == "" or f.path == ptr or ptr.startswith(f.path + "/") for f in findings)


def _valid_slug(ctx: _Ctx) -> str | None:
    slug = ctx.document.get("slug")
    return slug if isinstance(slug, str) and not _at_or_above(ctx.found, "/slug") else None


def _registrations(ctx: _Ctx):
    """Yield ``(index, mapping)`` for every well-formed application registration."""
    sso = ctx.document.get("sso")
    regs = sso.get("app_registrations") if isinstance(sso, dict) else None
    if isinstance(regs, list) and not _at_or_above(ctx.found, "/sso/app_registrations"):
        for i, reg in enumerate(regs):
            if isinstance(reg, dict):
                yield i, reg


def _role_keys(roles: Any) -> list[tuple[int, str]]:
    keys: list[tuple[int, str]] = []
    if isinstance(roles, list):
        for i, entry in enumerate(roles):
            key = entry if isinstance(entry, str) else entry.get("key") if isinstance(entry, dict) else None
            if isinstance(key, str):
                keys.append((i, key))
    return keys


def _rule_roles(ctx: _Ctx) -> list[Finding]:
    """XF-10 (unique role keys), XF-09 (default_role is one of the roles), XF-18 (assertion warning)."""
    sso = ctx.document.get("sso")
    if not isinstance(sso, dict):
        return []
    found = ctx.found
    out: list[Finding] = []
    if "roles" in sso and not _blocked([f for f in found if f.code == "type_mismatch"], "/sso/roles"):
        seen: dict[str, int] = {}
        for i, key in _role_keys(sso["roles"]):
            if key in seen:
                here = f"/sso/roles/{i}"
                first = f"/sso/roles/{seen[key]}"
                out.append(
                    make_finding(
                        "duplicate_value",
                        here,
                        f"Field '{dotted(here)}' duplicates role key '{key}'; keys must be unique.",
                        "remove the repeated entry",
                        {"first": first},
                    )
                )
            else:
                seen[key] = i
    default_role = sso.get("default_role")
    if isinstance(default_role, str) and not _blocked(found, "/sso/default_role", "/sso/roles"):
        roles = sso.get("roles")
        vocabulary = [k for _, k in _role_keys(roles)] if isinstance(roles, list) and roles else list(
            _SSO_DEFAULT_ROLE_VOCABULARY
        )
        if default_role not in vocabulary:
            out.append(
                make_finding(
                    "default_role_not_in_roles",
                    "/sso/default_role",
                    f"Field 'sso.default_role' {default_role!r} is not among the project's roles.",
                    f"add the role to sso.roles or choose one of {sorted(vocabulary)}",
                    {"allowed": sorted(vocabulary)},
                )
            )
    if (
        ctx.version >= 2
        and sso.get("project_role_assertion") is False
        and ("roles" in sso or isinstance(default_role, str))
        and not _blocked(found, "/sso/project_role_assertion")
    ):
        out.append(
            make_finding(
                "roles_not_asserted",
                "/sso/project_role_assertion",
                "project_role_assertion is false, so the declared roles never reach a token.",
                "set project_role_assertion: true or drop the role fields",
            )
        )
    return out


def _rule_names_unique(ctx: _Ctx) -> list[Finding]:
    """XF-15: application names are unique within the manifest."""
    out: list[Finding] = []
    seen: dict[str, int] = {}
    for i, reg in _registrations(ctx):
        name = reg.get("name")
        if not isinstance(name, str):
            continue
        if name in seen:
            here = f"/sso/app_registrations/{i}/name"
            out.append(
                make_finding(
                    "duplicate_value",
                    here,
                    f"Field '{dotted(here)}' repeats the application name {name!r}.",
                    "remove the repeated entry",
                    {"first": f"/sso/app_registrations/{seen[name]}/name"},
                )
            )
        else:
            seen[name] = i
    return out


def _derive(name: str, slug: str, sibling: dict[str, Any]) -> str | None:
    spec = consumer_derivation.DERIVED[name]
    source = slug if spec.source == "slug" else sibling.get(spec.source)
    if not isinstance(source, str):
        return None
    try:
        return spec.func(source)
    except ValueError:
        return None


def _locations(document: Any, tokens: tuple[str, ...], ptr: str = ""):
    """Yield ``(pointer, parent_mapping, key)`` for each place a schema path occurs in ``document``."""
    head, rest = tokens[0], tokens[1:]
    if head == "*":
        if isinstance(document, list):
            for i, item in enumerate(document):
                if rest:
                    yield from _locations(item, rest, f"{ptr}/{i}")
        return
    if not isinstance(document, dict):
        return
    if not rest:
        yield f"{ptr}/{head}", document, head
        return
    if head in document:
        yield from _locations(document[head], rest, f"{ptr}/{head}")


def _rule_derived_equality(ctx: _Ctx) -> list[Finding]:
    """XF-21, XF-26, MC-CAN-01: a derivable field, when written, equals its derived value."""
    slug = _valid_slug(ctx)
    if slug is None:
        return []
    out: list[Finding] = []
    for tokens, name in _DERIVED_LOCATIONS:
        spec = consumer_derivation.DERIVED[name]
        if not spec.must_equal:
            continue
        for ptr, parent, key in _locations(ctx.document, tokens):
            value = parent.get(key)
            if key not in parent or not isinstance(value, str) or _at_or_above(ctx.found, ptr):
                continue
            expected = _derive(name, slug, parent)
            if expected is None or value == expected:
                continue
            if name == "kv_path" and value == f"secret/{slug}":
                hint = "use the KV v2 API form secret/data/<slug>"
            else:
                hint = f"remove the field or set it to {expected}"
            out.append(
                make_finding(
                    "derived_value_mismatch",
                    ptr,
                    f"Field '{dotted(ptr)}' must equal the value derived from the slug, {expected!r}.",
                    hint,
                    {"expected": expected, "actual": value},
                )
            )
    return out


def _rule_auth_method(ctx: _Ctx) -> list[Finding]:
    """XF-14: ``auth_method`` is the one valid for the ``app_type``."""
    out: list[Finding] = []
    for i, reg in _registrations(ctx):
        app_type, method = reg.get("app_type"), reg.get("auth_method")
        ptr = f"/sso/app_registrations/{i}/auth_method"
        if app_type not in APP_TYPES or method not in AUTH_METHODS or _at_or_above(ctx.found, ptr):
            continue
        expected = _derive("auth_method", "", reg)
        if expected is not None and method != expected:
            out.append(
                make_finding(
                    "auth_method_mismatch",
                    ptr,
                    f"Field '{dotted(ptr)}' {method!r} does not fit app_type {app_type!r}.",
                    f"use auth_method {expected} for app_type {app_type}, or remove auth_method",
                    {"expected": expected, "app_type": app_type},
                )
            )
    return out


#: Characters that must never reach a command line, a template, a URL or a KV path (MC-SEC-08).
_UNSAFE_CHARS = re.compile(r"[\s{}$`'\"\\]")


def _redirect_problem(value: str, dev_mode: bool) -> tuple[str, str] | None:
    """Return ``(code, reason)`` when a resolved redirect URI is not acceptable (XF-13, MC-SEC-08)."""
    if _UNSAFE_CHARS.search(value):
        return "pattern_violation", "it contains whitespace, a brace, a dollar sign, a quote or a backslash"
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        return "redirect_uri_invalid", "it is not a well-formed URL"
    if parts.scheme not in ("https", "http") or not parts.hostname:
        return "redirect_uri_invalid", "it is not an absolute http(s) URL with a host"
    if "@" in parts.netloc:
        return "redirect_uri_invalid", "it carries userinfo"
    if "*" in parts.netloc:
        return "redirect_uri_invalid", "it carries a wildcard host"
    if parts.fragment or "#" in value:
        return "redirect_uri_invalid", "it carries a fragment"
    if parts.scheme == "http" and not dev_mode:
        return "redirect_uri_insecure_scheme", "it uses http and the registration is not in dev_mode"
    return None


def _rule_redirects(ctx: _Ctx) -> list[Finding]:
    """XF-11, XF-12, XF-13 and MC-SEC-08 on the RESOLVED redirect URIs."""
    out: list[Finding] = []
    for i, reg in _registrations(ctx):
        app_type = reg.get("app_type")
        if app_type not in APP_TYPES:
            continue
        ptr = f"/sso/app_registrations/{i}/redirect_uris"
        if _at_or_above(ctx.found, ptr):
            continue
        uris = reg.get("redirect_uris")
        if app_type == "api":
            if "redirect_uris" in reg:
                out.append(
                    make_finding(
                        "redirect_uris_not_applicable",
                        ptr,
                        "An api registration has no redirect flow, so redirect_uris is not allowed.",
                        "remove redirect_uris from an api registration",
                        {"app_type": app_type},
                    )
                )
            continue
        if not isinstance(uris, list) or not uris:
            out.append(
                make_finding(
                    "redirect_uris_required",
                    ptr,
                    f"A {app_type} registration needs at least one redirect URI.",
                    "add at least one https redirect URI",
                    {"app_type": app_type},
                )
            )
            continue
        for j, raw in enumerate(uris):
            here = f"{ptr}/{j}"
            if not isinstance(raw, str) or _at_or_above(ctx.found, here) or any(f.path == here for f in ctx.found):
                continue
            value = ctx.resolved.get(here, raw)
            problem = _redirect_problem(value, reg.get("dev_mode") is True)
            if problem is None:
                continue
            code, reason = problem
            hint = {
                "pattern_violation": "remove whitespace, braces, dollar signs, quotes and backslashes",
                "redirect_uri_invalid": "use an absolute https URL without fragment, userinfo or wildcard",
                "redirect_uri_insecure_scheme": "use https, or set dev_mode: true in a dev environment",
            }[code]
            context = {"resolved": value}
            if code == "pattern_violation":
                context["pattern"] = _UNSAFE_CHARS.pattern
            out.append(make_finding(code, here, f"Redirect URI is not acceptable: {reason}.", hint, context))
    return out


def _rule_token_ttl_order(ctx: _Ctx) -> list[Finding]:
    """XF-19: ``workload_token_ttl`` must not exceed ``workload_token_max_ttl``, defaults applied."""
    secrets = ctx.document.get("secrets")
    if not isinstance(secrets, dict):
        return []
    if _blocked(ctx.found, "/secrets/workload_token_ttl", "/secrets/workload_token_max_ttl"):
        return []
    props = _PROPS["secrets"]["properties"]
    ttl = secrets.get("workload_token_ttl", props["workload_token_ttl"]["default"])
    max_ttl = secrets.get("workload_token_max_ttl", props["workload_token_max_ttl"]["default"])
    if all(isinstance(v, int) and not isinstance(v, bool) for v in (ttl, max_ttl)) and ttl > max_ttl:
        field = "workload_token_ttl" if "workload_token_ttl" in secrets else "workload_token_max_ttl"
        return [
            make_finding(
                "token_ttl_order",
                f"/secrets/{field}",
                f"Field 'secrets.workload_token_ttl' ({ttl}) must be <= 'secrets.workload_token_max_ttl' ({max_ttl}).",
                "set workload_token_ttl <= workload_token_max_ttl",
                {"ttl": ttl, "max_ttl": max_ttl},
            )
        ]
    return []


def _rule_workload_chain(ctx: _Ctx) -> list[Finding]:
    """XF-06 (expose needs workload) and XF-08 (workload needs secrets, version 2 only)."""
    doc, out = ctx.document, []
    expose, workload = doc.get("expose"), doc.get("workload")
    workload_on = isinstance(workload, dict) and workload.get("enabled") is True
    if (
        isinstance(expose, dict)
        and expose.get("enabled") is True
        and not workload_on
        and not _blocked(ctx.found, "/workload", "/expose/enabled")
    ):
        out.append(
            make_finding(
                "expose_requires_workload",
                "/expose/enabled",
                "expose.enabled is true but no workload is enabled to receive the traffic.",
                "set workload.enabled: true or expose.enabled: false",
            )
        )
    if ctx.version >= 2 and workload_on and "secrets" not in doc and not _blocked(ctx.found, "/workload/enabled"):
        out.append(
            make_finding(
                "workload_requires_secrets",
                "/workload/enabled",
                "workload.enabled is true but there is no secrets block to stage the workload credential.",
                'add "secrets: {}"',
            )
        )
    return out


def _rule_object_storage(ctx: _Ctx) -> list[Finding]:
    """XF-24 (bucket name length) and XF-25 (website is a subset of buckets)."""
    document, found = ctx.document, ctx.found
    block = document.get("object_storage")
    if not isinstance(block, dict) or not isinstance(block.get("buckets"), list):
        return []
    out: list[Finding] = []
    slug = document.get("slug")
    purposes = [p for p in block["buckets"] if isinstance(p, str)]
    if isinstance(slug, str) and not _blocked(found, "/slug"):
        for i, purpose in enumerate(block["buckets"]):
            if isinstance(purpose, str) and len(f"proj-{slug}-{purpose}") > _BUCKET_NAME_MAX:
                here = f"/object_storage/buckets/{i}"
                out.append(
                    make_finding(
                        "bucket_name_too_long",
                        here,
                        f"Field '{dotted(here)}': bucket name 'proj-{slug}-{purpose}' exceeds {_BUCKET_NAME_MAX} characters.",
                        f"shorten the purpose or the slug; limit is {_BUCKET_NAME_MAX} characters",
                        {"name": f"proj-{slug}-{purpose}", "limit": _BUCKET_NAME_MAX},
                    )
                )
    website = block.get("website")
    if isinstance(website, list) and not _blocked(found, "/object_storage/buckets"):
        for i, purpose in enumerate(website):
            if isinstance(purpose, str) and purpose not in purposes:
                here = f"/object_storage/website/{i}"
                out.append(
                    make_finding(
                        "website_not_in_buckets",
                        here,
                        f"Field '{dotted(here)}' {purpose!r} is not one of object_storage.buckets.",
                        "add the purpose to object_storage.buckets",
                        {"buckets": purposes},
                    )
                )
    return out


_RULES = (
    _rule_derived_equality,
    _rule_auth_method,
    _rule_redirects,
    _rule_names_unique,
    _rule_roles,
    _rule_token_ttl_order,
    _rule_workload_chain,
    _rule_object_storage,
)


# --- Substitution stage (MC-SUB) -------------------------------------------

#: The variables a redirect URI may reference (MC-SUB-03), for hints.
_VARIABLES = ("slug", "platform_domain", "expose.host")
_REDIRECT_PTR = re.compile(r"^/sso/app_registrations/\d+/redirect_uris/\d+$")


def _string_leaves(node: Any, ptr: str = ""):
    if isinstance(node, str):
        yield ptr, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _string_leaves(value, ptr + "/" + str(key).replace("~", "~0").replace("/", "~1"))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _string_leaves(value, f"{ptr}/{i}")


def _substitution_stage(
    document: dict[str, Any], version: int, platform_domain: str | None, found: list[Finding]
) -> tuple[list[Finding], dict[str, str]]:
    """Resolve ``${...}`` in redirect URIs; reject it anywhere else. Returns findings and resolved strings."""
    out: list[Finding] = []
    resolved: dict[str, str] = {}
    slug = document.get("slug")
    slug_ok = isinstance(slug, str) and not _at_or_above(found, "/slug")
    expose = document.get("expose")
    expose_host = None
    if isinstance(expose, dict) and expose.get("enabled") is True and slug_ok:
        host = expose.get("host")
        expose_host = host if isinstance(host, str) and not _at_or_above(found, "/expose/host") else slug
    variables = {"slug": slug if slug_ok else None, "platform_domain": platform_domain, "expose.host": expose_host}
    for ptr, value in _string_leaves(document):
        if not consumer_substitution.contains_reference(value):
            continue
        if version < 2:
            out.append(
                make_finding(
                    "substitution_not_allowed",
                    ptr,
                    f"Field '{dotted(ptr)}' uses ${{...}}, which needs schema_version 2.",
                    "set schema_version: 2",
                )
            )
            continue
        if not _REDIRECT_PTR.match(ptr):
            out.append(
                make_finding(
                    "substitution_not_allowed",
                    ptr,
                    f"Field '{dotted(ptr)}' uses ${{...}}, which is only allowed in redirect_uris.",
                    "${…} is only allowed in sso.app_registrations[].redirect_uris",
                )
            )
            continue
        if not slug_ok:  # a bad slug is reported once; do not add follow-on errors (MC-XF-03)
            continue
        result, problems = consumer_substitution.resolve(value, variables)
        for problem in problems:
            if problem.kind == "malformed":
                out.append(
                    make_finding(
                        "pattern_violation",
                        ptr,
                        f"Field '{dotted(ptr)}' has a malformed ${{...}} reference.",
                        f"write ${{name}} with a name from: {', '.join(_VARIABLES)}",
                        {"pattern": consumer_substitution.NAME_RE.pattern, "variable": problem.name},
                    )
                )
            else:
                if problem.name == "platform_domain":
                    hint = "pass --platform-domain or set PLATFORM_DOMAIN in the cluster env file"
                elif problem.name == "expose.host":
                    hint = "set expose.enabled: true"
                else:
                    hint = f"allowed variables: {', '.join(_VARIABLES)}"
                reason = " because expose is not enabled" if problem.name == "expose.host" else ""
                out.append(
                    make_finding(
                        "undefined_variable",
                        ptr,
                        f"Variable '{problem.name}' is not defined{reason}.",
                        hint,
                        {"variable": problem.name},
                    )
                )
        if not problems:
            resolved[ptr] = result
    return out, resolved


# --- Effective manifest (MC-DER-07) -----------------------------------------


def _collect_derived(schema: dict[str, Any], tokens: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], str]]:
    """Every schema location that carries an ``x-derived`` annotation."""
    out: list[tuple[tuple[str, ...], str]] = []
    for name, prop in schema.get("properties", {}).items():
        here = (*tokens, name)
        if "x-derived" in prop:
            out.append((here, prop["x-derived"]))
        out += _collect_derived(prop, here)
        if isinstance(prop.get("items"), dict):
            out += _collect_derived(prop["items"], (*here, "*"))
    return out


_DERIVED_LOCATIONS = _collect_derived(SCHEMA)


def _apply_defaults(instance: Any, schema: dict[str, Any]) -> None:
    """Fill the schema ``default`` of every missing property of a block that is present."""
    if isinstance(instance, dict):
        props = schema.get("properties", {})
        for name, sub in props.items():
            if name not in instance and "default" in sub:
                instance[name] = copy.deepcopy(sub["default"])
        for name, value in instance.items():
            if isinstance(props.get(name), dict):
                _apply_defaults(value, props[name])
    elif isinstance(instance, list) and isinstance(schema.get("items"), dict):
        for item in instance:
            _apply_defaults(item, schema["items"])


def _build_effective(working: dict[str, Any], resolved: dict[str, str]) -> dict[str, Any]:
    """Defaults, derived values and resolved substitutions applied once, in the validator."""
    effective = copy.deepcopy(working)
    _apply_defaults(effective, SCHEMA)
    slug = effective["slug"]
    for tokens, name in _DERIVED_LOCATIONS:
        for _ptr, parent, key in _locations(effective, tokens):
            if key in parent:
                continue
            if name == "expose_host" and parent.get("enabled") is not True:
                continue
            value = _derive(name, slug, parent)
            if value is not None:
                parent[key] = value
    for ptr, value in resolved.items():
        node: Any = effective
        tokens = split_pointer(ptr)
        for tok in tokens[:-1]:
            node = node[int(tok)] if isinstance(node, list) else node[tok]
        node[int(tokens[-1])] = value
    return effective


# --- Source positions and ordering (MC-OUT-01) -----------------------------

Position = tuple[int, int]


def _dict_positions(data: Any) -> dict[str, Position]:
    """Positions for an already-parsed mapping: document order, as a pre-order counter."""
    positions: dict[str, Position] = {"": (0, 0)}
    counter = 0

    def walk(node: Any, ptr: str) -> None:
        nonlocal counter
        if isinstance(node, dict):
            for key, value in node.items():
                child = ptr + "/" + str(key).replace("~", "~0").replace("/", "~1")
                counter += 1
                positions[child] = (counter, 0)
                walk(value, child)
        elif isinstance(node, list):
            for i, value in enumerate(node):
                child = f"{ptr}/{i}"
                counter += 1
                positions[child] = (counter, 0)
                walk(value, child)

    walk(data, "")
    return positions


def _position(positions: dict[str, Position], path: str) -> Position:
    """The position of ``path``, or of its nearest ancestor that has one."""
    while path:
        if path in positions:
            return positions[path]
        path = path.rsplit("/", 1)[0]
    return positions.get("", (0, 0))


def _sorted(findings: list[Finding], positions: dict[str, Position]) -> list[Finding]:
    return sorted(findings, key=lambda f: (_position(positions, f.path), f.path, f.code))


# --- Pipeline ---------------------------------------------------------------


def validate_document(
    data: Any,
    positions: dict[str, Position] | None = None,
    *,
    environment: str = DEFAULT_ENVIRONMENT,
    load_findings: list[Finding] | None = None,
    platform_domain: str | None = None,
    policy: consumer_policy.Policy | None = None,
    projects_dir: str | Path | None = None,
) -> Result:
    """Validate a parsed manifest and return every finding (MC-OUT-01).

    Pure apart from the sibling scan: reads nothing and writes nothing unless ``policy`` is given,
    in which case the policy stage (reserved names, uniqueness, quotas, environment gating) runs
    and reads the sibling manifests under ``projects_dir`` (default ``infra/projects``).
    ``positions`` maps JSON pointers to source positions for ordering; without it the document
    order of the mapping is used. ``platform_domain`` is the value of ``${platform_domain}``
    (``None`` leaves it undefined).
    """
    findings: list[Finding] = list(load_findings or [])
    if not isinstance(data, dict):
        findings.append(
            make_finding(
                "not_a_mapping",
                "",
                f"The manifest must be a mapping, got {_type_name(data)}.",
                "start the file with key: value lines such as `slug: my-project`",
            )
        )
        return Result(0, environment, tuple(findings))
    if positions is None:
        positions = _dict_positions(data)

    # Version stage (MC-VER-01 to 03).
    version = 1
    working: dict[str, Any] = dict(data)
    if "schema_version" not in data:
        findings.append(
            make_finding(
                "schema_version_missing",
                "",
                "The manifest has no schema_version, so version 1 applies.",
                'add "schema_version: 2"',
            )
        )
        working["schema_version"] = 1
    else:
        raw = data["schema_version"]
        if isinstance(raw, bool) or not isinstance(raw, int):
            findings.append(
                make_finding(
                    "type_mismatch",
                    "/schema_version",
                    f"Field 'schema_version' must be of type integer, got {_type_name(raw)}.",
                    "use a value of type integer",
                    {"expected": "integer", "actual": _type_name(raw)},
                )
            )
            # Judge the rest by the newest contract: it has the fewest required fields, so one
            # wrong schema_version does not cascade into a list of "required" errors (MC-XF-03).
            version = max(SUPPORTED_SCHEMA_VERSIONS)
            working["schema_version"] = version
        elif raw not in SUPPORTED_SCHEMA_VERSIONS:
            findings.append(
                make_finding(
                    "schema_version_unsupported",
                    "/schema_version",
                    f"schema_version {raw} is not supported.",
                    f"use one of {list(SUPPORTED_SCHEMA_VERSIONS)}",
                    {"supported": list(SUPPORTED_SCHEMA_VERSIONS), "actual": raw},
                )
            )
            ordered = _sorted(findings, positions)
            return Result(
                raw, environment,
                tuple(f for f in ordered if f.severity == "error"),
                tuple(f for f in ordered if f.severity == "warning"),
            )
        else:
            version = raw

    structure = _structure_findings(working)
    substitution, resolved = _substitution_stage(working, version, platform_domain, structure)
    # A reference outside redirect_uris is one clear error, not also a pattern error.
    denied = {f.path for f in substitution if f.code == "substitution_not_allowed"}
    structure = [f for f in structure if not (f.code == "pattern_violation" and f.path in denied)]
    checked = [*structure, *substitution]
    findings.extend(checked)
    ctx = _Ctx(working, checked, resolved, version)
    for rule in _RULES:
        findings.extend(rule(ctx))
    if policy is not None:
        try:
            siblings, sibling_warnings = (
                consumer_policy.scan_siblings(projects_dir or consumer_policy.DEFAULT_PROJECTS_DIR, working["slug"], platform_domain)
                if isinstance(working.get("slug"), str) and not _at_or_above(checked, "/slug")
                else ([], [])
            )
            findings.extend(sibling_warnings)
            findings.extend(
                consumer_policy.evaluate(
                    working, [*checked, *findings], resolved,
                    policy=policy, environment=environment, platform_domain=platform_domain,
                    siblings=siblings,
                    ttl_defaults={k: v["default"] for k, v in _PROPS["secrets"]["properties"].items() if "default" in v},
                )
            )
        except consumer_policy.PolicyError as exc:
            findings.append(_policy_unavailable(exc.reason))

    ordered = _sorted(findings, positions)
    errors = tuple(f for f in ordered if f.severity == "error")
    warnings = tuple(f for f in ordered if f.severity == "warning")
    effective = _build_effective(working, resolved) if not errors else None
    return Result(version, environment, errors, warnings, effective)


def _policy_unavailable(reason: str) -> Finding:
    """The policy could not be used: nothing is accepted (MC-SEC-09)."""
    return make_finding(
        "policy_unavailable",
        "",
        f"The consumer policy cannot be used: {reason}.",
        "create or fix infra/platform-foundation/consumer-policy.yaml",
        {"reason": reason},
    )


# --- YAML load: source map and duplicate keys at every depth (MC-CAN-04) -------


def _scan_nodes(node: Any, ptr: str, positions: dict[str, Position], dupes: list[Finding], active: set[int]) -> None:
    """Walk the YAML node tree, recording positions and repeated mapping keys."""
    import yaml

    if id(node) in active:  # a recursive alias; the data walk below is finite
        return
    active.add(id(node))
    try:
        if isinstance(node, yaml.MappingNode):
            first_at: dict[str, str] = {}
            for key_node, value_node in node.value:
                if not isinstance(key_node, yaml.ScalarNode):
                    continue
                key = str(key_node.value)
                child = ptr + "/" + key.replace("~", "~0").replace("/", "~1")
                here = (key_node.start_mark.line + 1, key_node.start_mark.column + 1)
                if key in first_at:
                    scope = f"in '{dotted(ptr)}'" if ptr else "at the top level"
                    dupes.append(
                        make_finding(
                            "duplicate_key",
                            child,
                            f"Duplicate key '{key}' {scope}: it is defined more than once.",
                            "remove the repeated entry",
                            {"first": first_at[key]},
                        )
                    )
                else:
                    first_at[key] = child
                positions[child] = here
                _scan_nodes(value_node, child, positions, dupes, active)
        elif isinstance(node, yaml.SequenceNode):
            for i, item in enumerate(node.value):
                child = f"{ptr}/{i}"
                positions[child] = (item.start_mark.line + 1, item.start_mark.column + 1)
                _scan_nodes(item, child, positions, dupes, active)
    finally:
        active.discard(id(node))


def _load(text: str) -> tuple[Any, dict[str, Position], list[Finding], bool]:
    """Parse ``text``. Returns ``(data, positions, findings, fatal)``."""
    import yaml

    positions: dict[str, Position] = {"": (0, 0)}
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        context = {"line": mark.line + 1, "column": mark.column + 1} if mark else {}
        problem = getattr(exc, "problem", None) or "the document is not valid YAML"
        return None, positions, [
            make_finding(
                "yaml_syntax",
                "",
                f"The manifest is not valid YAML: {problem}.",
                "fix the YAML syntax at the reported line",
                context,
            )
        ], True
    dupes: list[Finding] = []
    if root is not None:
        _scan_nodes(root, "", positions, dupes, set())
    if data is None:
        data = {}
    return data, positions, dupes, False


def validate_text(
    text: str,
    *,
    environment: str = DEFAULT_ENVIRONMENT,
    platform_domain: str | None = None,
    policy: consumer_policy.Policy | None = None,
    projects_dir: str | Path | None = None,
) -> Result:
    """Validate manifest YAML text: load, then :func:`validate_document`."""
    data, positions, load_findings, fatal = _load(text)
    if fatal:
        return Result(0, environment, tuple(load_findings))
    return validate_document(
        data, positions, environment=environment, load_findings=load_findings,
        platform_domain=platform_domain, policy=policy, projects_dir=projects_dir,
    )


# --- Compatibility wrapper (MC-NFR-03) -------------------------------------


def validate_manifest(manifest: object) -> dict[str, Any]:
    """Validate an already-parsed manifest mapping; return it on accept.

    The original entry point (project-consumer-onboarding Task 2.1), kept for the unit and
    property tests and for in-process callers. It runs the same pipeline as the CLI and
    raises :class:`ManifestValidationError` with the FIRST finding's message. It is not a
    production gate: the CLI is.

    A duplicate top-level key cannot survive ``yaml.safe_load``; the legacy loader
    :func:`_load_yaml_detecting_duplicates` records it under ``_duplicate_top_level_keys``,
    which this function rejects naming the offender (Requirement 1.7).
    """
    if not isinstance(manifest, dict):
        raise ManifestValidationError(f"manifest must be a mapping, got {type(manifest).__name__}")
    dupes = manifest.get("_duplicate_top_level_keys")
    if dupes:
        offender = sorted(dupes)[0]
        raise ManifestValidationError(
            f"duplicate top-level service entry {offender!r} is not permitted; "
            "each service may be declared at most once (Requirement 1.7)."
        )
    data = {k: v for k, v in manifest.items() if k != "_duplicate_top_level_keys"}
    result = validate_document(data)
    if result.errors:
        raise ManifestValidationError(result.errors[0].message)
    return manifest


def _load_yaml_detecting_duplicates(text: str) -> dict[str, Any]:
    """Legacy loader for :func:`validate_manifest`: flags duplicate TOP-LEVEL keys.

    Kept so existing callers and tests keep working. The CLI does not use it: it finds
    duplicates at every depth through :func:`_load` (MC-CAN-04).
    """
    import yaml

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ManifestValidationError(f"manifest is not valid YAML: {exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ManifestValidationError(f"manifest root must be a mapping, got {type(data).__name__}")
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:  # pragma: no cover
        raise ManifestValidationError(f"manifest is not valid YAML: {exc}") from exc
    duplicates: set[str] = set()
    if isinstance(root, yaml.MappingNode):
        seen: set[str] = set()
        for key_node, _ in root.value:
            if isinstance(key_node, yaml.ScalarNode):
                if key_node.value in seen:
                    duplicates.add(key_node.value)
                seen.add(key_node.value)
    if duplicates:
        data["_duplicate_top_level_keys"] = duplicates
    return data


# --- CLI ------------------------------------------------------------------


class _UsageError(Exception):
    """Raised by the parser instead of exiting, so JSON mode can still print a result."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # type: ignore[override]
        raise _UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser."""
    parser = _Parser(
        prog="consumer_manifest.py",
        description=(
            "Validate a per-project Consumer_Manifest against the manifest-v2-contract. "
            "Offline and side-effect free: reads the file and reports every finding; never "
            "mutates infrastructure. Exit 0 = valid, 1 = invalid, 2 = could not run."
        ),
    )
    parser.add_argument("--check", metavar="PATH", required=True, help="Path to the consumer-manifest.yml.")
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="text (default): one line per finding and a VALID:/INVALID: summary. json: one document on stdout.",
    )
    parser.add_argument(
        "--environment",
        choices=ENVIRONMENTS,
        default=None,
        help=f"Environment to evaluate (default {DEFAULT_ENVIRONMENT}, the strictest).",
    )
    parser.add_argument(
        "--platform-domain",
        metavar="DOMAIN",
        default=None,
        help="Value of ${platform_domain} (default: PLATFORM_DOMAIN from --cluster-env-file). Never read from the manifest.",
    )
    parser.add_argument(
        "--cluster-env-file",
        metavar="PATH",
        default=None,
        help="Cluster env file; only PLATFORM_DOMAIN and PLATFORM_ENVIRONMENT are read from it.",
    )
    parser.add_argument(
        "--policy",
        metavar="PATH",
        default=None,
        help=f"Policy file (default {_display_path(consumer_policy.DEFAULT_POLICY_PATH)}).",
    )
    parser.add_argument(
        "--projects-dir",
        metavar="DIR",
        default=None,
        help=f"Directory of the other projects' manifests for the uniqueness checks (default {_display_path(consumer_policy.DEFAULT_PROJECTS_DIR)}).",
    )
    parser.add_argument(
        "--registration-gate",
        action="store_true",
        help="For the registration merge gate only: skip the environment-gated rules (dev_flag_denied) and environment quota "
        "overrides. The apply entry point and preflight never pass it.",
    )
    return parser


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def _resolve_inputs(args: argparse.Namespace) -> tuple[str | None, str, Finding | None]:
    """``(platform_domain, environment, stop)``: from the flags, else the cluster env file, else defaults.

    A flag wins over the file. The environment is ``prod`` when nothing names one (MC-SEC-09). ``stop``
    is a finding that ends the run (an unreadable or invalid input).
    """
    import cluster_env

    domain: str | None = None
    environment = args.environment
    try:
        env_file = cluster_env.load_env_file(args.cluster_env_file) if args.cluster_env_file is not None else {}
        if args.platform_domain is not None:
            domain = cluster_env.resolve_platform_domain({cluster_env.PLATFORM_DOMAIN_KEY: args.platform_domain})
        else:
            domain = cluster_env.resolve_platform_domain(env_file)
        if environment is None:
            environment = cluster_env.resolve_platform_environment(env_file)
    except cluster_env.EnvFileNotFoundError:
        return None, environment or DEFAULT_ENVIRONMENT, make_finding(
            "file_unreadable", "", "Cannot read the cluster env file.", "check the --cluster-env-file path"
        )
    except cluster_env.ValidationError as exc:
        key = "PLATFORM_ENVIRONMENT" if "PLATFORM_ENVIRONMENT" in str(exc) else "PLATFORM_DOMAIN"
        hint = "use dev, ci, acc or prod" if key == "PLATFORM_ENVIRONMENT" else "use a domain such as platform.example.test"
        return None, environment or DEFAULT_ENVIRONMENT, make_finding("usage_error", "", f"{key} is not valid.", hint)
    return domain, environment or DEFAULT_ENVIRONMENT, None


def _wants_json(argv: list[str]) -> bool:
    return any(a == "--format=json" for a in argv) or any(
        a == "--format" and i + 1 < len(argv) and argv[i + 1] == "json" for i, a in enumerate(argv)
    )


def _emit(result: Result, path: str, fmt: str) -> int:
    if fmt == "json":
        sys.stdout.write(render_json(result))
    else:
        out, err = render_text(result, path)
        sys.stdout.write(out)
        sys.stderr.write(err)
    return result.exit_code


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns the process exit code (MC-OUT-06).

    0 valid (warnings allowed), 1 invalid, 2 the validation could not run (including a missing
    or invalid policy), 3 every error is a policy denial.
    """
    args_list = list(sys.argv[1:] if argv is None else argv)
    try:
        args = build_parser().parse_args(args_list)
    except _UsageError as exc:
        result = Result(
            0,
            DEFAULT_ENVIRONMENT,
            (make_finding("usage_error", "", f"Bad command line: {exc}.", "run with --help"),),
        )
        return _emit(result, "", "json" if _wants_json(args_list) else "text")
    domain, environment, stop = _resolve_inputs(args)
    if stop is not None:
        return _emit(Result(0, environment, (stop,)), args.check, args.format)
    try:
        policy = consumer_policy.load_policy(args.policy or consumer_policy.DEFAULT_POLICY_PATH)
        policy.quotas_for(environment)  # an environment the policy does not know is policy_unavailable
        if args.registration_gate:
            policy = policy.for_registration_gate()
    except consumer_policy.PolicyError as exc:
        return _emit(Result(0, environment, (_policy_unavailable(exc.reason),)), args.check, args.format)
    try:
        text = Path(args.check).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        result = Result(
            0,
            environment,
            (
                make_finding(
                    "file_unreadable",
                    "",
                    f"Cannot read the manifest {args.check!r}: {exc.__class__.__name__}.",
                    "check the path and the file permissions",
                ),
            ),
        )
        return _emit(result, args.check, args.format)
    return _emit(
        validate_text(text, environment=environment, platform_domain=domain, policy=policy, projects_dir=args.projects_dir),
        args.check,
        args.format,
    )


if __name__ == "__main__":
    raise SystemExit(main())
