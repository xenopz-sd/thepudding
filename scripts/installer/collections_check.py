#!/usr/bin/env python3
"""The workstation's Ansible collections against ``ansible/requirements.yml`` (spec fix-workstation-collections-preflight).

The installers run Ansible from the devinfra virtualenv; a role that uses ``community.docker`` or ``ansible.posix`` fails mid-run when
the collection is missing or too old. This check runs first, before any host contact: it reads the minimums from
``ansible/requirements.yml``, lists what the venv's ``ansible-galaxy collection list --format json`` reports, and names every
collection that is missing or below its minimum (``workstation_collections_missing``).

The installed version of a collection is the one Ansible loads: the first in the listing's search-path order (a copy in
``~/.ansible/collections`` shadows the one bundled with the ``ansible`` PyPI package).

The remedy gives both install paths: Galaxy, and for a Galaxy outage the PyPI package ``ansible``, which bundles all four collections
(``ensurepip`` first, because a venv made without pip has none). The pinned version equals CI's ``ANSIBLE_PACKAGE_VERSION`` (a test
keeps the two equal).

CLI (used by the ``platform_preflight`` role): ``collections_check.py --requirements ansible/requirements.yml --galaxy <venv>/bin/
ansible-galaxy`` prints one JSON document and exits 0 (all present) or 2 (``workstation_collections_missing``). Read-only.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import yaml

__all__ = ["PINNED_ANSIBLE_VERSION", "CODE", "required", "installed", "problems", "remedy_command", "check", "venv_check", "main"]

#: The PyPI ``ansible`` package that bundles the collections; equal to ANSIBLE_PACKAGE_VERSION in .gitlab-ci.yml.
PINNED_ANSIBLE_VERSION = "14.7.0"
CODE = "workstation_collections_missing"
REQUIREMENTS = "ansible/requirements.yml"
_MIN_RE = re.compile(r"^\s*>=\s*([0-9][0-9A-Za-z.+-]*)\s*$")

# run(argv) -> (return code, stdout)
Run = Callable[[Sequence[str]], tuple[int, str]]


def default_run(argv: Sequence[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(list(argv), capture_output=True, text=True, check=False, timeout=120)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return proc.returncode, proc.stdout


def version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", str(version).split("-")[0].split("+")[0])[:3])


def required(requirements: Path) -> list[tuple[str, str | None]]:
    """``[(fqcn, minimum or None)]`` from ``ansible/requirements.yml``. A version that is not ``>=X.Y.Z`` (or absent) checks presence
    only. A file that cannot be read raises ``ValueError`` (fail closed)."""
    try:
        doc = yaml.safe_load(requirements.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"{requirements} cannot be read: {exc}") from None
    out = []
    for item in doc.get("collections") or []:
        name = item.get("name") if isinstance(item, Mapping) else item
        if not isinstance(name, str):
            continue
        match = _MIN_RE.match(str(item.get("version") or "")) if isinstance(item, Mapping) else None
        out.append((name, match.group(1) if match else None))
    if not out:
        raise ValueError(f"{requirements} lists no collections")
    return out


def installed(listing: Mapping[str, Any]) -> dict[str, str]:
    """``{fqcn: version}`` from ``ansible-galaxy collection list --format json``: the first path that has a collection wins (the
    search-path order, which is the copy Ansible loads)."""
    out: dict[str, str] = {}
    for collections in listing.values():
        if isinstance(collections, Mapping):
            for name, info in collections.items():
                if name not in out:
                    out[name] = str((info or {}).get("version") or "") if isinstance(info, Mapping) else ""
    return out


def problems(wanted: Sequence[tuple[str, str | None]], found: Mapping[str, str]) -> list[dict[str, Any]]:
    """Every collection that is missing or below its minimum: ``{name, minimum, installed}`` (installed ``None`` when missing)."""
    out = []
    for name, minimum in wanted:
        version = found.get(name)
        if version is None:
            out.append({"name": name, "minimum": minimum, "installed": None})
        elif minimum and (not version or version_tuple(version) < version_tuple(minimum)):
            out.append({"name": name, "minimum": minimum, "installed": version or "unknown"})
    return out


def describe(items: Sequence[Mapping[str, Any]]) -> str:
    """``community.docker (missing), ansible.posix 1.4.0 < 1.5.0``."""
    return ", ".join(f"{p['name']} (missing)" if p["installed"] is None else f"{p['name']} {p['installed']} < {p['minimum']}"
                     for p in items)


def _short(path: Path) -> str:
    """A path under the home directory as ``~/...`` (the shell expands it), so the command stays short and runnable."""
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def remedy_command(venv_bin: Path, requirements: str = REQUIREMENTS) -> str:
    """Both install paths, in the same venv: Galaxy, else (a Galaxy outage) pip's bootstrap and the pinned ``ansible`` package."""
    galaxy, python = _short(venv_bin / "ansible-galaxy"), _short(venv_bin / "python")
    return (f"{galaxy} collection install -r {requirements} || "
            f"{{ {python} -m ensurepip --upgrade && {python} -m pip install ansible=={PINNED_ANSIBLE_VERSION}; }}")


