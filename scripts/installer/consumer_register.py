#!/usr/bin/env python3
"""Register a consumer project slug (manifest-apply-entrypoint AP-REG-01 to AP-REG-03, AP-REG-06, AP-REG-07, AP-REG-09).

``consumer_apply.py register --manifest PATH --cluster-env PATH [--wait SECONDS]`` validates the manifest offline, allocates the next VLAN
id against the CURRENT target branch, and opens a merge request from ``onboard/<slug>`` that holds exactly: one appended
``projects.yaml`` row, the derived ``host-indices.yaml`` rows, the manifest, and the ``_TEMPLATE/`` copy. The branch and the commit
are made through the GitLab API; the operator's working tree is not edited and nothing is pushed from it.

The slug and id logic is ``onboard_project.allocate`` and ``append_entry``, and the ledger rows are
``consumer_ledger.required_ledger_rows``: imported, never copied. Nothing here calls Terraform, Proxmox, OpenBao or ZITADEL.

Merging is the job of the ``registry:gate`` CI job and the project's merge settings. This module never merges and never reads the
merge-bot credential. The gate is required (slice S15b). The scheduled ``registry:merge`` job on ``main`` merges a request that passed; without that schedule a human merges it.
"""
from __future__ import annotations
import base64
import datetime as dt
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping
import yaml
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "infra" / "platform-foundation" / "scripts"))
import onboard_project  # noqa: E402
from netfoundation.derivation import VlanExhaustionError  # noqa: E402
import consumer_ledger  # noqa: E402
import consumer_registry_gate as gate  # noqa: E402
__all__ = ["GitLab", "RegistrationError", "register", "plan_commit", "MAX_ATTEMPTS"]
MAX_ATTEMPTS = 3
#: The merge-bot credential the gate uses. Named here only so a test can prove nothing reads it (AP-REG-05).
MERGE_BOT_VARIABLE = "REGISTRY_MERGE_TOKEN"
Transport = Callable[[str, str, Mapping[str, str], bytes | None], tuple[int, Any]]


class RegistrationError(Exception):
    """A registration that cannot proceed. ``code`` is one of the apply result codes; ``exit_code`` is 2, 3, 9 or 10."""

    def __init__(self, code: str, message: str, exit_code: int, **context: Any):
        super().__init__(message)
        self.code, self.exit_code, self.context = code, exit_code, {k: str(v)[:200] for k, v in context.items()}


