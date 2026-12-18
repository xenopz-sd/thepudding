#!/usr/bin/env python3
"""Build the public release tree from the primary repository by allowlist (fix-release-empty-registry, F-TP-21).

A tracked file is exported only when ``public-allowlist.txt`` matches it and ``private-paths.txt`` does not (private wins). Every tracked file must match
one of the two lists, so a new file needs a decision. Each list has one entry per line: a path, or a directory prefix ending in ``/``. No patterns.

The exporter changes content in two ways only. (1) The project registry and the host-index ledger: the registry keeps its header and gets
``projects: []``; the ledger keeps its header and the platform VLAN 20 block. (2) In Markdown files, a link whose target is a private path becomes its
label (the target would be dead in the public tree). Every other byte is copied unchanged, with the file's mode. The output is
deterministic (sorted, no timestamps). The exporter refuses to write a sanitised ledger that does not parse to the expected shape.

Usage (offline)::

    python scripts/release/export_public.py --out <dir>               # export the working tree's tracked files
    python scripts/release/export_public.py --out <dir> --ref v0.22.0 # export a commit or tag from git objects
    python scripts/release/export_public.py --check                   # classification and leak check without keeping the tree
    python scripts/release/export_public.py --out <dir> --ref <branch> --test-export  # a test export of any commit
An export with ``--out`` is made only from ``origin/main`` or a named tag: the exported commit (``--ref``, or ``HEAD`` of a clean
working tree) must equal ``origin/main``, and ``origin/main`` must equal the remote's ``main`` (``git ls-remote``, read-only; a stale
remote-tracking ref is refused), unless ``--ref`` names a tag. ``--test-export`` exports any commit; the report records the basis.
``--check`` keeps nothing and is not restricted.

Exit 0: exported (or checked) with no leak and no unclassified file. Exit 1: a leak, an unclassified file or a dangling link; the report says which.
Exit 2: the export could not be built (a ledger of an unknown shape, a git error). Exit 3: refused, the source is not origin/main or a
tag (see above). The report never contains the text of a private name.
"""
from __future__ import annotations
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
REGISTRY = "infra/platform-foundation/projects.yaml"
LEDGER = "infra/platform-foundation/host-indices.yaml"
PLATFORM_VLAN = 20
_KEY = re.compile(r"^(\d+):\s*$")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_FULL_LINK = re.compile(r"(?<!!)\[((?:[^\[\]\n]|\[\[[^\]\n]*\]\]|\[[^\]\n]*\])*)\]\(([^)\s]+)\)")  # a label may hold [x] or [[x]]

__all__ = ["ExportError", "Rules", "load_rules", "classify", "unclassified", "sanitise_projects", "sanitise_host_indices", "export",
           "find_leaks", "unwrap_private_links", "main"]


class ExportError(Exception):
    """The export cannot be built safely. Nothing is written when this is raised for a ledger."""


class SourceRefused(Exception):
    """The export's source is not origin/main or a named tag (and this is not a test export). Nothing is written."""


@dataclass(frozen=True)
class Rules:
    public: tuple[str, ...]
    private: tuple[str, ...]


def _read_list(path: Path) -> tuple[str, ...]:
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            entries.append(line)
    return tuple(entries)


def load_rules(release_dir: Path = HERE) -> Rules:
    return Rules(public=_read_list(release_dir / "public-allowlist.txt"), private=_read_list(release_dir / "private-paths.txt"))


