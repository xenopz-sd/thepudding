"""Where the tests find ``ansible-playbook``, and when a test without it skips or fails.

Lookup order: ``$THEPUDDING_ANSIBLE_PLAYBOOK`` (a path), the ``ansible-playbook`` next to the running Python (a venv or CI's
image), ``ansible-playbook`` on ``PATH``, then the developer venv ``~/venv/devinfra/bin``. A test that needs it is marked with
``needs_ansible``: it skips when none is found, except where ``THEPUDDING_REQUIRE_ANSIBLE=1`` (the CI jobs), where it runs and
fails, so a missing binary can never hide a test.
"""
from __future__ import annotations
import os
import shutil
import sys
from pathlib import Path

import pytest

REQUIRED = os.environ.get("THEPUDDING_REQUIRE_ANSIBLE") == "1"


def find() -> str | None:
    """The ``ansible-playbook`` to run, or None."""
    configured = os.environ.get("THEPUDDING_ANSIBLE_PLAYBOOK", "").strip()
    if configured:
        return configured if Path(configured).is_file() else None
    for candidate in (Path(sys.executable).parent / "ansible-playbook", shutil.which("ansible-playbook"),
                      Path.home() / "venv" / "devinfra" / "bin" / "ansible-playbook"):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def path() -> Path:
    """The binary as a Path. Where it is missing and required, a path that does not exist, so the test fails when it runs it."""
    found = find()
    return Path(found) if found else Path("/nonexistent/ansible-playbook (set THEPUDDING_ANSIBLE_PLAYBOOK or put it on PATH)")


#: Skip without ansible-playbook on a developer machine; never skip where THEPUDDING_REQUIRE_ANSIBLE=1.
needs_ansible = pytest.mark.skipif(find() is None and not REQUIRED, reason="ansible-playbook not found "
                                   "(THEPUDDING_ANSIBLE_PLAYBOOK, next to python, PATH, ~/venv/devinfra/bin)")