def urllib_transport(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> tuple[int, Any]:
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 (https URL from the CI variable)
            raw = response.read()
            return response.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw.decode("utf-8", errors="replace")[:300]


class GitLab:
    """The few GitLab API calls ``register`` needs. The token is sent in a header and never logged or returned."""

    def __init__(self, env: Mapping[str, str], transport: Transport = urllib_transport):
        self.api = (env.get("CI_API_V4_URL") or "").rstrip("/")
        self.project = env.get("CI_PROJECT_ID") or ""
        token = env.get("GITLAB_TOKEN") or env.get("CI_JOB_TOKEN") or ""
        missing = [n for n, v in (("CI_API_V4_URL", self.api), ("CI_PROJECT_ID", self.project), ("GITLAB_TOKEN or CI_JOB_TOKEN", token)) if not v]
        if missing:
            raise RegistrationError("gitlab_unavailable", f"Missing GitLab variable(s): {', '.join(missing)}.", 2, missing=",".join(missing))
        self._headers = {"PRIVATE-TOKEN" if env.get("GITLAB_TOKEN") else "JOB-TOKEN": token, "Content-Type": "application/json"}
        self._transport = transport

    def _call(self, method: str, path: str, body: Any = None, ok=(200, 201)) -> Any:
        url = f"{self.api}/projects/{urllib.parse.quote(self.project, safe='')}{path}"
        status, data = self._transport(method, url, self._headers, None if body is None else json.dumps(body).encode())
        if status not in ok:
            raise RegistrationError("gitlab_unavailable", f"GitLab {method} {path.split('?')[0]} answered {status}.", 9, status=status)
        return data

    def raw(self, path: str, ref: str) -> bytes:
        data = self._call("GET", f"/repository/files/{urllib.parse.quote(path, safe='')}/raw?ref={urllib.parse.quote(ref)}")
        return data if isinstance(data, bytes) else (data.encode() if isinstance(data, str) else json.dumps(data).encode())

    def tree(self, path: str, ref: str) -> list[str]:
        files, page = [], 1
        while True:
            data = self._call("GET", f"/repository/tree?path={urllib.parse.quote(path)}&ref={urllib.parse.quote(ref)}&recursive=true&per_page=100&page={page}")
            files += [entry["path"] for entry in data if entry.get("type") == "blob"]
            if len(data) < 100:
                return sorted(files)
            page += 1

    def commit(self, branch: str, start: str, message: str, actions: list[dict[str, Any]]) -> Any:
        return self._call("POST", "/repository/commits", {"branch": branch, "start_branch": start, "force": True,
                                                            "commit_message": message, "actions": actions})

    def merge_request(self, branch: str, target: str, title: str, description: str) -> dict[str, Any]:
        found = self._call("GET", f"/merge_requests?state=opened&source_branch={urllib.parse.quote(branch)}&target_branch={urllib.parse.quote(target)}")
        if found:
            return self._call("PUT", f"/merge_requests/{found[0]['iid']}", {"title": title, "description": description})
        return self._call("POST", "/merge_requests", {"source_branch": branch, "target_branch": target, "title": title,
                                                       "description": description, "remove_source_branch": True})

    def merge_request_state(self, iid: int) -> dict[str, Any]:
        return self._call("GET", f"/merge_requests/{iid}")


def _template_files(gl: GitLab, target: str) -> list[str]:
    return [p for p in gl.tree(gate.TEMPLATE.rstrip("/"), target) if p.startswith(gate.TEMPLATE)]


def plan_commit(effective: Mapping[str, Any], manifest_text: bytes, registry: bytes, ledger: bytes, template: Mapping[str, bytes],
                today: dt.date) -> tuple[onboard_project.Allocation, list[dict[str, Any]]]:
    """The allocation and the commit actions. Pure apart from a temporary file that ``append_entry`` writes into."""
    parsed = yaml.safe_load(registry) or {}
    slug = effective["slug"]
    allocation = onboard_project.allocate(parsed, slug, today=today)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "projects.yaml"
        path.write_bytes(registry)
        new_registry = onboard_project.append_entry(path, allocation)
    rows = consumer_ledger.required_ledger_rows(dict(effective), allocation.vlan_id)
    new_ledger = ledger.decode("utf-8")
    if rows:
        if not new_ledger.endswith("\n"):
            new_ledger += "\n"
        new_ledger += consumer_ledger._render_rows_yaml(allocation.vlan_id, rows)  # the one renderer of ledger rows
    prefix = f"infra/projects/{slug}/"
    actions = [{"action": "update", "file_path": gate.REGISTRY, "content": new_registry},
               {"action": "update", "file_path": gate.LEDGER, "content": new_ledger},
               {"action": "create", "file_path": prefix + "consumer-manifest.yml", "content": manifest_text.decode("utf-8")}]
    for source, content in sorted(template.items()):
        actions.append({"action": "create", "file_path": prefix + source[len(gate.TEMPLATE):], "encoding": "base64",
                        "content": base64.b64encode(content).decode()})
    if not rows:
        actions = [a for a in actions if a["file_path"] != gate.LEDGER]
    return allocation, actions


def _registered_today(registry: bytes, today: dt.date) -> int:
    return sum(1 for r in (yaml.safe_load(registry) or {}).get("projects") or [] if str(r.get("onboarding_date")) == today.isoformat())


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)  # noqa: S603, S607


