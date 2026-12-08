#!/usr/bin/env python3
"""The registration merge gate (manifest-apply-entrypoint AP-REG-04, AP-REG-06, AP-REG-07; manifest-v2-contract MC-SEC-07).

A merge request from ``onboard/<slug>`` registers one project. It may be merged without a human only when EVERY rule below holds.
This module is the security boundary of that unattended path, so the rules live here, as pure functions with offline tests; the CI
job ``registry:gate`` only calls :func:`main`.

1. The changed paths are only ``infra/platform-foundation/projects.yaml``, ``.../host-indices.yaml`` and files under ``infra/projects/<slug>/``.
2. Both ledgers are append-only (the base text is a prefix of the head text) and exactly one registry row is added.
3. The new slug matches the canonical pattern, is not reserved, is the directory name, and is not in the base registry in any status.
4. The new ``vlan_id`` is unique, greater than every existing one, and at most 254.
5. The added ledger rows equal ``consumer_ledger.required_ledger_rows(manifest, vlan_id)`` exactly, and host indices are unique.
6. The manifest passes the validator with the policy and the committed siblings, without the environment-gated rules.
7. Every ``.tf`` and ``.hcl`` file of ``_TEMPLATE/`` is copied byte for byte, with no extra ``.tf``/``.hcl``, no symlink. Stricter than the
   requirement: the project directory may hold only the manifest and the ``_TEMPLATE/`` files.
8. The merge request does not touch the policy file, ``.gitlab-ci.yml``, this script or ``_TEMPLATE/``.
9. The rows registered today (UTC) do not exceed ``registration.max_per_day`` of the policy.

The ledger merge request (``ledger/<slug>``, the registry unchanged and the ledger changed) adds host-index rows to a slug that is
already registered, after its manifest gained a ``database`` or a workload. It has its own rules (:func:`_evaluate_ledger_extension`):
only the ledger and that slug's manifest change; the slug is active with its directory on the target; the ledger only gains lines;
the added rows are exactly the rows the new manifest requires and the ledger lacks, on the slug's own VLAN; the manifest is valid
(rule 6); and rule 8 still applies.

Re-checked against the target branch at merge time (AP-REG-06): the CI job compares with the CURRENT target, so a losing concurrent
registration fails rule 4 and ``register`` re-allocates.
"""
from __future__ import annotations
import argparse
import datetime as dt
import difflib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import yaml
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "infra" / "platform-foundation" / "scripts"))
from netfoundation.derivation import HostIndexCollisionError, assert_unique_host_indices  # noqa: E402
import consumer_ledger  # noqa: E402
import consumer_manifest as cm  # noqa: E402
import consumer_policy  # noqa: E402
__all__ = ["REGISTRY", "LEDGER", "TEMPLATE", "Tree", "evaluate", "ledger_insert_only", "main", "MAX_VLAN"]
REGISTRY = "infra/platform-foundation/projects.yaml"
LEDGER = "infra/platform-foundation/host-indices.yaml"
POLICY = "infra/platform-foundation/consumer-policy.yaml"
TEMPLATE = "infra/projects/_TEMPLATE/"
FORBIDDEN = (POLICY, ".gitlab-ci.yml", "scripts/installer/consumer_registry_gate.py", TEMPLATE)
SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9]|-(?!-)){0,61}[a-z0-9]$|^[a-z0-9]$")
MAX_VLAN = 254
PINNED_SUFFIXES = (".tf", ".hcl")


class Tree:
    """One side of the diff: ``read(path)`` gives the bytes or None, ``files(prefix)`` the tracked paths, ``is_symlink(path)``."""

    def __init__(self, files: Mapping[str, bytes], symlinks: Sequence[str] = ()):
        self._files = dict(files)
        self._links = set(symlinks)

    def read(self, path: str) -> bytes | None:
        return self._files.get(path)

    def files(self, prefix: str) -> list[str]:
        return sorted(p for p in self._files if p.startswith(prefix))

    def is_symlink(self, path: str) -> bool:
        return path in self._links


def _violation(rule: int, code: str, message: str, **context: Any) -> dict[str, Any]:
    return {"rule": rule, "code": code, "message": message[:300], "context": {k: str(v)[:200] for k, v in context.items()}}


