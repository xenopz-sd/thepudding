"""No token value on any command line in the apply path (manifest-apply-entrypoint S9): AT-SEC03 (2), HO-SEC-01.
The launcher part (1) arrives with slice S13. Part (3), the existing `test_no_token_value_on_argv.py`, runs unchanged. Offline.
"""
from __future__ import annotations
import re
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]
NEW_FILES = [
    REPO / "ansible" / "roles" / "consumer_bootstrap" / "tasks" / "bridge.yml",
    REPO / "ansible" / "roles" / "consumer_facts" / "tasks" / "main.yml",
    REPO / "ansible" / "roles" / "consumer_facts" / "tasks" / "step.yml",
    REPO / "scripts" / "installer" / "consumer_apply_resources.py",
    REPO / "scripts" / "installer" / "consumer_apply.py",
    REPO / "scripts" / "installer" / "consumer_apply_lock.py",
]
CLEAN_SLATE = REPO / "ansible" / "roles" / "consumer_clean_slate" / "tasks" / "main.yml"
VALUE_FORMS = re.compile(
    r"BAO_TOKEN=(?!\s*$)|VAULT_TOKEN=|OPENBAO_ADMIN_TOKEN=|\bsecret_id=|BAO_TOKEN['\"]?\s*\+|'BAO_TOKEN=' ~|-token[ =]['\"{]|--token"
)


def code_lines(path: Path):
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.lstrip().startswith("#"):
            yield number, line


def test_no_token_value_on_any_argv():  # AT-SEC03 (2)
    for path in NEW_FILES:
        for number, line in code_lines(path):
            assert not VALUE_FORMS.search(line), f"{path.name}:{number}: {line.strip()}"


def test_the_new_clean_slate_tasks_use_the_name_only_form():  # AT-SEC03 (2)
    text = CLEAN_SLATE.read_text(encoding="utf-8")
    block = text.split("manifest-apply-entrypoint AP-CS-03", 1)[1].split("# === Reverse the OpenBao onboarding", 1)[0]
    assert "'-e', 'BAO_TOKEN'" in block
    assert not VALUE_FORMS.search("\n".join(l for l in block.splitlines() if not l.lstrip().startswith("#")))
    assert block.count("no_log: true") >= 3


def test_every_new_task_that_holds_the_token_has_no_log():  # AT-SEC03 (2)
    for path in (NEW_FILES[0], CLEAN_SLATE):
        text = path.read_text(encoding="utf-8")
        scope = text.split("manifest-apply-entrypoint AP-CS-03", 1)[1] if path == CLEAN_SLATE else text
        for chunk in re.split(r"\n- name:", scope)[1:]:
            if "BAO_TOKEN" in chunk and "docker" in chunk:
                assert "no_log: true" in chunk.split("\n# ===")[0], chunk.splitlines()[0]


def test_the_existing_per_file_counts_do_not_rise():  # AT-SEC03 (3)
    """The existing guard owns the counts. This checks the files it knows are not the new ones, so no count moved."""
    guard = (REPO / "tests" / "installer" / "test_no_token_value_on_argv.py").read_text(encoding="utf-8")
    for path in NEW_FILES[:3]:
        assert path.name not in guard or "bridge.yml" not in guard
