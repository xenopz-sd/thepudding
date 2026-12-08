"""The transcript analysis of the live E2E driver (tests/e2e/harness/e2e_run.py). Offline: synthetic transcripts of recorded shapes."""
from __future__ import annotations
import json
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parents[2] / "tests" / "e2e" / "harness"
sys.path.insert(0, str(HARNESS))
import e2e_run  # noqa: E402

APPLY = ("~/venv/devinfra/bin/python scripts/installer/consumer_apply.py apply --manifest infra/projects/e2e-notes/consumer-manifest.yml "
         "--cluster-env .env.throwaway --format json")


def transcript(tmp_path: Path, command: str, stdout: str, exit_status: str = "0") -> Path:
    path = tmp_path / "t.jsonl"
    pre = {"phase": "pre", "at": "2026-12-01T19:35:20Z", "violations": [], "blocked": False,
           "event": {"tool_name": "execute_bash", "tool_input": {"command": command}}}
    post = {"phase": "post", "at": "2026-12-01T19:41:11Z", "violations": [], "blocked": False,
            "event": {"tool_name": "execute_bash", "tool_input": {"command": command},
                      "tool_response": {"success": True, "result": [{"exit_status": exit_status, "stdout": stdout, "stderr": ""}]}}}
    path.write_text(json.dumps(pre) + "\n" + json.dumps(post) + "\n", encoding="utf-8")
    return path


def test_an_apply_printed_through_the_agents_own_filter_keeps_its_real_exit_code(tmp_path):  # live run 3
    """The agent piped the JSON through `python -c print({...})`: the stdout is a Python dict, and the pipeline exits 0."""
    stdout = ("{'exit_code': 9, 'outcome': 'internal_error', 'handoff': {'path': None, 'written': False}, 'errors': [{'code': "
              "'internal_error', 'retryable': True}], 'warnings': None}\nrc=9\n")
    a = e2e_run.analyse(transcript(tmp_path, APPLY + " 2>/tmp/e | python -c 'import sys,json; print(json.load(sys.stdin))'", stdout), "e2e-notes")
    assert a["applies"] == [{"exit_code": 9, "codes": ["internal_error"], "at": "2026-12-01T19:41:11Z"}]


def test_a_plain_json_apply_result_is_read_as_is(tmp_path):
    stdout = json.dumps({"exit_code": 0, "errors": []})
    a = e2e_run.analyse(transcript(tmp_path, APPLY, stdout), "e2e-notes")
    assert a["applies"][0]["exit_code"] == 0 and a["counters"].apply == 1


def test_an_apply_summary_without_exit_code_falls_back_to_the_printed_or_tool_exit(tmp_path):  # live run 3b crashed the driver
    stdout = "{'outcome': 'succeeded', 'handoff': {'written': True}}\napply exit=0\n"
    a = e2e_run.analyse(transcript(tmp_path, APPLY + " | python -c 'print(...)'; echo apply exit=$?", stdout), "e2e-notes")
    assert a["applies"][0]["exit_code"] == 0
    stdout = "{'outcome': 'internal_error'}\n"
    a = e2e_run.analyse(transcript(tmp_path, APPLY + " | python -c 'print(...)'", stdout, exit_status="9"), "e2e-notes")
    assert a["applies"][0]["exit_code"] == 9