def _parse_list(text: str) -> tuple[str, ...]:
    return tuple(line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#"))


# The exporter and its lists: an export uses the copies of the commit it exports, never another checkout's (owner decision
# 2026-12-18, after v0.23.0's export ran with another branch's lists).
TOOLING = ("scripts/release/export_public.py", "scripts/release/public-allowlist.txt", "scripts/release/private-paths.txt",
           "scripts/release/private-names.txt")


def tooling_mismatch(repo: Path, ref: str | None) -> list[str]:
    """The tooling files whose running copy (next to this script) differs from the exported commit's (``ref``, or the working
    tree of ``repo``). An absent file on either side counts as a difference."""
    differs = []
    for rel in TOOLING:
        mine = HERE.parents[1] / rel
        try:
            theirs = _content(repo, ref, rel)
        except (ExportError, OSError):
            theirs = None
        if theirs is None or not mine.exists() or mine.read_bytes() != theirs:
            differs.append(rel)
    return differs


def rules_of(repo: Path, ref: str | None) -> Rules:
    """The public and private lists of the exported commit (``ref``), or of ``repo``'s working tree."""
    return Rules(public=_parse_list(_content(repo, ref, "scripts/release/public-allowlist.txt").decode("utf-8")),
                 private=_parse_list(_content(repo, ref, "scripts/release/private-paths.txt").decode("utf-8")))


def _matches(path: str, entries: tuple[str, ...]) -> bool:
    return any(path == e or (e.endswith("/") and path.startswith(e)) for e in entries)


def classify(path: str, rules: Rules) -> str | None:
    """``private`` (private wins), ``public``, or None when neither list matches."""
    if _matches(path, rules.private):
        return "private"
    if _matches(path, rules.public):
        return "public"
    return None


def _git(repo: Path, *args: str) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)  # noqa: S603, S607
    if done.returncode != 0:
        raise ExportError(f"git {' '.join(args[:2])} failed: {done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout


def _rev(repo: Path, name: str) -> str | None:
    done = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", f"{name}^{{commit}}"],  # noqa: S603, S607
                          capture_output=True, check=False)
    return done.stdout.decode().strip() if done.returncode == 0 else None


def source_basis(repo: Path, ref: str | None, test_export: bool = False, remote: str = "origin") -> dict:
    """Which commit an ``--out`` export is made from and why that is allowed: ``origin/main``, a tag, or a test export.

    Raises SourceRefused otherwise. Only read-only git calls (``rev-parse``, ``status``, ``ls-remote``)."""
    commit = _rev(repo, ref or "HEAD")
    if commit is None:
        raise ExportError(f"{ref or 'HEAD'} is not a commit")
    if test_export:
        return {"commit": commit, "basis": "test_export"}
    if ref and _rev(repo, f"refs/tags/{ref}") == commit:
        return {"commit": commit, "basis": f"tag {ref}"}
    tracking = _rev(repo, f"refs/remotes/{remote}/main")
    if commit != tracking:
        raise SourceRefused(f"{ref or 'HEAD'} ({commit[:12]}) is not {remote}/main ({(tracking or 'absent')[:12]}) or a tag. Export a "
                            f"release from {remote}/main or a tag; pass --test-export for a test export.")
    done = subprocess.run(["git", "-C", str(repo), "ls-remote", remote, "refs/heads/main"],  # noqa: S603, S607
                          capture_output=True, check=False, timeout=60)
    upstream = done.stdout.decode().split("\t", 1)[0].strip() if done.returncode == 0 else ""
    if not upstream:
        raise SourceRefused(f"cannot confirm that {remote}/main is current (git ls-remote {remote} failed). Fetch and retry, or pass "
                            "--test-export.")
    if upstream != tracking:
        raise SourceRefused(f"{remote}/main ({tracking[:12]}) is not the remote's main ({upstream[:12]}): run `git fetch {remote}` first.")
    if not ref and _git(repo, "status", "--porcelain", "--untracked-files=no").strip():
        raise SourceRefused(f"the working tree has uncommitted changes to tracked files; commit them or export --ref {remote}/main.")
    return {"commit": commit, "basis": f"{remote}/main"}


def _tracked(repo: Path, ref: str | None) -> list[tuple[str, int]]:
    """(path, mode) of every tracked file, sorted. Mode 0o755 for executables, else 0o644. Symlinks and submodules are refused."""
    if ref:
        raw = _git(repo, "ls-tree", "-r", "-z", ref).split(b"\0")
        out = []
        for entry in filter(None, raw):
            meta, name = entry.split(b"\t", 1)
            mode, kind, _sha = meta.split(b" ")
            if kind != b"blob" or mode == b"120000":
                raise ExportError(f"{name.decode()}: only regular files can be exported")
            out.append((name.decode(), 0o755 if mode == b"100755" else 0o644))
        return sorted(out)
    out = []
    for name in filter(None, _git(repo, "ls-files", "-z").split(b"\0")):
        rel = name.decode()
        path = repo / rel
        if not path.exists():
            continue  # deleted in the working tree, not yet committed
        if path.is_symlink():
            raise ExportError(f"{rel}: only regular files can be exported")
        out.append((rel, 0o755 if os.access(path, os.X_OK) else 0o644))
    return sorted(out)


def _content(repo: Path, ref: str | None, rel: str) -> bytes:
    return _git(repo, "show", f"{ref}:{rel}") if ref else (repo / rel).read_bytes()


