"""Offline guard: no `BAO_TOKEN=<value>` on a command line, in a task, a template or a script (WS-C62, closed by the
token-not-on-argv MR, owner decision 2026-12-16).
Passing `-e BAO_TOKEN=<value>` puts the token on that process's argv for the call's duration (`ps`,
/proc/<pid>/cmdline). The earlier allowlist of grandfathered call sites is gone: every site now passes the NAME only
(`-e BAO_TOKEN`), and the value reaches the Docker CLI's environment without a command line:
    * a task reads it from stdin:   argv: ['sh', '-c', 'IFS= read -r BAO_TOKEN; export BAO_TOKEN; exec "$0" "$@"',
                                           'docker', 'exec', '-e', 'BAO_TOKEN', <container>, 'bao', ...]
                                    stdin: "{{ token }}"
    * a shell script uses an assignment prefix:   BAO_TOKEN="${TOKEN}" docker exec -e BAO_TOKEN ...
A task's `environment:` is NOT a safe channel: Ansible runs the module as `sh -c 'BAO_TOKEN=<value> python3 ...'`.
The rendered-task guard (test_no_secret_on_a_command_line.py) covers that for every secret; this text scan also
reads the templates and scripts that guard does not render.
"""
from __future__ import annotations
import re
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]
_PATTERN = re.compile(r"""BAO_TOKEN=['"]?\s*~|BAO_TOKEN=\{\{|-e\s+['"]?BAO_TOKEN=\S""")
def _hits() -> dict[str, int]:
    out: dict[str, int] = {}
    files = sorted(set(REPO.glob("ansible/**/*.yml")) | set(REPO.glob("ansible/**/*.j2"))
                   | set(REPO.glob("scripts/**/*.py")) | set(REPO.glob("scripts/**/*.sh")))
    for f in files:
        n = 0
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith("#"):
                continue
            n += len(_PATTERN.findall(line))
        if n:
            out[str(f.relative_to(REPO))] = n
    return out
def test_scan_is_not_vacuous():
    files = list(REPO.glob("ansible/roles/*/tasks/*.yml"))
    assert len(files) > 50, "ansible task glob found too few files"
    assert _PATTERN.search("'-e', 'BAO_TOKEN=' ~ token") and _PATTERN.search("BAO_TOKEN={{ t }}")
    assert _PATTERN.search('  -e "BAO_TOKEN=${SNAPSHOT_TOKEN}" \\')
    assert not _PATTERN.search("'-e', 'BAO_TOKEN', container"), "the name-only form must not match"
    assert not _PATTERN.search('BAO_TOKEN="${SNAPSHOT_TOKEN}" docker exec -e BAO_TOKEN'), "an assignment prefix is safe"
def test_no_token_value_on_a_command_line():
    hits = _hits()
    assert not hits, (
        "`BAO_TOKEN=<value>` on a command line (puts the token in the process list). Pass the name only "
        f"(`-e BAO_TOKEN`) and the value on stdin (see this module's docstring): {hits}"
    )