def update_checkout(repo: Path, target: str) -> tuple[bool, str]:
    """Fast-forward the local checkout to the merged target (AP-REG-09). Only on the target branch with a clean tree."""
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo).stdout.strip()
    dirty = _git(["status", "--porcelain", "--untracked-files=no"], repo).stdout.strip()
    command = f"git fetch origin {target} && git merge --ff-only origin/{target}"
    if branch != target or dirty:
        return False, command
    if _git(["fetch", "origin", target], repo).returncode != 0:
        return False, command
    # The manifest `register` was called with is untracked in the checkout and the merge brings the same path in, so git refuses to
    # fast-forward (found live, AT-LV-08). An untracked file that is byte-identical to the incoming one is removed first; any other
    # untracked file in the way stays, and the update is refused.
    incoming = [p for p in _git(["diff", "--name-only", "--no-renames", "HEAD", f"origin/{target}"], repo).stdout.splitlines() if p]
    tracked = set(_git(["ls-files"], repo).stdout.splitlines())
    in_the_way = [p for p in incoming if p not in tracked and (repo / p).is_file() and not (repo / p).is_symlink()]
    for path in in_the_way:
        theirs = subprocess.run(["git", "show", f"origin/{target}:{path}"], cwd=repo, capture_output=True, check=False)  # noqa: S603, S607
        if theirs.returncode != 0 or (repo / path).read_bytes() != theirs.stdout:
            return False, command
    for path in in_the_way:
        (repo / path).unlink()
    if _git(["merge", "--ff-only", f"origin/{target}"], repo).returncode != 0:
        return False, command
    return True, command


def _extend_ledger(effective: Mapping[str, Any], manifest_text: bytes, gl: GitLab, existing: Mapping[str, Any], ledger: bytes, *,
                   target: str, wait: float, sleep: Callable[[float], None], clock: Callable[[], float],
                   on_merged: Callable[[], tuple[bool, str]] | None) -> dict[str, Any]:
    """A registered slug: open a ``ledger/<slug>`` merge request when the manifest needs host-index rows the ledger lacks.

    The merge request holds only the missing rows (inserted into the slug's VLAN block, every other line kept) and the manifest when it
    differs from the committed one. With every row present nothing is opened. The ``registry:gate`` job checks it with its ledger rules.
    """
    slug, vlan = effective["slug"], int(existing["vlan_id"])
    deadline = clock() + max(wait, 0)
    ledger_text = ledger.decode("utf-8")
    missing = consumer_ledger.missing_ledger_rows(dict(effective), vlan, yaml.safe_load(ledger_text) or {})
    result = {"slug": slug, "vlan_id": vlan, "merge_request": None, "merged": True, "already_registered": True,
              "ledger_rows_added": len(missing)}
    if not missing:
        return {**result, "checkout_current": on_merged()[0] if on_merged else None}
    manifest_path = f"infra/projects/{slug}/consumer-manifest.yml"
    try:
        committed: bytes | None = gl.raw(manifest_path, target)
    except RegistrationError as exc:
        if exc.context.get("status") != "404":
            raise
        committed = None
    actions = [{"action": "update", "file_path": gate.LEDGER, "content": consumer_ledger.extend_ledger_text(ledger_text, vlan, missing)}]
    if committed != manifest_text:
        actions.append({"action": "update" if committed is not None else "create", "file_path": manifest_path,
                        "content": manifest_text.decode("utf-8")})
    branch = f"ledger/{slug}"
    names = ", ".join(str(r.get("svc_code") or r.get("role_code")) for r in missing)
    title = f"ledger: {slug} -> {len(missing)} host-index row(s) on VLAN {vlan}"
    gl.commit(branch, target, title, actions)
    mr = gl.merge_request(branch, target, title,
                          f"Adds the host-index row(s) {names} that the manifest of `{slug}` now requires on VLAN {vlan}. Opened by "
                          "consumer_apply.py register. The registry:gate job checks it; it changes only the ledger and the manifest.")
    result.update(merge_request=mr.get("web_url"), merged=False, checkout_current=None)
    while wait > 0 and clock() < deadline:
        if gl.merge_request_state(mr["iid"]).get("state") == "merged":
            return {**result, "merged": True, "checkout_current": on_merged()[0] if on_merged else None}
        sleep(10)
    return result


