"""Where a consumer manifest lives, and its copy in the clone (agent-skill AS-MAN-01 to 07).

A manifest inside the clone keeps the v0.19.0 rules: ``infra/projects/<slug>/consumer-manifest.yml``. A manifest outside the clone (the
application's own repository) is **external**: ``apply`` syncs it into the clone, which stays the owner of the registry, the Terraform
roots and the state; the other actions run the playbook on a snapshot under ``.apply-state/manifests/<slug>/``. Every command a result
gives for an external manifest names absolute paths, so it runs from any directory.

Pure functions plus two small file writers (atomic). No network, no subprocess.
"""
from __future__ import annotations
import contextlib
import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

__all__ = ["Location", "LocationError", "resolve_arg", "locate", "sync_decision", "snapshot", "copy_handoff", "launcher", "discard",
           "display", "handoff_sha", "write_clone_copy", "SAFE_PATH"]

SAFE_PATH = re.compile(r"^[A-Za-z0-9_./~-]+$")
CLONE_MANIFEST = "infra/projects/{slug}/consumer-manifest.yml"
CLONE_HANDOFF = "infra/projects/{slug}/consumer-handoff.yml"
SNAPSHOT_DIR = ".apply-state/manifests"
HANDOFF_NAME = "consumer-handoff.yml"


class LocationError(Exception):
    """A manifest location the launcher refuses: ``code`` is the error code, the exit code is always 2."""

    def __init__(self, code: str, message: str, context: Mapping[str, str] | None = None):
        super().__init__(message)
        self.code, self.context = code, dict(context or {})


@dataclass(frozen=True)
class Location:
    external: bool
    source: Path          # the file the user gave, resolved
    clone_rel: str        # infra/projects/<slug>/consumer-manifest.yml (inside the clone)
    slug: str

    @property
    def handoff_rel(self) -> str:
        return CLONE_HANDOFF.format(slug=self.slug)

    @property
    def handoff_copy(self) -> Path | None:
        return self.source.parent / HANDOFF_NAME if self.external else None


def resolve_arg(arg: str, repo_root: Path, cwd: Path | None = None) -> Path:
    """AS-MAN-05: absolute stays; relative resolves against the working directory when the file exists there, else against the clone."""
    path = Path(arg).expanduser()
    if path.is_absolute():
        return path.resolve()
    here = (cwd or Path.cwd()) / path
    return here.resolve() if here.exists() else (repo_root / path).resolve()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root.resolve())
        return True
    except ValueError:
        return False


def locate(manifest: Path, repo_root: Path, slug: str) -> Location:
    """AS-MAN-01. Inside the clone: the directory must be ``infra/projects/<slug>`` (slug_path_mismatch). Outside: any directory."""
    root = repo_root.resolve()
    clone_rel = CLONE_MANIFEST.format(slug=slug)
    if _inside(manifest, root):
        if manifest.parent.name != slug:
            raise LocationError("slug_path_mismatch", f"The manifest directory '{manifest.parent.name}' differs from the slug '{slug}'.")
        return Location(False, manifest, str(manifest.relative_to(root)), slug)
    if not SAFE_PATH.match(display(manifest)):
        raise LocationError("manifest_path_unsupported", "The manifest path may hold only letters, digits and _ . / - (AS-MAN-02a).",
                            {"reason": "manifest"})
    return Location(True, manifest, clone_rel, slug)


def display(path: Path) -> str:
    """The path as a command shows it: the home directory as ``~``."""
    text, home = str(path), str(Path.home())
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def launcher(repo_root: Path, external: bool) -> str:
    """The launcher a command names: relative inside the clone (v0.19.0), absolute for an external manifest (AS-MAN-04)."""
    script = "scripts/installer/consumer_apply.py"
    return f"~/venv/devinfra/bin/python {display(repo_root.resolve() / script) if external else script}"


def sync_decision(source: bytes, clone: bytes | None, handoff_sha: str | None) -> str:
    """AS-MAN-02: ``write``, ``keep`` or ``conflict``."""
    if clone is None:
        return "write"
    if clone == source:
        return "keep"
    if handoff_sha and hashlib.sha256(clone).hexdigest() == handoff_sha:
        return "write"
    return "conflict"


def _write_atomic(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def handoff_sha(handoff: Path) -> str | None:
    import yaml  # noqa: PLC0415 (only for the sync decision)
    try:
        doc = yaml.safe_load(handoff.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    sha = ((doc.get("manifest") or {}) if isinstance(doc, dict) else {}).get("sha256")
    return sha if isinstance(sha, str) else None


def snapshot(location: Location, repo_root: Path) -> str:
    """The playbook path for the actions other than ``apply``: the clone path inside the clone, else a snapshot of the source in its
    own directory under ``.apply-state/manifests/`` (mode 0700/0600, one per run, removed by ``discard``)."""
    if not location.external:
        return location.clone_rel
    base = repo_root / SNAPSHOT_DIR
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = Path(tempfile.mkdtemp(prefix=f"{location.slug}-", dir=base))
    _write_atomic(directory / "consumer-manifest.yml", location.source.read_bytes(), 0o600)
    return str((directory / "consumer-manifest.yml").relative_to(repo_root))


def discard(rel: str | None, repo_root: Path) -> None:
    """Remove a snapshot written by ``snapshot``. Anything else (the clone copy, ``None``) is left alone."""
    if not rel or not rel.startswith(SNAPSHOT_DIR + "/"):
        return
    path = repo_root / rel
    with contextlib.suppress(OSError):
        path.unlink()
    with contextlib.suppress(OSError):
        path.parent.rmdir()


def copy_handoff(location: Location, repo_root: Path) -> bool:
    """AS-MAN-03: the same bytes beside an external manifest. Returns whether a copy was written."""
    if not location.external:
        return False
    source = repo_root / location.handoff_rel
    if not source.is_file():
        return False
    _write_atomic(location.handoff_copy, source.read_bytes())  # type: ignore[arg-type]
    return True


def write_clone_copy(location: Location, repo_root: Path) -> None:
    """Write the source into the clone after ``sync_decision`` said ``write`` (the launcher decides first, before any change)."""
    _write_atomic(repo_root / location.clone_rel, location.source.read_bytes())
