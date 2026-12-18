"""The secret-on-stdin prefix never waits on a terminal (AC-12 run 5).

When a task's ``stdin:`` renders empty (an unset token), Ansible passes no stdin at all, so the command inherits the module's
stdin. Under ``ssh -tt`` that is a terminal, and ``read`` waited on it forever (run 5 hung 28 min in SVC-06's child svc-01 run).
Every prefix therefore starts with ``[ -t 0 ] && exec </dev/null;``: an empty stdin reads as an empty value, as the earlier
``-e BAO_TOKEN=`` form did.
"""
from __future__ import annotations
import os
import pty
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import secret_stdin  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
GUARDED = '[ -t 0 ] && exec </dev/null; IFS= read -r X; export X; exec "$0" "$@"'
UNGUARDED = 'IFS= read -r X; export X; exec "$0" "$@"'
SHOW = ["sh", "-c", 'printf "[%s]" "$X"']


def _tasks():
    def walk(node):
        if isinstance(node, list):
            for item in node:
                yield from walk(item)
        elif isinstance(node, dict):
            yield node
            for key in ("block", "rescue", "always", "tasks", "pre_tasks", "post_tasks", "handlers"):
                yield from walk(node.get(key) or [])
    for path in sorted((REPO / "ansible").rglob("*.yml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        for task in walk(data):
            yield path.relative_to(REPO), task


def test_every_prefix_starts_with_the_terminal_guard():
    prefixed, missing = 0, []
    for rel, task in _tasks():
        script = secret_stdin.prefix_script(task)
        if script:
            prefixed += 1
            if not secret_stdin.has_tty_guard(script):
                missing.append(f"{rel}: {task.get('name')}")
        shell = task.get("ansible.builtin.shell")
        cmd = shell.get("cmd", "") if isinstance(shell, dict) else ""
        if "read -r" in cmd and secret_stdin.TTY_GUARD + " IFS= read -r" not in " ".join(cmd.split()):
            missing.append(f"{rel}: {task.get('name')} (shell)")
    assert prefixed > 150, prefixed
    assert missing == [], "a secret-on-stdin read without the terminal guard:\n" + "\n".join(missing)


def _run(script: str, stdin) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", "-c", script, *SHOW], stdin=stdin, capture_output=True, text=True, timeout=5)


def test_the_guarded_prefix_reads_an_empty_value_from_a_terminal_and_does_not_wait():
    master, slave = pty.openpty()
    try:
        assert _run(GUARDED, slave).stdout == "[]"
    finally:
        os.close(master)
        os.close(slave)


def test_the_guarded_prefix_still_reads_the_value_from_a_pipe():
    proc = subprocess.run(["sh", "-c", GUARDED, *SHOW], input="tok-123\nrest\n", capture_output=True, text=True, timeout=5)
    assert proc.stdout == "[tok-123]"


def test_without_the_guard_the_prefix_waits_on_a_terminal():  # non-vacuity: the hang of run 5
    master, slave = pty.openpty()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            subprocess.run(["sh", "-c", UNGUARDED, *SHOW], stdin=slave, capture_output=True, text=True, timeout=2)
    finally:
        os.close(master)
        os.close(slave)


# --- fail-closed: an empty secret stops the task before its command runs (owner 2026-12-17) --------------------------------
#: The reviewed cases where an empty value is legitimate. Everything else is required.
MAY_BE_EMPTY = {
    "OPENBAO_ADMIN_TOKEN": "a child run (it checks the token where it uses it) or the Grafana seed's extra export",
    "MAILCATCHER_UI_PASSWORD": "native auth off",
    "ZITADEL_PROVISION_TOKEN": "an optional override in svc06_bootstrap",
}


def _child_or_seed(rel, task) -> bool:
    inner = secret_stdin.inner_argv(task)
    text = inner if isinstance(inner, str) else " ".join(map(str, inner))
    return ("ansible-playbook" in text or "configurator_argv" in text or "_playbook }}" in text
            or str(rel).endswith("obs_bootstrap/tasks/seed_grafana_admin.yml"))


def test_every_stdin_secret_is_required_or_marked_as_allowed_empty():
    required, marked, wrong = 0, 0, []
    for rel, task in _tasks():
        for name in secret_stdin.stdin_names(task):
            rule = secret_stdin.stdin_rule(task, name)
            if rule is None:
                wrong.append(f"{rel}: {task.get('name')}: {name} follows neither form")
            elif rule[0] == "required":
                required += 1
            else:
                marked += 1
                if not rule[1] or name not in MAY_BE_EMPTY:
                    wrong.append(f"{rel}: {task.get('name')}: {name} is marked allowed-empty ({rule[1]!r}) but is not a reviewed case")
                elif name == "OPENBAO_ADMIN_TOKEN" and not _child_or_seed(rel, task):
                    wrong.append(f"{rel}: {task.get('name')}: the admin token may be empty only when it is passed to a child run")
    assert required > 150 and marked < 30, (required, marked)
    assert wrong == [], "\n".join(wrong)


def test_the_postgres_probes_require_the_password():
    tasks = yaml.safe_load((REPO / "ansible/roles/postgres-server/tasks/main.yml").read_text(encoding="utf-8"))
    probes = [t for t in tasks if isinstance(t, dict) and "IFS= read -r PGPASSWORD" in str(t.get("ansible.builtin.shell", ""))]
    assert len(probes) == 2
    for t in probes:
        assert "secret_missing: PGPASSWORD is empty" in str(t["ansible.builtin.shell"]["stdin"]), t["name"]


def _playbook(tmp_path, stdin_line: str, failed_when_false: bool):
    marker = tmp_path / "ran"
    task = {"name": "t", "ansible.builtin.command": {
        "argv": ["sh", "-c", f"{GUARDED.replace(' exec \"$0\" \"$@\"', '')} printf '[%s]' \"$X\" > {marker}"],
        "stdin": stdin_line}, "no_log": True}
    if failed_when_false:
        task["failed_when"] = False
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": {"tok": "", "good": "v-123"},
             "tasks": [task]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
    import ansible_bin
    proc = subprocess.run([str(ansible_bin.path()), "-i", "localhost,", str(tmp_path / "play.yml")],
                          capture_output=True, text=True, timeout=120, env={**os.environ, "ANSIBLE_NOCOLOR": "1"})
    return proc, (marker.read_text() if marker.exists() else None)


REQUIRED_FORM = "{{ (%s)\n   | default(undef('secret_missing: X is empty'), true) }}"
MAY_BE_EMPTY_FORM = "{# stdin-may-be-empty: a test -#}\n{{ (%s) | default('', true) }}"


def test_the_two_forms_are_the_ones_the_roles_use():
    task = {"ansible.builtin.command": {"argv": ["sh", "-c", GUARDED], "stdin": REQUIRED_FORM % "tok"}}
    assert secret_stdin.stdin_rule(task, "X") == ("required", "")
    task["ansible.builtin.command"]["stdin"] = MAY_BE_EMPTY_FORM % "tok"
    assert secret_stdin.stdin_rule(task, "X") == ("may_be_empty", "a test")


@pytest.mark.parametrize("failed_when_false", [False, True])
def test_a_required_empty_secret_stops_the_task_and_the_command_never_runs(tmp_path, failed_when_false):
    pytest.importorskip("ansible")
    proc, ran = _playbook(tmp_path, REQUIRED_FORM % "tok", failed_when_false)
    assert proc.returncode != 0 and "secret_missing: X is empty" in proc.stdout + proc.stderr
    assert ran is None, "the command must not run"


def test_a_required_secret_with_a_value_reaches_the_command(tmp_path):
    pytest.importorskip("ansible")
    proc, ran = _playbook(tmp_path, REQUIRED_FORM % "good", False)
    assert proc.returncode == 0 and ran == "[v-123]"


def test_a_marked_secret_may_be_empty(tmp_path):
    pytest.importorskip("ansible")
    proc, ran = _playbook(tmp_path, MAY_BE_EMPTY_FORM % "tok", False)
    assert proc.returncode == 0 and ran == "[]"
