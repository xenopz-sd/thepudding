"""The root AGENTS.md (agent-skill AS-AG-01 to 04, A5). Offline."""
from __future__ import annotations
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TEXT = (REPO / "AGENTS.md").read_text(encoding="utf-8")
_CI_RAW = (REPO / ".gitlab-ci.yml").read_text(encoding="utf-8")
#: The CI text with its pytest worker count resolved, as the job runs it (`-n "$PYTEST_WORKERS"` -> `-n 4`).
CI = _CI_RAW.replace('"$PYTEST_WORKERS"', re.search(r'^\s*PYTEST_WORKERS:\s*"([^"]+)"', _CI_RAW, re.M).group(1))


def commands() -> list[str]:
    return [line.strip() for block in re.findall(r"```bash\n(.*?)```", TEXT, flags=re.S) for line in block.splitlines() if line.strip()]


def test_it_is_short_and_sends_app_builders_to_the_skill_first():  # AS-AG-03, AS-AG-04
    assert len(TEXT.splitlines()) < 150
    head = "\n".join(TEXT.splitlines()[:8])
    assert "skills/thepudding/" in head and "(./skills/thepudding/SKILL.md)" in head


def test_the_checks_are_the_ci_s_commands():  # AS-AG-01, AS-AG-04
    checks = TEXT.split("## Checks", 1)[1].split("\n## ", 1)[0]
    lines = [line.strip() for block in re.findall(r"```bash\n(.*?)```", checks, flags=re.S) for line in block.splitlines() if line.strip()]
    assert lines
    for line in lines:
        assert line.replace("~/venv/devinfra/bin/python", "python") in CI, f"not a CI command: {line}"


def test_every_path_a_command_names_exists():  # AS-AG-04
    for line in commands():
        for token in line.split():
            if "/" in token and not token.startswith(("~", "-", "http")):
                assert (REPO / token.rstrip("/")).exists(), f"{line}: {token}"


def test_every_linked_or_quoted_repository_path_exists():
    for target in re.findall(r"\]\(\./([^)#\s]+)\)", TEXT):
        assert (REPO / target).exists(), target
    for path in re.findall(r"`((?:scripts|infra|ansible|docs|examples|skills|tests)/[A-Za-z0-9_./-]+)`", TEXT):
        if "<" not in path and "*" not in path and "NN" not in path:
            assert (REPO / path.rstrip("/")).exists(), path


def test_the_meta_tests_it_names_are_the_ones_the_ci_deselects():
    for name in re.findall(r"`(test_[a-z_]+)`", TEXT):
        assert name in CI, name


def test_it_is_complete_without_kiro():  # AS-AG-02: the public mirror has no .kiro/
    for line in TEXT.splitlines():
        if ".kiro/" in line:
            assert "primary repository" in line or "primary repository" in TEXT[TEXT.index(line):TEXT.index(line) + 300], line
    assert "](./.kiro" not in TEXT, "no link into .kiro/"


def test_it_states_the_rules_that_protect_the_platform():  # AS-AG-01
    for phrase in ("AGENT_LIVE_AUTHORIZED=1", "throwaway_guard.py", "Secrets never go into code", "One branch and one merge request",
                   "Tests first", "Stage files by name", "Never commit to `main`"):
        assert phrase in TEXT, phrase
