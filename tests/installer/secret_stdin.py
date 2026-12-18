"""Test helper for the secret-on-stdin contract (token-not-on-argv MR, owner decision 2026-12-16).

A task that hands a secret to a command reads it from stdin in front of the command:

    argv: ['sh', '-c', '[ -t 0 ] && exec </dev/null; IFS= read -r BAO_TOKEN; export BAO_TOKEN; exec "$0" "$@"',
           'docker', 'exec', '-e', 'BAO_TOKEN', ...]
    stdin: "{{ token }}"                       # one line per name, in read order, then any data the command reads

The value is never on an argv and never in the task's ``environment:`` (Ansible puts that on the target's ``sh -c``
line). These helpers let a structural test look past the prefix at the command it wraps, and ask which stdin line
carries which name.
"""
from __future__ import annotations
import re

#: The prefix script: the terminal guard, one ``IFS= read -r NAME;`` per secret, then ``export NAMES; exec "$0" "$@"``.
#: The guard (``[ -t 0 ] && exec </dev/null;``) matters when the stdin renders empty: Ansible then passes no stdin, and under
#: ``ssh -tt`` the shell would wait on the inherited terminal forever (AC-12 run 5).
TTY_GUARD = "[ -t 0 ] && exec </dev/null;"
PREFIX = re.compile(r"^\s*(\[ -t 0 \] && exec </dev/null;\s*)?((?:IFS= read -r [A-Za-z_][A-Za-z0-9_]*;\s*)+)"
                    r"export ([A-Za-z_][A-Za-z0-9_ ]*);\s*exec \"\$0\" \"\$@\"\s*$")
#: The same prefix as it appears in a Jinja argv expression: ``['sh', '-c', '<script>'] + (`` … ``)``, or
#: ``['sh', '-c', '<script>'] + some_argv_fact`` (the script may be split into ``'…' ~ '…'`` pieces).
_JINJA_PREFIX = re.compile(r"\{\{\s*\['sh',\s*'-c',\s*((?:'[^']*'\s*~?\s*)+)\]\s*\+\s*(\()?", re.S)


def names_of(script: str) -> list[str]:
    """The names a prefix script reads, in order (empty when ``script`` is not the prefix)."""
    m = PREFIX.match(" ".join(script.split()))
    return re.findall(r"read -r ([A-Za-z_][A-Za-z0-9_]*)", m.group(2)) if m else []


def has_tty_guard(script: str) -> bool:
    m = PREFIX.match(" ".join(script.split()))
    return bool(m and m.group(1))


def prefix_script(task: dict) -> str:
    """The task's prefix script ('' when its argv has no prefix)."""
    argv = argv_of(task)
    if isinstance(argv, list) and len(argv) >= 3 and argv[:2] == ["sh", "-c"] and names_of(str(argv[2])):
        return str(argv[2])
    if isinstance(argv, str):
        m = _JINJA_PREFIX.search(argv)
        if m:
            script = "".join(re.findall(r"'([^']*)'", m.group(1)))
            return script if names_of(script) else ""
    return ""


def unwrap(argv: list) -> tuple[list[str], list]:
    """``(names, inner_argv)`` for a list argv; ``([], argv)`` when it has no prefix."""
    if len(argv) >= 3 and argv[0] == "sh" and argv[1] == "-c":
        names = names_of(str(argv[2]))
        if names:
            return names, list(argv[3:])
    return [], list(argv)


def unwrap_text(argv_text: str) -> tuple[list[str], str]:
    """``(names, inner_text)`` for a Jinja argv string: the prefix list and its ``+ (`` … ``)`` are removed, so
    ``{{ ['sh', '-c', '…'] + (['docker', …]) }}`` becomes ``{{ ['docker', …] }}``."""
    m = _JINJA_PREFIX.search(argv_text)
    if not m:
        return [], argv_text
    script = "".join(re.findall(r"'([^']*)'", m.group(1)))
    names = names_of(script)
    if not names:
        return [], argv_text
    rest = argv_text[m.end():]
    if m.group(2):  # `+ ( … )`: drop the closing parenthesis too
        end = rest.rindex(")")
        rest = rest[:end] + rest[end + 1:]
    return names, argv_text[:m.start()] + "{{ " + rest


def argv_of(task: dict) -> object:
    for mod in ("ansible.builtin.command", "command", "ansible.builtin.shell", "shell"):
        spec = task.get(mod)
        if isinstance(spec, dict) and "argv" in spec:
            return spec["argv"]
    return None


