#!/usr/bin/env python3
"""Pure ``${...}`` substitution for the Consumer_Manifest (manifest-v2-contract MC-SUB-01 to 07).

Syntax: ``${name}`` with ``name`` matching ``^[a-z][a-z0-9_.]*$``, and ``$${`` for a literal
``${``. Nothing else is recognised: no defaults, filters, nesting or expressions.

One pass over the original string. A substituted value is never scanned again, so a value that
contains ``${`` cannot start a second substitution (MC-SUB-05). Pure and stdlib-only: the caller
decides which strings may contain a reference and which variables exist.
"""

from __future__ import annotations

import re
from typing import Mapping, NamedTuple

__all__ = ["NAME_RE", "Problem", "resolve", "contains_reference"]

#: A variable name (MC-SUB-01).
NAME_RE = re.compile(r"^[a-z][a-z0-9_.]*\Z")

_SCAN = re.compile(r"\$\$\{|\$\{([^}]*)\}|\$\{")


class Problem(NamedTuple):
    """One problem found while resolving a string.

    ``kind`` is ``undefined`` (a well-formed name with no value) or ``malformed`` (an unclosed
    ``${`` or a name outside :data:`NAME_RE`). ``name`` is the text between the braces, or ``""``.
    """

    kind: str
    name: str


def contains_reference(value: str) -> bool:
    """True when ``value`` has a ``${`` anywhere, escaped or not (such a string is not plain)."""
    return "${" in value


def resolve(value: str, variables: Mapping[str, str | None]) -> tuple[str, list[Problem]]:
    """Resolve ``${name}`` references in ``value`` in one left-to-right pass.

    ``variables`` maps a name to its value; a name that is missing or mapped to ``None`` is
    undefined. Returns the resolved string and the problems found. A reference with a problem is
    left as written in the returned string, so the caller reports an error and never uses it.
    """
    problems: list[Problem] = []
    out: list[str] = []
    last = 0
    for match in _SCAN.finditer(value):
        out.append(value[last : match.start()])
        last = match.end()
        text = match.group(0)
        if text == "$${":
            out.append("${")
            continue
        name = match.group(1)
        if name is None:  # an unclosed "${"
            problems.append(Problem("malformed", ""))
            out.append(text)
        elif not NAME_RE.match(name):
            problems.append(Problem("malformed", name))
            out.append(text)
        elif variables.get(name) is None:
            problems.append(Problem("undefined", name))
            out.append(text)
        else:
            out.append(str(variables[name]))
    out.append(value[last:])
    return "".join(out), problems