def register(effective: Mapping[str, Any], manifest_text: bytes, policy: Any, gl: GitLab, *, target: str = "main", wait: float = 0,
             today: dt.date | None = None, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
             on_merged: Callable[[], tuple[bool, str]] | None = None) -> dict[str, Any]:
    """Open (or update) the registration merge request. Returns ``{slug, vlan_id, merge_request, merged, checkout_current}``."""
    today = today or dt.datetime.now(dt.timezone.utc).date()
    slug = effective["slug"]
    branch = f"onboard/{slug}"
    if slug.lower() in {r.lower() for r in policy.reserved_names}:
        raise RegistrationError("registration_denied", f"The slug {slug} is reserved for a platform service.", 3, slug=slug)
    template = {p: gl.raw(p, target) for p in _template_files(gl, target)}
    deadline = clock() + max(wait, 0)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        registry, ledger = gl.raw(gate.REGISTRY, target), gl.raw(gate.LEDGER, target)
        rows = (yaml.safe_load(registry) or {}).get("projects") or []
        existing = next((r for r in rows if r.get("slug") == slug), None)
        if existing is not None:
            if existing.get("status") == "decommissioned":
                raise RegistrationError("registration_denied", f"The slug {slug} was decommissioned and cannot be registered again.", 3,
                                        slug=slug, reason="decommissioned")
            return _extend_ledger(effective, manifest_text, gl, existing, ledger, target=target, wait=wait, sleep=sleep, clock=clock,
                                  on_merged=on_merged)
        limit = int(policy.registration.get("max_per_day", 10))
        if _registered_today(registry, today) >= limit:
            raise RegistrationError("registration_denied", f"The daily registration limit ({limit}) is reached.", 3, limit=limit)
        try:
            allocation, actions = plan_commit(effective, manifest_text, registry, ledger, template, today)
        except VlanExhaustionError:
            raise RegistrationError("registry_exhausted", "No VLAN id is left (the space ends at 254).", 3) from None
        gl.commit(branch, target, f"onboard: {slug} -> VLAN {allocation.vlan_id}", actions)
        mr = gl.merge_request(branch, target, f"onboard: {slug} -> VLAN {allocation.vlan_id}",
                              f"Registers `{slug}` with VLAN {allocation.vlan_id}. Opened by consumer_apply.py register. "
                              "The registry:gate job checks it; it changes only the ledgers and infra/projects/" + slug + "/.")
        if wait <= 0:
            return {"slug": slug, "vlan_id": allocation.vlan_id, "merge_request": mr.get("web_url"), "merged": False, "checkout_current": None}
        while clock() < deadline:
            state = gl.merge_request_state(mr["iid"])
            if state.get("state") == "merged":
                current = on_merged()[0] if on_merged else None
                return {"slug": slug, "vlan_id": allocation.vlan_id, "merge_request": mr.get("web_url"), "merged": True, "checkout_current": current}
            taken = next((r for r in (yaml.safe_load(gl.raw(gate.REGISTRY, target)) or {}).get("projects") or []
                          if r.get("vlan_id") == allocation.vlan_id and r.get("slug") != slug), None)
            if taken is not None:  # a concurrent registration won this id (AP-REG-06): allocate again
                break
            sleep(10)
        else:
            return {"slug": slug, "vlan_id": allocation.vlan_id, "merge_request": mr.get("web_url"), "merged": False, "checkout_current": None}
    raise RegistrationError("registration_denied", f"Concurrent registrations took the id {MAX_ATTEMPTS} times; try again later.", 3,
                            attempts=MAX_ATTEMPTS)
