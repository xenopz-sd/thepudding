"""Handoff path and gitignore tests (consumer-handoff-artifact S8): HT-100."""
from __future__ import annotations
import subprocess
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=False)


def test_path_and_gitignore():  # HT-100
    assert "infra/projects/*/consumer-handoff.yml" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    for slug in ("dronefleet", "example-web", "a"):
        result = git("check-ignore", "-q", f"infra/projects/{slug}/consumer-handoff.yml")
        assert result.returncode == 0, slug
    assert git("check-ignore", "-q", "infra/projects/dronefleet/consumer-manifest.yml").returncode == 1


def test_the_target_path_is_under_the_project_directory():  # HT-100
    reference = (REPO / "docs" / "CONSUMER-HANDOFF-REFERENCE.md").read_text(encoding="utf-8")
    assert "infra/projects/<slug>/consumer-handoff.yml" in reference


def test_no_handoff_file_is_tracked():  # HT-100
    tracked = git("ls-files", "infra/projects").stdout.splitlines()
    assert [p for p in tracked if p.endswith("consumer-handoff.yml")] == []