def unclassified(repo: Path, rules: Rules | None = None, ref: str | None = None) -> list[str]:
    rules = rules or load_rules(repo / "scripts" / "release")
    return [rel for rel, _mode in _tracked(repo, ref) if classify(rel, rules) is None]


# --- the two ledgers ---------------------------------------------------------------------------------------------------------------------------------


def sanitise_projects(text: str) -> str:
    """The registry with its header and ``projects: []``. Refuses a registry that has keys other than ``projects``."""
    doc = yaml.safe_load(text) or {}
    if not isinstance(doc, dict) or set(doc) != {"projects"}:
        raise ExportError(f"{REGISTRY}: expected one top-level key `projects`")
    lines = text.splitlines(keepends=True)
    index = next(i for i, line in enumerate(lines) if line.startswith("projects:"))
    result = "".join(lines[:index]) + "projects: []\n"
    if yaml.safe_load(result) != {"projects": []}:
        raise ExportError(f"{REGISTRY}: the sanitised registry does not parse to an empty list")
    return result


def sanitise_host_indices(text: str) -> str:
    """The ledger with its header and the platform VLAN 20 block. The comment lines directly above a top-level VLAN key belong to that key."""
    doc = yaml.safe_load(text) or {}
    if not isinstance(doc, dict) or PLATFORM_VLAN not in doc or not all(isinstance(k, int) for k in doc):
        raise ExportError(f"{LEDGER}: expected integer VLAN keys including {PLATFORM_VLAN}")
    lines = text.splitlines(keepends=True)
    keys = [i for i, line in enumerate(lines) if _KEY.match(line)]
    starts = []
    for i in keys:  # move each block's start up over the comment lines directly above its key
        j = i
        while j > 0 and lines[j - 1].startswith("#"):
            j -= 1
        starts.append(j)
    header_end = starts[0]
    keep = lines[:header_end]
    for n, i in enumerate(keys):
        end = starts[n + 1] if n + 1 < len(keys) else len(lines)
        if int(_KEY.match(lines[i]).group(1)) == PLATFORM_VLAN:
            keep += lines[starts[n]:end]
    result = "".join(keep)
    parsed = yaml.safe_load(result) or {}
    if set(parsed) != {PLATFORM_VLAN} or parsed[PLATFORM_VLAN] != doc[PLATFORM_VLAN]:
        raise ExportError(f"{LEDGER}: the sanitised ledger does not keep exactly the VLAN {PLATFORM_VLAN} block")
    return result


SANITISERS = {REGISTRY: sanitise_projects, LEDGER: sanitise_host_indices}


# --- export, links, leaks ----------------------------------------------------------------------------------------------------------------------------


def _dangling_links(out: Path, source_paths: set[str]) -> list[str]:
    """Relative Markdown links in the export whose target exists in the source tree but was left out of the export."""
    found = []
    for md in sorted(out.rglob("*.md")):
        rel_dir = md.parent.relative_to(out)
        for target in _LINK.findall(md.read_text(encoding="utf-8")):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
                continue
            path = target.split("#", 1)[0]
            if not path:
                continue
            joined = os.path.normpath((rel_dir / path).as_posix())
            if joined.startswith(".."):
                continue
            exported = (out / joined).exists()
            in_source = joined in source_paths or any(p.startswith(joined.rstrip("/") + "/") for p in source_paths)
            if in_source and not exported:
                found.append(f"{md.relative_to(out).as_posix()} -> {target}")
    return found


def export(repo: Path, out: Path, ref: str | None = None) -> dict:
    """Write the public tree to ``out`` (must not exist or be empty). Returns the report (counts and lists, no private name)."""
    repo = Path(repo).resolve()
    rules = rules_of(repo, ref)
    files = _tracked(repo, ref)
    missing = [rel for rel, _ in files if classify(rel, rules) is None]
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise ExportError(f"{out} is not empty")
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".export-", dir=out.parent))  # same file system as the target, so the final rename is atomic
    report = {"files": 0, "private": 0, "unclassified": missing, "dangling_links": [], "unwrapped_links": 0, "sanitised": sorted(SANITISERS)}
    private_paths = {rel for rel, _ in files if classify(rel, rules) == "private"}
    try:
        for rel, mode in files:
            if classify(rel, rules) != "public":
                report["private"] += 1
                continue
            data = _content(repo, ref, rel)
            if rel in SANITISERS:
                data = SANITISERS[rel](data.decode("utf-8")).encode("utf-8")
            elif rel.endswith(".md"):
                text = data.decode("utf-8")
                unwrapped = unwrap_private_links(text, rel, private_paths)
                if unwrapped != text:
                    report["unwrapped_links"] += len(_FULL_LINK.findall(text)) - len(_FULL_LINK.findall(unwrapped))
                    data = unwrapped.encode("utf-8")
            target = staging / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            os.chmod(target, mode)
            report["files"] += 1
        report["dangling_links"] = _dangling_links(staging, {rel for rel, _ in files})
        if out.exists():
            out.rmdir()
        os.replace(staging, out)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return report