def _rows(text: bytes | None) -> list[dict[str, Any]]:
    data = yaml.safe_load(text or b"") or {}
    return [r for r in (data.get("projects") or []) if isinstance(r, dict)]


def _ledger(text: bytes | None) -> dict[Any, Any]:
    return yaml.safe_load(text or b"") or {}


def evaluate(base: Tree, head: Tree, changed: Sequence[str], *, today: dt.date, projects_dir: Path | None = None,
             policy: consumer_policy.Policy | None = None) -> list[dict[str, Any]]:
    """Every violated rule, as ``{rule, code, message, context}``. An empty list means the merge request may be merged."""
    out: list[dict[str, Any]] = []
    changed = sorted(set(changed))
    # --- rule 8 first: these never pass, whatever else holds ---
    for path in changed:
        if any(path == f or (f.endswith("/") and path.startswith(f)) for f in FORBIDDEN):
            out.append(_violation(8, "forbidden_path", f"The merge request touches {path}, which a registration may never change.", path=path))
    if REGISTRY not in changed and LEDGER in changed:
        policy = policy or consumer_policy.load_policy(REPO_ROOT / POLICY)
        return out + _evaluate_ledger_extension(base, head, changed, out, projects_dir=projects_dir, policy=policy)
    # --- rule 1: the shape of the diff ---
    project_dirs = sorted({p.split("/")[2] for p in changed if p.startswith("infra/projects/") and p.count("/") >= 3})
    for path in changed:
        if path in (REGISTRY, LEDGER) or (path.startswith("infra/projects/") and path.count("/") >= 3 and not path.startswith(TEMPLATE)):
            continue
        if not any(v["context"].get("path") == path for v in out):
            out.append(_violation(1, "path_not_allowed", f"{path} is outside what a registration may change.", path=path))
    if len(project_dirs) != 1 or project_dirs == ["_TEMPLATE"]:
        out.append(_violation(1, "one_project_directory", "A registration adds files under exactly one infra/projects/<slug>/.",
                              directories=",".join(project_dirs)))
        return out
    slug_dir = project_dirs[0]
    prefix = f"infra/projects/{slug_dir}/"
    if base.files(prefix):
        out.append(_violation(1, "project_directory_exists", f"{prefix} already exists on the target branch.", path=prefix))
    # --- rule 2: append-only ledgers, exactly one registry row ---
    for path in (REGISTRY, LEDGER):
        before, after = base.read(path) or b"", head.read(path) or b""
        if not after.startswith(before):
            out.append(_violation(2, "not_append_only", f"{path} changes or removes an existing line.", path=path))
    base_rows, head_rows = _rows(base.read(REGISTRY)), _rows(head.read(REGISTRY))
    added = head_rows[len(base_rows):] if head_rows[: len(base_rows)] == base_rows else []
    if len(added) != 1:
        out.append(_violation(2, "one_registry_row", f"Exactly one registry row must be added; found {len(added)}.", added=len(added)))
        return out
    row = added[0]
    slug, vlan = row.get("slug"), row.get("vlan_id")
    # --- rule 3: the slug ---
    policy = policy or consumer_policy.load_policy(REPO_ROOT / POLICY)
    reserved = {r.lower() for r in policy.reserved_names}
    if not isinstance(slug, str) or not SLUG_PATTERN.match(slug):
        out.append(_violation(3, "slug_pattern", "The new slug does not match the canonical pattern.", slug=slug))
    elif slug in reserved:
        out.append(_violation(3, "slug_reserved", f"The slug {slug} is reserved for a platform service.", slug=slug))
    if slug in {r.get("slug") for r in base_rows}:
        out.append(_violation(3, "slug_present", f"The slug {slug} is already in the registry (any status counts).", slug=slug))
    if slug != slug_dir:
        out.append(_violation(3, "slug_directory_mismatch", "The registry slug differs from the project directory.", slug=slug, directory=slug_dir))
    if row.get("status") != "active" or set(row) != {"slug", "vlan_id", "onboarding_date", "status"}:
        out.append(_violation(2, "row_shape", "The registry row must have slug, vlan_id, onboarding_date and status: active only.", slug=slug))
    # --- rule 4: the VLAN id ---
    existing = [int(r["vlan_id"]) for r in base_rows if isinstance(r.get("vlan_id"), int)]
    if not isinstance(vlan, int) or isinstance(vlan, bool) or vlan in existing or (existing and vlan <= max(existing)) or vlan > MAX_VLAN:
        out.append(_violation(4, "vlan_id", "The vlan_id must be unique, above every existing one and at most 254.", vlan_id=vlan,
                              highest=max(existing) if existing else "none"))
    # --- rule 9: the daily limit ---
    limit = int(policy.registration.get("max_per_day", 10))
    today_rows = [r for r in head_rows if str(r.get("onboarding_date")) == today.isoformat()]
    if str(row.get("onboarding_date")) != today.isoformat():
        out.append(_violation(9, "onboarding_date", "The onboarding_date must be today's UTC date.", onboarding_date=row.get("onboarding_date")))
    if len(today_rows) > limit:
        out.append(_violation(9, "daily_limit", f"{len(today_rows)} registrations today exceed the limit {limit}.", count=len(today_rows), limit=limit))
    # --- rule 6 needs the manifest; rule 5 needs it too ---
    manifest_path = prefix + "consumer-manifest.yml"
    manifest_text = head.read(manifest_path)
    effective: dict[str, Any] | None = None
    if manifest_text is None:
        out.append(_violation(6, "manifest_missing", f"{manifest_path} is not in the merge request.", path=manifest_path))
    else:
        result = cm.validate_text(manifest_text.decode("utf-8", errors="replace"), environment="prod", platform_domain="platform.example.test",
                                  policy=policy.for_registration_gate(), projects_dir=projects_dir)
        if not result.valid:
            for finding in result.errors[:5]:
                out.append(_violation(6, "manifest_invalid", f"{finding.code} {finding.path}: {finding.message}", finding=finding.code))
        else:
            effective = result.effective
            if effective.get("slug") != slug:
                out.append(_violation(6, "manifest_slug", "The manifest slug differs from the registry row.", slug=effective.get("slug")))
    # --- rule 5: the ledger rows ---
    if effective is not None and isinstance(vlan, int):
        before, after = _ledger(base.read(LEDGER)), _ledger(head.read(LEDGER))
        required = consumer_ledger.required_ledger_rows(effective, vlan)
        added_keys = [k for k in after if k not in before]
        changed_keys = [k for k in before if after.get(k) != before[k]]
        if changed_keys:
            out.append(_violation(5, "ledger_existing_vlan", "Rows of an existing VLAN changed.", vlans=",".join(map(str, changed_keys))))
        expected_keys = [vlan] if required else []
        if added_keys != expected_keys or (required and after.get(vlan) != required):
            out.append(_violation(5, "ledger_rows", "The added ledger rows differ from what the manifest requires.", vlan_id=vlan))
        else:
            try:
                assert_unique_host_indices(vlan, [r["host_index"] for r in required])
            except HostIndexCollisionError as exc:
                out.append(_violation(5, "ledger_duplicate", str(exc), vlan_id=vlan))
    # --- rule 7: the template copy ---
    template = [p for p in base.files(TEMPLATE)]
    expected = {prefix + p[len(TEMPLATE):]: p for p in template}
    head_files = head.files(prefix)
    for path in head_files:
        if head.is_symlink(path):
            out.append(_violation(7, "symlink", f"{path} is a symlink.", path=path))
        if path != manifest_path and path not in expected:
            out.append(_violation(7, "extra_file", f"{path} is not part of the _TEMPLATE/ copy.", path=path))
    for target, source in expected.items():
        if not target.endswith(PINNED_SUFFIXES):
            continue
        if head.read(target) is None:
            out.append(_violation(7, "missing_file", f"{target} of the _TEMPLATE/ copy is missing.", path=target))
        elif head.read(target) != base.read(source):
            out.append(_violation(7, "template_changed", f"{target} differs from {source}.", path=target))
    return out


