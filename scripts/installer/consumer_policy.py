#!/usr/bin/env python3
"""Operator policy for the Consumer_Manifest: reserved names, uniqueness, quotas, gating.

Feature: manifest-v2-contract (MC-SEC-01 to MC-SEC-09, MC-PLT-04; design "Policy").

The policy is OPERATOR data, ``infra/platform-foundation/consumer-policy.yaml``, validated by
``consumer-policy.schema.json``. A manifest cannot change it. A missing, unparsable or invalid
policy raises :class:`PolicyError`; the validator reports ``policy_unavailable`` and accepts no
manifest (fail closed).

Pure except for :func:`load_policy` (one file read) and :func:`scan_siblings` (reads the sibling
manifests under a projects directory). Nothing here writes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

import consumer_substitution
from consumer_findings import Finding, dotted, make_finding

__all__ = [
    "POLICY_SCHEMA_PATH",
    "DEFAULT_POLICY_PATH",
    "DEFAULT_PROJECTS_DIR",
    "LOOPBACK_HOSTS",
    "PolicyError",
    "Policy",
    "Sibling",
    "load_policy",
    "scan_siblings",
    "evaluate",
]

_INSTALLER_DIR = Path(__file__).resolve().parent
POLICY_SCHEMA_PATH = _INSTALLER_DIR / "consumer-policy.schema.json"
_REPO_ROOT = _INSTALLER_DIR.parents[1]
DEFAULT_POLICY_PATH = _REPO_ROOT / "infra" / "platform-foundation" / "consumer-policy.yaml"
DEFAULT_PROJECTS_DIR = _REPO_ROOT / "infra" / "projects"

#: Hosts that never collide: a developer's own machine.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})

#: Policy quota key -> the dotted name the findings use (``context.quota``).
QUOTA_NAMES = {
    "allowed_tiers": "allowed_tiers",
    "workload_count": "workload.count",
    "object_storage_buckets": "object_storage.buckets",
    "sso_app_registrations": "sso.app_registrations",
    "sso_roles": "sso.roles",
    "sso_redirect_uris_per_app": "sso.redirect_uris_per_app",
    "secrets_workload_token_max_ttl": "secrets.workload_token_max_ttl",
    "secrets_secret_id_ttl": "secrets.secret_id_ttl",
}

_POLICY_SCHEMA = json.loads(POLICY_SCHEMA_PATH.read_text(encoding="utf-8"))


class PolicyError(Exception):
    """The policy file is missing, unparsable, invalid, or does not know the environment.

    ``reason`` is short and holds no file content: only a keyword and a pointer.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


#: Registrations per UTC day when the policy file does not say (AP-REG-07).
DEFAULT_MAX_PER_DAY = 10


@dataclass(frozen=True)
class Policy:
    """A loaded policy."""

    reserved_names: tuple[str, ...]
    quotas: Mapping[str, Any]
    environments: Mapping[str, Any]
    #: Registration limits (manifest-apply-entrypoint AP-REG-07). Absent in the file means the default.
    registration: Mapping[str, Any] = field(default_factory=lambda: {"max_per_day": DEFAULT_MAX_PER_DAY})

    def for_registration_gate(self) -> "Policy":
        """The same policy without the environment-gated rules (AP-REG-04 rule 6, OI-3).

        The gate runs on no cluster, so it has no environment: ``dev_flag_denied`` is evaluated at apply, against the control
        node's ``PLATFORM_ENVIRONMENT``. Every environment of the returned policy denies nothing and has the BASE quotas only,
        so an environment override can neither widen nor narrow the gate.
        """
        bare = {name: {"denied_features": []} for name in self.environments}
        return Policy(self.reserved_names, self.quotas, bare, self.registration)

    def denied_features(self, environment: str) -> frozenset[str]:
        return frozenset(self._env(environment)["denied_features"])

    def quotas_for(self, environment: str) -> dict[str, Any]:
        """The base quotas with the environment's overrides applied."""
        return {**self.quotas, **self._env(environment).get("quotas", {})}

    def _env(self, environment: str) -> Mapping[str, Any]:
        try:
            return self.environments[environment]
        except KeyError:
            raise PolicyError(f"unknown environment {environment!r}") from None


