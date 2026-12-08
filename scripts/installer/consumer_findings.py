#!/usr/bin/env python3
"""Findings, result and rendering for the Consumer_Manifest validator.

Feature: manifest-v2-contract (MC-OUT-01 to MC-OUT-08, design "Findings and result").

Pure and stdlib-only. The stable error-code catalogue exists once, in
``consumer-validation-result.schema.json`` (the ``code`` enum); this module reads it,
so the Python code holds no second copy (MC-SCH-03).

A :class:`Finding` is one problem or warning with a stable ``code``, an RFC 6901 ``path``,
a message, an optional hint and optional machine-readable context. A :class:`Result`
carries the findings plus the exit code (MC-OUT-06) and renders as text or JSON
(MC-OUT-04, MC-OUT-05). Rendering is deterministic: no timestamp, sorted keys.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

__all__ = [
    "CODES",
    "POLICY_CODES",
    "WARNING_CODES",
    "USAGE_CODES",
    "VALUE_MAX_LENGTH",
    "RESULT_SCHEMA_PATH",
    "Finding",
    "Result",
    "make_finding",
    "pointer",
    "dotted",
    "exit_code",
    "render_text",
    "render_json",
]

RESULT_SCHEMA_PATH = Path(__file__).resolve().with_name("consumer-validation-result.schema.json")

#: Longest string kept in a message, hint or context value (MC-OUT-08).
VALUE_MAX_LENGTH = 200


def _load_codes() -> tuple[str, ...]:
    schema = json.loads(RESULT_SCHEMA_PATH.read_text(encoding="utf-8"))
    return tuple(schema["$defs"]["finding"]["properties"]["code"]["enum"])


#: The stable code catalogue, read from the result schema (single copy).
CODES: tuple[str, ...] = _load_codes()

#: Policy-class codes (MC-OUT-06 exit code 3).
POLICY_CODES = frozenset(
    {"reserved_name", "host_collision", "redirect_host_collision", "quota_exceeded", "dev_flag_denied"}
)

#: Codes whose severity is ``warning``.
WARNING_CODES = frozenset({"schema_version_missing", "roles_not_asserted"})

#: Codes that mean the validation could not run (exit 2).
USAGE_CODES = frozenset({"file_unreadable", "usage_error", "policy_unavailable"})


def _truncate(value: Any) -> Any:
    """Cut every string inside ``value`` to :data:`VALUE_MAX_LENGTH` characters."""
    if isinstance(value, str):
        return value if len(value) <= VALUE_MAX_LENGTH else value[: VALUE_MAX_LENGTH - 3] + "..."
    if isinstance(value, (list, tuple)):
        return [_truncate(v) for v in value]
    if isinstance(value, Mapping):
        return {str(k): _truncate(v) for k, v in value.items()}
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return _truncate(str(value))


@dataclass(frozen=True)
class Finding:
    """One validation finding (MC-OUT-02)."""

    code: str
    severity: str
    path: str
    message: str
    hint: str | None = None
    context: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "severity": self.severity,
            "path": self.path,
            "message": self.message,
        }
        if self.hint is not None:
            out["hint"] = self.hint
        if self.context:
            out["context"] = self.context
        return out


def make_finding(
    code: str,
    path: str,
    message: str,
    hint: str | None = None,
    context: Mapping[str, Any] | None = None,
    severity: str | None = None,
) -> Finding:
    """Build a :class:`Finding`, checking the code and truncating every value (MC-OUT-08).

    The severity follows the code unless ``severity="warning"`` is passed: a problem in ANOTHER
    project's manifest is a warning on the manifest being validated, whatever its code.
    """
    if code not in CODES:
        raise ValueError(f"unknown finding code {code!r}")
    if severity not in (None, "warning"):
        raise ValueError("severity may only be overridden to 'warning'")
    severity = severity or ("warning" if code in WARNING_CODES else "error")
    return Finding(
        code=code,
        severity=severity,
        path=path,
        message=_truncate(message),
        hint=None if hint is None else _truncate(hint),
        context=None if not context else _truncate(dict(context)),
    )


def _escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def pointer(tokens: Iterable[Any]) -> str:
    """Build an RFC 6901 pointer from path tokens. No tokens means the document (``""``)."""
    return "".join("/" + _escape(str(t)) for t in tokens)


def split_pointer(path: str) -> list[str]:
    """Split a pointer into unescaped tokens."""
    if not path:
        return []
    return [t.replace("~1", "/").replace("~0", "~") for t in path.split("/")[1:]]


def dotted(path: str) -> str:
    """Render a pointer as the dotted name the documentation uses: ``sso.roles[0]``."""
    out = ""
    for tok in split_pointer(path):
        if tok.isdigit():
            out += f"[{tok}]"
        else:
            out += ("." if out else "") + tok
    return out or "the document"


@dataclass(frozen=True)
class Result:
    """The outcome of one validation run (MC-OUT-05)."""

    manifest_schema_version: int
    environment: str
    errors: tuple[Finding, ...] = ()
    warnings: tuple[Finding, ...] = ()
    effective: dict[str, Any] | None = field(default=None, compare=False)

    @property
    def valid(self) -> bool:
        return not self.errors

    @property
    def exit_code(self) -> int:
        return exit_code(self.errors)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "result_schema_version": 1,
            "valid": self.valid,
            "manifest_schema_version": self.manifest_schema_version,
            "environment": self.environment,
            "errors": [f.to_dict() for f in self.errors],
            "warnings": [f.to_dict() for f in self.warnings],
        }
        if self.valid and self.effective is not None:
            out["effective"] = self.effective
        return out


def exit_code(errors: Iterable[Finding]) -> int:
    """Map error findings to the validator exit code (MC-OUT-06).

    2 when the validation could not run, else 1 when any error is not policy-class,
    else 3 when every error is policy-class, else 0.
    """
    errs = [f for f in errors if f.severity == "error"]
    if any(f.code in USAGE_CODES for f in errs):
        return 2
    if any(f.code not in POLICY_CODES for f in errs):
        return 1
    if errs:
        return 3
    return 0


def render_json(result: Result) -> str:
    """One JSON document, sorted keys, trailing newline, no timestamp (MC-OUT-04, MC-NFR-04)."""
    return json.dumps(result.to_dict(), sort_keys=True, indent=2, ensure_ascii=False, default=str) + "\n"


def _line(f: Finding) -> str:
    return f"{f.severity.upper()} {f.code} {f.path}: {f.message}"


def render_text(result: Result, manifest_path: str) -> tuple[str, str]:
    """Render the text mode as ``(stdout, stderr)``.

    Findings go to stderr, one line each. The last line is the summary: ``VALID:`` goes to
    stdout (as before), ``INVALID:`` to stderr, so the first word of the last line keeps its
    meaning for existing callers (MC-OUT-04, MC-OUT-09).
    """
    lines = [_line(f) for f in (*result.errors, *result.warnings)]
    if result.valid:
        summary = (
            f"VALID: {manifest_path} satisfies the Consumer_Manifest schema "
            f"({len(result.warnings)} warning(s))."
        )
        return summary + "\n", ("\n".join(lines) + "\n") if lines else ""
    summary = f"INVALID: {manifest_path}: {len(result.errors)} error(s), {len(result.warnings)} warning(s)."
    return "", "\n".join([*lines, summary]) + "\n"
