"""The maintainer's node name is not in the repository (spec: fix-inventory-defaults R3, AC-4; owner decision: ``shrimp`` is private).

Outside the test directories and ``.kiro/`` no tracked file names it. The one exception is the throwaway guard's allow-list, which holds
real cluster identities (it is not documentation, and it is a private path of the release export).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NAME = "shrimp"
#: Files that may name a real node, both private paths of the export: the throwaway allow-list (real cluster identities) and the
#: export's own list of names it refuses.
EXCEPTIONS = {"scripts/installer/throwaway-clusters.yml", "scripts/release/private-names.txt"}


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout.split("\n")
    return [p for p in out if p and not p.startswith(".kiro/") and "/tests/" not in f"/{p}" and not p.startswith("tests/")]


def test_no_tracked_file_outside_the_tests_names_the_node():
    found = []
    for rel in _tracked():
        if rel in EXCEPTIONS:
            continue
        path = REPO / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        if NAME in text.lower():
            found.append(rel)
    assert found == []


def test_the_exceptions_are_private_paths_of_the_export():
    private = (REPO / "scripts" / "release" / "private-paths.txt").read_text(encoding="utf-8").split()
    for rel in EXCEPTIONS:
        assert rel in private or any(rel.startswith(p) for p in private if p.endswith("/")), rel


def test_the_export_refuses_the_name():
    names = (REPO / "scripts" / "release" / "private-names.txt").read_text(encoding="utf-8").splitlines()
    assert NAME in [n.strip() for n in names]