def check(*, galaxy: Path, requirements: Path, run: Run = default_run) -> dict[str, Any]:
    """``{"ok", "missing": [...], "collections": str, "reason", "command"}``. Read-only; never contacts a host."""
    venv_bin = galaxy.parent
    wanted = required(requirements)
    rc, out = run([str(galaxy), "collection", "list", "--format", "json"])
    reason = ""
    try:
        listing = json.loads(out) if rc == 0 else None
    except ValueError:
        listing = None
    if not isinstance(listing, Mapping):
        reason = (f"{galaxy} is not installed in this venv" if rc == 127 else
                  f"`{galaxy.name} collection list --format json` failed (exit {rc})")
        listing = {}
    missing = problems(wanted, installed(listing))
    return {"ok": not missing, "missing": missing, "collections": describe(missing), "reason": reason,
            "command": None if not missing else remedy_command(venv_bin, REQUIREMENTS)}


def venv_check(repo_root: Path, python: str | None = None, run: Run = default_run) -> dict[str, Any]:
    """:func:`check` for the venv of ``python`` (default: the running interpreter, ``sys.executable``'s directory, not resolved, so a
    venv's symlinked python stays in the venv) against ``<repo_root>/ansible/requirements.yml``. An unreadable requirements file fails
    closed (``ok`` false, with the reason)."""
    venv_bin = Path(python or sys.executable).parent
    try:
        return check(galaxy=venv_bin / "ansible-galaxy", requirements=repo_root / REQUIREMENTS, run=run)
    except ValueError as exc:
        return {"ok": False, "missing": [], "collections": "", "reason": str(exc)[:200], "command": remedy_command(venv_bin)}


def message(result: Mapping[str, Any]) -> str:
    """The one-line stop message (also the Ansible role's fail_msg)."""
    why = f" ({result['reason']})" if result.get("reason") else ""
    return (f"{CODE}: this workstation's Ansible collections do not meet {REQUIREMENTS}: {result['collections']}{why}. "
            f"Nothing was contacted. Install them in the same venv, then run this again: {result['command']}")


def main(argv: Sequence[str] | None = None, run: Run = default_run, out=None) -> int:
    parser = argparse.ArgumentParser(description="Check the venv's Ansible collections against ansible/requirements.yml (read-only).")
    parser.add_argument("--requirements", default=REQUIREMENTS)
    parser.add_argument("--galaxy", default=str(Path(sys.executable).parent / "ansible-galaxy"),
                        help="the venv's ansible-galaxy (default: next to this Python)")
    args = parser.parse_args(argv)
    out = out or sys.stdout
    try:
        result = check(galaxy=Path(args.galaxy), requirements=Path(args.requirements), run=run)
    except ValueError as exc:
        result = {"ok": False, "missing": [], "collections": "", "reason": str(exc)[:200],
                  "command": remedy_command(Path(args.galaxy).parent)}
    result["code"] = None if result["ok"] else CODE
    result["message"] = "" if result["ok"] else message(result)[:600]
    print(json.dumps(result), file=out)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