def ledger_insert_only(base_text: str | bytes, head_text: str | bytes) -> bool:
    """True when ``head_text`` is ``base_text`` with whole lines inserted, and no line changed or removed."""
    def lines(text: str | bytes) -> list[str]:
        return (text.decode("utf-8", errors="replace") if isinstance(text, bytes) else text).splitlines()
    matcher = difflib.SequenceMatcher(a=lines(base_text), b=lines(head_text), autojunk=False)
    return all(tag in ("equal", "insert") for tag, *_ in matcher.get_opcodes())


def _evaluate_ledger_extension(base: Tree, head: Tree, changed: Sequence[str], earlier: Sequence[dict[str, Any]], *,
                               projects_dir: Path | None, policy: consumer_policy.Policy) -> list[dict[str, Any]]:
    """The ledger merge request (``ledger/<slug>``): host-index rows for a slug that is already registered.

    It changes the registry not at all, the ledger by inserting lines only, and at most the slug's manifest. The rows added are
    exactly the rows the new manifest requires and the base ledger lacks (``consumer_ledger.missing_ledger_rows``), on the slug's
    own VLAN, appended to that VLAN's existing rows. Rule numbers follow the registration rules they mirror.
    """
    out: list[dict[str, Any]] = []
    project_dirs = sorted({p.split("/")[2] for p in changed if p.startswith("infra/projects/") and p.count("/") >= 3})
    slug_dir = project_dirs[0] if len(project_dirs) == 1 else None
    manifest_path = f"infra/projects/{slug_dir}/consumer-manifest.yml" if slug_dir else None
    for path in changed:
        if path in (LEDGER, manifest_path) or any(v["context"].get("path") == path for v in earlier):
            continue
        out.append(_violation(1, "path_not_allowed", f"{path} is outside what a ledger merge request may change.", path=path))
    if len(project_dirs) > 1:
        out.append(_violation(1, "one_project_directory", "A ledger merge request changes at most one project manifest.",
                              directories=",".join(project_dirs)))
        return out
    # --- the slug: one project directory, or else derived from the ledger change itself ---
    before, after = _ledger(base.read(LEDGER)), _ledger(head.read(LEDGER))
    changed_vlans = sorted({k for k in set(before) | set(after) if before.get(k) != after.get(k)}, key=str)
    base_rows = _rows(base.read(REGISTRY))
    if slug_dir is None:
        owners = [r.get("slug") for r in base_rows if r.get("vlan_id") in changed_vlans]
        slug_dir = owners[0] if len(owners) == 1 else None
        manifest_path = f"infra/projects/{slug_dir}/consumer-manifest.yml" if slug_dir else None
    row = next((r for r in base_rows if r.get("slug") == slug_dir), None) if slug_dir else None
    if row is None or row.get("status") != "active" or not base.files(f"infra/projects/{slug_dir}/"):
        out.append(_violation(3, "slug_not_registered", "A ledger merge request is only for a slug that is active in the registry and has "
                                                         "its project directory on the target branch.", slug=slug_dir or "none"))
        return out
    vlan = row.get("vlan_id")
    # --- rule 2: insert-only ---
    if not ledger_insert_only(base.read(LEDGER) or b"", head.read(LEDGER) or b""):
        out.append(_violation(2, "not_insert_only", f"{LEDGER} changes or removes an existing line.", path=LEDGER))
    # --- rule 6: the manifest ---
    manifest_text = head.read(manifest_path) if manifest_path else None
    effective: dict[str, Any] | None = None
    if manifest_text is None:
        out.append(_violation(6, "manifest_missing", f"{manifest_path} is not on the branch.", path=manifest_path))
    else:
        result = cm.validate_text(manifest_text.decode("utf-8", errors="replace"), environment="prod", platform_domain="platform.example.test",
                                  policy=policy.for_registration_gate(), projects_dir=projects_dir)
        if not result.valid:
            for finding in result.errors[:5]:
                out.append(_violation(6, "manifest_invalid", f"{finding.code} {finding.path}: {finding.message}", finding=finding.code))
        else:
            effective = result.effective
            if effective.get("slug") != slug_dir:
                out.append(_violation(6, "manifest_slug", "The manifest slug differs from the project directory.", slug=effective.get("slug")))
    # --- rule 5: exactly the missing rows, on the slug's own VLAN ---
    others = [k for k in changed_vlans if k != vlan]
    if others:
        out.append(_violation(5, "ledger_existing_vlan", "Rows of another VLAN changed or were added.", vlans=",".join(map(str, others))))
    if effective is not None and isinstance(vlan, int):
        missing = consumer_ledger.missing_ledger_rows(effective, vlan, before)
        if not missing or after.get(vlan) != list(before.get(vlan) or []) + missing:
            out.append(_violation(5, "ledger_rows", "The added ledger rows differ from the rows the manifest requires and the ledger lacks.",
                                  vlan_id=vlan))
        else:
            try:
                assert_unique_host_indices(vlan, [r.get("host_index") for r in after[vlan] if isinstance(r, dict)])
            except HostIndexCollisionError as exc:
                out.append(_violation(5, "ledger_duplicate", str(exc), vlan_id=vlan))
    return out