def stdin_of(task: dict) -> str:
    for mod in ("ansible.builtin.command", "command", "ansible.builtin.shell", "shell"):
        spec = task.get(mod)
        if isinstance(spec, dict) and "stdin" in spec:
            return str(spec["stdin"])
    return ""


def stdin_names(task: dict) -> list[str]:
    """The names the task's argv prefix reads from stdin (list or Jinja argv)."""
    argv = argv_of(task)
    if isinstance(argv, list):
        return unwrap(argv)[0]
    if isinstance(argv, str):
        return unwrap_text(argv)[0]
    return []


def inner_argv(task: dict) -> object:
    """The task's argv without the prefix (a list, or the Jinja text)."""
    argv = argv_of(task)
    if isinstance(argv, list):
        return unwrap(argv)[1]
    if isinstance(argv, str):
        return unwrap_text(argv)[1]
    return argv


def stdin_lines(task: dict) -> list[str]:
    """The task's stdin template split into the lines it renders to: a newline inside ``{{ … }}`` is whitespace of
    the expression, so only a newline outside one starts a new stdin line."""
    text = re.sub(r"\{#.*?-#\}\s*", "", stdin_of(task), flags=re.S)  # `-#}` also removes the whitespace after it
    text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
    lines, cur, depth, i = [], "", 0, 0
    while i < len(text):
        if text.startswith("{{", i):
            depth += 1
            cur += "{{"
            i += 2
            continue
        if text.startswith("}}", i) and depth:
            depth -= 1
            cur += "}}"
            i += 2
            continue
        if text[i] == "\n" and not depth:
            lines.append(cur)
            cur = ""
        else:
            cur += text[i]
        i += 1
    lines.append(cur)
    return lines


#: The two forms of a secret's stdin line (fail-closed rule, owner 2026-12-17). Required: an empty value stops the task
#: before the command runs, with the error ``secret_missing: <NAME> is empty`` (even under ``failed_when: false``).
#: Allowed empty: marked, with the reason, by a ``{# stdin-may-be-empty: <reason> -#}`` comment before the line.
_REQUIRED = re.compile(r"^\{\{\s*\((.*)\)\s*\|\s*default\(undef\('secret_missing: ([A-Za-z_][A-Za-z0-9_]*) is empty'\),"
                       r"\s*true\)\s*\}\}$", re.S)
_MAY_BE_EMPTY = re.compile(r"^\{\{\s*\((.*)\)\s*\|\s*default\('',\s*true\)\s*\}\}$", re.S)


def stdin_rule(task: dict, name: str) -> tuple[str, str] | None:
    """``("required", "")``, ``("may_be_empty", reason)``, or None when the line follows neither form."""
    names = stdin_names(task)
    if name not in names:
        return None
    i = names.index(name)
    lines = stdin_lines(task)
    line = " ".join(lines[i].split()) if i < len(lines) else ""
    m = _REQUIRED.match(line)
    if m:
        return ("required", "") if m.group(2) == name else None
    if _MAY_BE_EMPTY.match(line):
        reasons = re.findall(r"\{# stdin-may-be-empty: (.*?) -#\}", stdin_of(task), re.S)
        return ("may_be_empty", " ".join(reasons[i - sum(1 for n in names[:i] if _is_required(task, n))].split())) \
            if reasons else None
    return None


def _is_required(task: dict, name: str) -> bool:
    lines, names = stdin_lines(task), stdin_names(task)
    i = names.index(name)
    return bool(_REQUIRED.match(" ".join(lines[i].split())))


def stdin_value(task: dict, name: str) -> str:
    """The stdin template line that carries ``name`` (by the prefix's read order); '' when it reads no such name."""
    names = stdin_names(task)
    if name not in names:
        return ""
    lines = stdin_lines(task)
    i = names.index(name)
    line = " ".join(lines[i].split()) if i < len(lines) else ""
    m = _REQUIRED.match(line) or _MAY_BE_EMPTY.match(line)  # the expression without its fail-closed wrapper
    return "{{ " + " ".join(m.group(1).split()) + " }}" if m else line


def reads_from_stdin(task: dict, name: str, expr_fragment: str = "") -> bool:
    """True when the task reads ``name`` from stdin, does not set it in ``environment:``, and (when given) the stdin
    line for it mentions ``expr_fragment``."""
    env = task.get("environment") if isinstance(task.get("environment"), dict) else {}
    return name in stdin_names(task) and name not in env and expr_fragment in stdin_value(task, name)
