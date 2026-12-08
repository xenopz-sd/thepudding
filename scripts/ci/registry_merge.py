#!/usr/bin/env python3
"""Merge passed registration merge requests from a pipeline on ``main`` (slice S15b, AP-REG-04, AP-REG-05; decision D3 (a)).

Runs only in the scheduled ``registry:merge`` job on the protected ``main`` branch, so the protected variable ``REGISTRY_MERGE_TOKEN``
never reaches a pipeline that a merge request can edit. For every open merge request from ``onboard/*`` or ``ledger/*`` into ``main``
this job does NOT trust the request's own pipeline definition. It:

1. requires the request's head pipeline to have succeeded for the current head sha;
2. fetches that sha and runs ``consumer_registry_gate.py`` from ``main`` (trusted code) against the current ``main``;
3. merges with the gated sha, so a later push is refused by GitLab.

A request that fails any step stays open and is reported. Every rule is in the gate module. The token is sent in a header and never printed.
"""
from __future__ import annotations
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping

REQUIRED = ("CI_API_V4_URL", "CI_PROJECT_ID", "REGISTRY_MERGE_TOKEN")
BRANCH_PREFIXES = ("onboard/", "ledger/")
TARGET = "main"


def api_caller(env: Mapping[str, str], opener: Callable = urllib.request.urlopen) -> Callable[[str, str, Any], Any]:
    base = f"{env['CI_API_V4_URL'].rstrip('/')}/projects/{urllib.parse.quote(env['CI_PROJECT_ID'], safe='')}"

    def call(method: str, path: str, body: Any = None) -> Any:
        request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                         headers={"PRIVATE-TOKEN": env["REGISTRY_MERGE_TOKEN"], "Content-Type": "application/json"})
        with opener(request, timeout=30) as response:  # noqa: S310 (the https URL of the CI server)
            raw = response.read()
            return json.loads(raw) if raw else None
    return call


def run_gate(sha: str) -> bool:
    """Fetch the branch head and run the gate of THIS checkout (main) against the current target."""
    for args in (["fetch", "--no-tags", "origin", TARGET], ["fetch", "--no-tags", "origin", sha]):
        if subprocess.run(["git", *args], check=False).returncode != 0:  # noqa: S603, S607
            return False
    return subprocess.run([sys.executable, "scripts/installer/consumer_registry_gate.py", "--target-ref", f"origin/{TARGET}",  # noqa: S603
                           "--head-ref", sha], check=False).returncode == 0


def merge_passed(call: Callable[[str, str, Any], Any], gate: Callable[[str], bool] = run_gate) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {"merged": [], "skipped": []}
    query = f"/merge_requests?state=opened&target_branch={TARGET}&per_page=100"
    for listed in call("GET", query) or []:
        if not str(listed.get("source_branch", "")).startswith(BRANCH_PREFIXES):
            continue
        # The list endpoint omits head_pipeline (found live, AT-LV-08): read each request on its own.
        mr = call("GET", f"/merge_requests/{listed['iid']}") or listed
        name = f"!{mr['iid']} {mr.get('source_branch')}"
        sha = mr.get("sha") or ""
        pipeline = mr.get("head_pipeline") or {}
        reason = None
        if not str(mr.get("source_branch", "")).startswith(BRANCH_PREFIXES) or mr.get("source_project_id") != mr.get("target_project_id"):
            continue
        if mr.get("draft") or mr.get("has_conflicts"):
            reason = "draft or conflicts"
        elif pipeline.get("status") != "success" or pipeline.get("sha") != sha:
            reason = "pipeline not successful for the current sha"
        elif not gate(sha):
            reason = "gate failed"
        if reason:
            result["skipped"].append(f"{name}: {reason}")
            continue
        try:
            call("PUT", f"/merge_requests/{mr['iid']}/merge", {"sha": sha, "should_remove_source_branch": True})
            result["merged"].append(name)
        except urllib.error.HTTPError as exc:
            result["skipped"].append(f"{name}: GitLab refused the merge ({exc.code})")
    return result


def main(env: Mapping[str, str] = os.environ) -> int:
    missing = [n for n in REQUIRED if not env.get(n)]
    if missing:
        print(f"registry_merge: missing variable(s): {', '.join(missing)}", file=sys.stderr)
        return 1
    if env.get("CI_COMMIT_BRANCH") != TARGET:
        print("registry_merge: runs only on the main branch", file=sys.stderr)
        return 1
    try:
        result = merge_passed(api_caller(env))
    except urllib.error.URLError as exc:
        print(f"registry_merge: GitLab unavailable ({getattr(exc, 'code', 'network')})", file=sys.stderr)
        return 1
    for line in result["merged"]:
        print("merged", line)
    for line in result["skipped"]:
        print("left open", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