# --- the CI entry ---------------------------------------------------------------------------------------------------------------------


def _git(args: Sequence[str], cwd: Path) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout  # noqa: S603, S607


class GitTree(Tree):
    """A tree read from a git ref (``git ls-tree``, ``git show``). Symlinks are tree entries of mode 120000."""

    def __init__(self, ref: str, cwd: Path, prefixes: Sequence[str]):
        files: dict[str, bytes] = {}
        links: list[str] = []
        for prefix in prefixes:
            listing = _git(["ls-tree", "-r", "--full-tree", ref, "--", prefix], cwd).decode()
            for line in listing.splitlines():
                meta, path = line.split("\t", 1)
                mode = meta.split()[0]
                files[path] = _git(["show", f"{ref}:{path}"], cwd)
                if mode == "120000":
                    links.append(path)
        super().__init__(files, links)


def main(argv: list[str] | None = None) -> int:
    """Compare the merge of HEAD into the target ref with the target ref. Exit 0 when every rule holds, 1 with the violations as JSON otherwise."""
    parser = argparse.ArgumentParser(prog="consumer_registry_gate", description="The registration merge gate.")
    parser.add_argument("--target-ref", required=True, help="The current target branch, e.g. origin/main.")
    parser.add_argument("--head-ref", default="HEAD")
    parser.add_argument("--today", default=None, help="UTC date YYYY-MM-DD (default: today).")
    args = parser.parse_args(argv)
    cwd = REPO_ROOT
    # The tree that would land on the CURRENT target (AP-REG-06): the merge of the head into it, not the head itself. A branch made from an
    # older target then shows only its own changes (found live, AT-LV-08), and a change the merge would bring in is what is checked.
    merged = subprocess.run(["git", "merge-tree", "--write-tree", "--no-messages", args.target_ref, args.head_ref],  # noqa: S603, S607
                            cwd=cwd, capture_output=True, text=True, check=False)
    if merged.returncode != 0:
        violation = _violation(2, "merge_conflict", "The merge request does not merge cleanly into the current target; register again.")
        print(json.dumps({"gate": "registration", "passed": False, "violations": [violation]}, indent=2))
        return 1
    head_ref = merged.stdout.split()[0]
    changed = [p for p in _git(["diff", "--name-only", "--no-renames", args.target_ref, head_ref], cwd).decode().splitlines() if p]
    # Every project directory: a ledger merge request may leave the manifest unchanged, and its slug's directory must still be seen.
    prefixes = [REGISTRY, LEDGER, "infra/projects/"]
    base = GitTree(args.target_ref, cwd, prefixes)
    head = GitTree(head_ref, cwd, prefixes)
    today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(dt.timezone.utc).date()
    with tempfile.TemporaryDirectory() as siblings:
        # The committed siblings of the TARGET branch, for the uniqueness rules of the validator (rule 6).
        sib = GitTree(args.target_ref, cwd, ["infra/projects/"])
        for path in sib.files("infra/projects/"):
            if path.endswith("/consumer-manifest.yml") and not path.startswith(TEMPLATE):
                target = Path(siblings) / path[len("infra/projects/"):]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(sib.read(path) or b"")
        violations = evaluate(base, head, changed, today=today, projects_dir=Path(siblings))
    print(json.dumps({"gate": "registration", "passed": not violations, "violations": violations}, indent=2))
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
