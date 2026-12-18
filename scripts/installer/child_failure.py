#!/usr/bin/env python3
"""A redacted summary of a failed child playbook whose output is hidden by ``no_log`` (AC-12, 2026-12-16).
The clean-slate runs its teardowns as child playbooks and registers their output with ``no_log`` (it may contain tokens). A failure then
read only "The command exited with a non-zero return code", so its cause was not diagnosable from the log. This reads the child's output
and returns what is needed to diagnose it, with every secret value replaced by ``<redacted>``: the failed task, its status (``FAILED`` or
``UNREACHABLE``), the delegated host, the return code and the error text (``msg``, else ``stderr``; for a result hidden by ``no_log``,
that it was hidden). Bounded lengths.
    child_failure.py --rc N --secrets-first-line  < input     # first line: a JSON array of secret values; then the child's output
    child_failure.py --rc N [--secret-env NAME ...] < child-output
The secrets travel on stdin, never on a command line or in an environment Ansible would put on one (``environment:`` becomes
``sh -c 'NAME=value …'`` on the target, measured 2026-12-16).
"""
from __future__ import annotations
import argparse
import json
import os
import re
import sys
from typing import Any, Iterable
_TASK = re.compile(r"^TASK \[(?P<name>.*)\] \**\s*$")
_FATAL = re.compile(r"^(?:fatal|failed): \[(?P<host>[^\]]+)\](?: \(item=[^)]*\))?: (?P<status>FAILED|UNREACHABLE)! => (?P<body>.*)$")
MAX = 400
def _redact(text: str, secrets: Iterable[str]) -> str:
    for secret in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        text = text.replace(secret, "<redacted>")
    return text
def summarise(output: str, rc: int, secrets: Iterable[str]) -> dict[str, Any]:
    secrets = list(secrets)
    task, found = None, None
    for line in output.splitlines():
        m = _TASK.match(line)
        if m:
            task = m.group("name")
            continue
        m = _FATAL.match(line)
        if m:
            found = (task, m)
    if found is None:
        return {"task": None, "status": None, "host": None, "rc": rc, "censored": False,
                "error": f"the child playbook printed no failed task (exit {rc})"}
    task, m = found
    host = m.group("host").split(" -> ")[-1]
    try:
        body = json.loads(m.group("body"))
    except ValueError:
        body = {"msg": m.group("body")}
    censored = "censored" in body
    if censored:
        error = "the task's result is hidden by no_log (it handles a secret); the task name is the cause to look at"
    else:
        error = str(body.get("msg") or body.get("stderr") or body.get("stdout") or "no message")
    return {"task": _redact(task or "?", secrets)[:200], "status": m.group("status"), "host": _redact(host, secrets)[:100], "rc": rc,
            "censored": censored, "error": _redact(" ".join(error.split()), secrets)[:MAX]}
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="A redacted summary of a failed child playbook (stdin: its output).")
    ap.add_argument("--rc", type=int, required=True)
    ap.add_argument("--secret-env", action="append", default=[], help="name of an environment variable whose value is redacted")
    ap.add_argument("--secrets-first-line", action="store_true", help="the first stdin line is a JSON array of values to redact")
    a = ap.parse_args(argv)
    text = sys.stdin.read()
    secrets = [os.environ.get(n, "") for n in a.secret_env]
    if a.secrets_first_line:
        first, _, text = text.partition("\n")
        try:
            secrets += [str(v) for v in json.loads(first or "[]")]
        except ValueError:
            pass
    json.dump(summarise(text, a.rc, secrets), sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    return 0
if __name__ == "__main__":
    sys.exit(main())