def find_leaks(report: dict, out: Path, names: list[str]) -> list[str]:
    """Every exported file whose path or content contains a private name (case-insensitive). Reports the path and the name's index only."""
    lowered = [n.lower() for n in names if n]
    leaks = []
    for path in sorted(Path(out).rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(out).as_posix()
        text = path.read_bytes().decode("utf-8", errors="replace").lower()
        shown = rel
        for index, name in enumerate(lowered):  # a path that contains a name is reported with the name masked
            shown = re.sub(re.escape(name), f"<private #{index}>", shown, flags=re.IGNORECASE)
        for index, name in enumerate(lowered):
            if name in rel.lower() or name in text:
                leaks.append(f"{shown} (private name #{index})")
    return leaks


def unwrap_private_links(text: str, md_rel: str, private_paths: set[str]) -> str:
    """Replace each Markdown link ``[label](target)`` whose relative target is a private path (or a directory holding one) by ``label``.

    The export leaves out maintainer material (``.kiro/``, the example project roots); a link to it would be dead in the public tree. External links,
    anchors and links to exported paths are kept unchanged. This and the two ledgers are the only content the exporter changes."""
    base = Path(md_rel).parent

    def replace(match: re.Match) -> str:
        label, target = match.group(1), match.group(2)
        if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
            return match.group(0)
        path = target.split("#", 1)[0]
        joined = os.path.normpath((base / path).as_posix()) if path else ""
        if joined and (joined in private_paths or any(p.startswith(joined.rstrip("/") + "/") for p in private_paths)):
            return label
        return match.group(0)

    return _FULL_LINK.sub(replace, text)


def _names(repo: Path, ref: str | None = None) -> list[str]:
    try:
        return list(_parse_list(_content(repo, ref, "scripts/release/private-names.txt").decode("utf-8")))
    except (ExportError, OSError):
        return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="export_public.py", description="Build the public release tree by allowlist.")
    parser.add_argument("--repo", default=str(HERE.parents[1]))
    parser.add_argument("--ref", default=None, help="Export a commit or tag from git objects instead of the working tree.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", help="Directory to create with the public tree.")
    group.add_argument("--check", action="store_true", help="Build into a temporary directory, check, then remove it.")
    parser.add_argument("--test-export", action="store_true",
                        help="Allow any commit (a test export). Without it, --out exports only origin/main or a named tag.")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()
    tmp = None
    source = None
    if args.out:
        try:
            source = source_basis(repo, args.ref, test_export=args.test_export)
        except SourceRefused as exc:
            print(json.dumps({"outcome": "refused_source", "error": str(exc)}))
            return 3
        except (ExportError, subprocess.TimeoutExpired) as exc:
            print(json.dumps({"outcome": "cannot_export", "error": str(exc)}))
            return 2
    differs = tooling_mismatch(repo, args.ref)
    if differs:
        print(json.dumps({"outcome": "refused_tooling", "differs": differs,
                          "error": ("this exporter or its lists differ from the exported commit's copies; run the exporter of the commit you "
                                    "export (for example from a checkout or worktree of that commit)")}))
        return 3
    try:
        out = Path(args.out) if args.out else Path(tmp := tempfile.mkdtemp(prefix="pudding-export-")) / "thepudding"
        report = export(repo, out, args.ref)
        report["leaks"] = find_leaks(report, out, _names(repo, args.ref))
        report["out"] = None if args.check else str(out)
        report["source"] = source
    except ExportError as exc:
        print(json.dumps({"outcome": "cannot_export", "error": str(exc)}))
        return 2
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    ok = not (report["leaks"] or report["unclassified"] or report["dangling_links"])
    report["outcome"] = "exported" if ok else "refused"
    print(json.dumps(report, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
