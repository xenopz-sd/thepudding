#!/usr/bin/env python3
"""The secret references an app can read, from the effective manifest (consumer-handoff-artifact HO-SCR-04).

One pure function, ``app_secret_refs``, lists every reference the project's app may read through the
``openbao-agent`` sidecar: the DB connection URL, the S3 key pair, and the client secret of each
``confidential-web`` application. The same list feeds the sidecar mappings (the ready guest, slice S10)
and the handoff section ``secrets.app_secret_refs`` (slice S12), so the two cannot differ.

Only paths, field names and environment variable names are produced. No value is read or returned.
"""
from __future__ import annotations
import argparse
import json
import re
import sys
from typing import Any, Mapping
__all__ = ["app_secret_refs", "agent_mappings", "main"]
_ENV_SAFE = re.compile(r"[^A-Z0-9]+")


def _env_suffix(name: str) -> str:
    return _ENV_SAFE.sub("_", name.upper()).strip("_")


def app_secret_refs(effective: Mapping[str, Any], slug: str) -> list[dict[str, Any]]:
    """Every app-readable reference of the effective manifest, sorted by (path, field) (HO-FILE-06).

    Each entry has ``purpose``, ``path`` (the API path ``secret/data/<slug>/...``), ``field``, ``env``,
    ``kv_subpath`` (the part after ``secret/data/<slug>/``), ``app_readable`` and ``app_name`` for the
    OIDC entries. Version 1 of the manifest and version 2 give the same list.
    """
    refs: list[dict[str, Any]] = []
    if effective.get("database") is not None:
        refs.append({"purpose": "connection_url", "path": f"secret/data/{slug}/db", "field": "database_url",
                     "env": "DATABASE_URL", "kv_subpath": "db", "app_readable": True})
    if effective.get("object_storage") is not None:
        for purpose, field, env in (("s3_access_key_id", "access_key_id", "AWS_ACCESS_KEY_ID"),
                                    ("s3_secret_access_key", "secret_access_key", "AWS_SECRET_ACCESS_KEY")):
            refs.append({"purpose": purpose, "path": f"secret/data/{slug}/s3", "field": field, "env": env,
                         "kv_subpath": "s3", "app_readable": True})
    sso = effective.get("sso")
    if sso is not None:
        apps = [a for a in (sso.get("app_registrations") or []) if a.get("app_type") == "confidential-web"]
        for app in apps:
            name = app["name"]
            env = "OIDC_CLIENT_SECRET" if len(apps) == 1 else f"OIDC_CLIENT_SECRET_{_env_suffix(name)}"
            refs.append({"purpose": "client_secret", "path": f"secret/data/{slug}/oidc/{name}", "field": "client_secret",
                         "env": env, "kv_subpath": f"oidc/{name}", "app_readable": True, "app_name": name})
    return sorted(refs, key=lambda r: (r["path"], r["field"]))


def agent_mappings(refs: list[Mapping[str, Any]]) -> list[dict[str, str]]:
    """The ``openbao_agent_secret_mappings`` entries for these references (HO-SCR-05)."""
    return [{"kv_subpath": r["kv_subpath"], "kv_field": r["field"], "env_key": r["env"]} for r in refs]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="consumer_secret_refs", description="List the app-readable secret references.")
    parser.add_argument("command", choices=["refs", "mappings"])
    parser.add_argument("--slug", required=True)
    parser.add_argument("--stdin", action="store_true", required=True, help="Read the effective manifest as JSON from stdin.")
    args = parser.parse_args(argv)
    try:
        effective = json.load(sys.stdin)
        if not isinstance(effective, dict):
            raise ValueError("the effective manifest must be a JSON object")
        refs = app_secret_refs(effective, args.slug)
    except (ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(agent_mappings(refs) if args.command == "mappings" else refs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