def load_policy(path: str | Path) -> Policy:
    """Read and validate the policy file. Raises :class:`PolicyError` on any problem."""
    import yaml

    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise PolicyError("the policy file is missing or unreadable") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        raise PolicyError("the policy file is not valid YAML") from None
    errors = sorted(Draft202012Validator(_POLICY_SCHEMA).iter_errors(data), key=lambda e: list(map(str, e.absolute_path)))
    if errors:
        first = errors[0]
        where = "/" + "/".join(str(p) for p in first.absolute_path)
        raise PolicyError(f"the policy file breaks its schema ({first.validator} at {where})")
    registration = {"max_per_day": DEFAULT_MAX_PER_DAY, **(data.get("registration") or {})}
    return Policy(tuple(data["reserved_names"]), data["quotas"], data["environments"], registration)


# --- Sibling projects -------------------------------------------------------


@dataclass(frozen=True)
class Sibling:
    """What another project's manifest claims: its expose host label and the hosts it uses."""

    slug: str
    expose_host: str | None
    hosts: frozenset[str]  # lower-case host names: expose FQDN, website bucket hosts, redirect hosts


def _hostname(uri: str) -> str | None:
    try:
        host = urlsplit(uri).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def _sibling_claims(data: dict[str, Any], platform_domain: str | None) -> Sibling | None:
    slug = data.get("slug")
    if not isinstance(slug, str):
        return None
    expose = data.get("expose") if isinstance(data.get("expose"), dict) else {}
    host = None
    if expose.get("enabled") is True:
        raw = expose.get("host")
        host = (raw if isinstance(raw, str) else slug).lower()
    hosts: set[str] = set()
    if host and platform_domain:
        hosts.add(f"{host}.{platform_domain}")
    storage = data.get("object_storage") if isinstance(data.get("object_storage"), dict) else {}
    if platform_domain and isinstance(storage.get("website"), list):
        for purpose in storage["website"]:
            if isinstance(purpose, str):
                hosts.add(f"proj-{slug}-{purpose}.web.{platform_domain}".lower())
    variables = {"slug": slug, "platform_domain": platform_domain, "expose.host": host}
    sso = data.get("sso") if isinstance(data.get("sso"), dict) else {}
    for reg in sso.get("app_registrations") or []:
        for uri in (reg.get("redirect_uris") or []) if isinstance(reg, dict) else []:
            if not isinstance(uri, str):
                continue
            resolved, problems = consumer_substitution.resolve(uri, variables)
            name = None if problems else _hostname(resolved)
            if name and name not in LOOPBACK_HOSTS:
                hosts.add(name)
    return Sibling(slug, host, frozenset(hosts))


def scan_siblings(
    projects_dir: str | Path, own_slug: str, platform_domain: str | None
) -> tuple[list[Sibling], list[Finding]]:
    """Read every other project's manifest. Unparsable ones become warnings, never errors (MC-SEC-03)."""
    import yaml

    siblings: list[Sibling] = []
    warnings: list[Finding] = []
    root = Path(projects_dir)
    if not root.is_dir():
        return siblings, warnings
    for directory in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_")):
        manifest = directory / "consumer-manifest.yml"
        if not manifest.is_file():
            continue
        try:
            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            data = None
            warnings.append(
                make_finding(
                    "yaml_syntax", "", f"The manifest of project directory {directory.name!r} could not be read, so it was skipped.",
                    "fix that manifest", {"sibling": directory.name}, severity="warning",
                )
            )
            continue
        if not isinstance(data, dict):
            warnings.append(
                make_finding(
                    "not_a_mapping", "", f"The manifest of project directory {directory.name!r} is not a mapping, so it was skipped.",
                    "fix that manifest", {"sibling": directory.name}, severity="warning",
                )
            )
            continue
        claims = _sibling_claims(data, platform_domain)
        if claims is not None and claims.slug != own_slug:
            siblings.append(claims)
    return siblings, warnings


# --- Evaluation --------------------------------------------------------------


def _at_or_above(findings: list[Finding], ptr: str) -> bool:
    """A policy rule is skipped when the field itself or its container already has an ERROR.

    Warnings never skip a rule: ``schema_version_missing`` sits at the document root, and treating it as
    an error above every field would switch the whole policy off for a version 1 manifest.
    """
    return any(
        f.severity == "error" and (f.path == "" or f.path == ptr or ptr.startswith(f.path + "/")) for f in findings
    )


def _quota(code_findings: list[Finding], quota: str, ptr: str, limit: Any, actual: Any, environment: str, text: str) -> None:
    code_findings.append(
        make_finding(
            "quota_exceeded",
            ptr,
            f"{text} exceeds the limit of {limit}.",
            f"reduce to {limit} or ask the operator to raise the quota",
            {"quota": quota, "limit": limit, "actual": actual, "environment": environment},
        )
    )


def evaluate(
    document: dict[str, Any],
    found: list[Finding],
    resolved: Mapping[str, str],
    *,
    policy: Policy,
    environment: str,
    platform_domain: str | None,
    siblings: list[Sibling],
    ttl_defaults: Mapping[str, int],
) -> list[Finding]:
    """Evaluate every policy rule against a manifest that has no structural problem at the field.

    ``found`` are the findings so far; a rule whose field already has a finding is skipped so one
    mistake does not cascade (MC-XF-03). Returns policy-class findings only.
    """
    out: list[Finding] = []
    reserved = {r.lower() for r in policy.reserved_names}
    limits = policy.quotas_for(environment)
    slug = document.get("slug")
    slug_ok = isinstance(slug, str) and not _at_or_above(found, "/slug")

    # MC-SEC-02: a reserved slug, because the default host is the slug.
    if slug_ok and slug.lower() in reserved:
        out.append(
            make_finding(
                "reserved_name", "/slug", f"Slug {slug!r} is reserved for a platform service.",
                f"choose another name; reserved: {', '.join(policy.reserved_names)}", {"reserved": list(policy.reserved_names)},
            )
        )

    # MC-SEC-01 and MC-SEC-03: the expose host.
    expose = document.get("expose")
    if isinstance(expose, dict) and expose.get("enabled") is True and slug_ok:
        raw = expose.get("host")
        if isinstance(raw, str) and not _at_or_above(found, "/expose/host"):
            host = raw.lower()
            if host in reserved:
                out.append(
                    make_finding(
                        "reserved_name", "/expose/host", f"Host label {raw!r} is reserved for a platform service.",
                        f"choose another name; reserved: {', '.join(policy.reserved_names)}", {"reserved": list(policy.reserved_names)},
                    )
                )
            for other in siblings:
                if other.expose_host == host:
                    out.append(
                        make_finding(
                            "host_collision", "/expose/host", f"Host {raw!r} is already used by project {other.slug!r}.",
                            f'choose another host; "{raw}" belongs to project {other.slug}', {"conflicts_with": other.slug},
                        )
                    )
                    break

    # MC-SEC-04: redirect hosts are neither a reserved platform host nor another project's host.
    sso = document.get("sso")
    regs = sso.get("app_registrations") if isinstance(sso, dict) else None
    if isinstance(regs, list):
        for i, reg in enumerate(regs):
            uris = reg.get("redirect_uris") if isinstance(reg, dict) else None
            if not isinstance(uris, list):
                continue
            for j, raw in enumerate(uris):
                ptr = f"/sso/app_registrations/{i}/redirect_uris/{j}"
                if not isinstance(raw, str) or _at_or_above(found, ptr) or any(f.path == ptr and f.severity == 'error' for f in found):
                    continue
                name = _hostname(resolved.get(ptr, raw))
                if not name or name in LOOPBACK_HOSTS:
                    continue
                if platform_domain and any(name == f"{r}.{platform_domain}" for r in reserved):
                    out.append(
                        make_finding(
                            "reserved_name", ptr, f"Redirect host {name!r} is a reserved platform host.",
                            f"choose another name; reserved: {', '.join(policy.reserved_names)}", {"reserved": list(policy.reserved_names)},
                        )
                    )
                    continue
                for other in siblings:
                    if name in other.hosts:
                        out.append(
                            make_finding(
                                "redirect_host_collision", ptr, f"Redirect host {name!r} belongs to project {other.slug!r}.",
                                "use a host that belongs to this project", {"conflicts_with": other.slug},
                            )
                        )
                        break

    # MC-SEC-05: quotas.
    allowed = set(limits["allowed_tiers"])
    for block in ("database", "workload"):
        tier = document.get(block, {}).get("tier") if isinstance(document.get(block), dict) else None
        ptr = f"/{block}/tier"
        if isinstance(tier, str) and not _at_or_above(found, ptr) and tier not in allowed:
            out.append(
                make_finding(
                    "quota_exceeded", ptr, f"Tier {tier!r} is not allowed here; allowed: {sorted(allowed)}.",
                    f"use one of {sorted(allowed)} or ask the operator to raise the quota",
                    {"quota": "allowed_tiers", "limit": sorted(allowed), "actual": tier, "environment": environment},
                )
            )
    workload = document.get("workload")
    count = workload.get("count") if isinstance(workload, dict) else None
    if isinstance(count, int) and not isinstance(count, bool) and not _at_or_above(found, "/workload/count"):
        if count > limits["workload_count"]:
            _quota(out, "workload.count", "/workload/count", limits["workload_count"], count, environment, f"workload.count {count}")
    storage = document.get("object_storage")
    buckets = storage.get("buckets") if isinstance(storage, dict) else None
    if isinstance(buckets, list) and not _at_or_above(found, "/object_storage/buckets"):
        if len(buckets) > limits["object_storage_buckets"]:
            _quota(out, "object_storage.buckets", "/object_storage/buckets", limits["object_storage_buckets"], len(buckets),
                   environment, f"The bucket count {len(buckets)}")
    if isinstance(regs, list) and not _at_or_above(found, "/sso/app_registrations"):
        if len(regs) > limits["sso_app_registrations"]:
            _quota(out, "sso.app_registrations", "/sso/app_registrations", limits["sso_app_registrations"], len(regs),
                   environment, f"The app registration count {len(regs)}")
        for i, reg in enumerate(regs):
            uris = reg.get("redirect_uris") if isinstance(reg, dict) else None
            ptr = f"/sso/app_registrations/{i}/redirect_uris"
            if isinstance(uris, list) and not _at_or_above(found, ptr) and len(uris) > limits["sso_redirect_uris_per_app"]:
                _quota(out, "sso.redirect_uris_per_app", ptr, limits["sso_redirect_uris_per_app"], len(uris), environment,
                       f"The redirect URI count {len(uris)}")
    roles = sso.get("roles") if isinstance(sso, dict) else None
    if isinstance(roles, list) and not _at_or_above(found, "/sso/roles") and len(roles) > limits["sso_roles"]:
        _quota(out, "sso.roles", "/sso/roles", limits["sso_roles"], len(roles), environment, f"The role count {len(roles)}")
    secrets = document.get("secrets")
    if isinstance(secrets, dict):
        for field, key in (("workload_token_max_ttl", "secrets_workload_token_max_ttl"), ("secret_id_ttl", "secrets_secret_id_ttl")):
            ptr = f"/secrets/{field}"
            value = secrets.get(field, ttl_defaults.get(field))
            if isinstance(value, int) and not isinstance(value, bool) and not _at_or_above(found, ptr) and value > limits[key]:
                _quota(out, QUOTA_NAMES[key], ptr if field in secrets else "/secrets", limits[key], value, environment,
                       f"{field} {value}")

    # MC-SEC-06: environment gating of features a manifest may request.
    denied = policy.denied_features(environment)
    def deny(feature: str, ptr: str) -> None:
        out.append(
            make_finding(
                "dev_flag_denied", ptr, f"{feature} is not allowed in the {environment} environment.",
                "remove the flag or apply against a dev environment", {"feature": feature, "environment": environment},
            )
        )
    if "dev_mode" in denied and isinstance(regs, list):
        for i, reg in enumerate(regs):
            ptr = f"/sso/app_registrations/{i}/dev_mode"
            if isinstance(reg, dict) and reg.get("dev_mode") is True and not _at_or_above(found, ptr):
                deny("dev_mode", ptr)
    policy_block = sso.get("login_policy") if isinstance(sso, dict) else None
    if "allow_register" in denied and isinstance(policy_block, dict) and policy_block.get("allow_register") is True:
        if not _at_or_above(found, "/sso/login_policy/allow_register"):
            deny("allow_register", "/sso/login_policy/allow_register")
    website = storage.get("website") if isinstance(storage, dict) else None
    if "website" in denied and isinstance(website, list) and website and not _at_or_above(found, "/object_storage/website"):
        deny("website", "/object_storage/website")
    return out
