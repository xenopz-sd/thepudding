#!/usr/bin/env python3
"""Exit codes and the structured result of the consumer apply entry point (manifest-apply-entrypoint AP-EXIT, AP-RES).

Pure functions. :func:`map_exit` turns what the launcher knows (the validation exit, the lock outcome, the facts file the playbook
wrote, the playbook return code) into ONE exit code, in the order of the design (1, 2, 3, then 6, then 7, 4, 8, 5, 9, then 0).
:func:`build_result` and :func:`render_text` produce the JSON document and the text form from the same data. The result carries
codes, names, counts and paths only (AP-RES-04): messages come from templates.
"""
from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Mapping
from jsonschema import Draft202012Validator
__all__ = ["EXIT_OUTCOMES", "EXTRA_OUTCOMES", "SCHEMA_PATH", "map_exit", "build_result", "render_text", "validate_result", "error_object", "retry_command",
           "register_command"]
SCHEMA_PATH = Path(__file__).resolve().with_name("consumer-apply-result.schema.json")
#: The exit codes and their stable machine names (AP-EXIT-01).
EXIT_OUTCOMES = {
    0: "succeeded", 1: "invalid_manifest", 2: "cannot_run", 3: "policy_denied", 4: "missing_platform_service", 5: "run_failed",
    6: "lock_held", 7: "slug_not_registered", 8: "platform_service_unreachable", 9: "internal_error", 10: "registration_pending",
}
#: Outcomes that share an exit code with the one EXIT_OUTCOMES names (outcome -> exit code). ``stopped_after_install``:
#: ``apply --install-missing --stop-after <name>`` ran the installs up to <name> and skipped the apply playbook (exit 0, no handoff).
EXTRA_OUTCOMES = {"stopped_after_install": 0}
#: Exit codes after which no handoff is written or changed by this run (AP-EXIT-03).
NO_HANDOFF = frozenset({1, 2, 3, 6, 7, 10})
HINT_EXIT = {"slug_not_registered": 7, "ledger_rows_missing": 7, "missing_platform_service": 4, "platform_service_unreachable": 8,
             "workstation_dns_missing": 2}
#: ansible-playbook's exit status when a host was unreachable.
ANSIBLE_UNREACHABLE = 4
_VALIDATOR = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
PHASE_ORDER = ("preflight", "provision", "bootstrap", "handoff")


#: The launcher as a command names it inside the clone (v0.19.0). An external manifest names it by absolute path (agent-skill AS-MAN-04).
LAUNCHER = "~/venv/devinfra/bin/python scripts/installer/consumer_apply.py"


def retry_command(manifest_rel: str, cluster_env: str, launcher: str = LAUNCHER, action: str = "apply") -> str:
    """The command that repeats this run (HO-ERR-02): the launcher's own command line, paths only."""
    return f"{launcher} {action} --manifest {manifest_rel} --cluster-env {cluster_env}"


def error_object(code: str, message: str, *, retryable: bool, remedy_kind: str = "none", command: str | None = None,
                 description: str = "", context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """An error in the HO-ERR-01 shape."""
    return {"code": code, "message": message[:300], "retryable": retryable,
            "remedy": {"kind": remedy_kind, "command": command, "description": (description or message)[:300]},
            "context": dict(context or {})}


def facts_are_valid(facts: Any) -> bool:
    return (isinstance(facts, dict) and facts.get("facts_version") == 1 and isinstance(facts.get("steps"), list)
            and facts.get("stopped_at") in (*PHASE_ORDER, "none"))


def map_exit(*, validation_exit: int = 0, lock_error: str | None = None, facts: Mapping[str, Any] | None = None,
             ansible_rc: int | None = 0, interrupted: bool = False) -> int:
    """The process exit code, evaluated in the order of the design (AP-LOCK-07, AP-EXIT-01 to 04). Pure."""
    if validation_exit in (1, 2, 3):
        return validation_exit
    if lock_error is not None:
        return 6
    valid = facts_are_valid(facts)
    if interrupted:  # AP-EXIT-04: 5 when the playbook had passed preflight, else 9
        return 5 if valid and facts["stopped_at"] != "preflight" else 9
    if ansible_rc is None:
        return 9
    if valid and facts["outcome_hint"] in HINT_EXIT and ansible_rc != 0:
        return HINT_EXIT[facts["outcome_hint"]]
    if ansible_rc == ANSIBLE_UNREACHABLE:
        # A lost host skips the play's rescue, so there may be no facts: the run did not finish and a retry is the remedy
        # (live E2E run 3). Not 8: that is the preflight finding, before anything changed.
        return 5
    if ansible_rc != 0:
        return 5 if valid else 9
    return 0 if valid else 9


def build_result(*, slug: str | None, environment: str | None, exit_code: int, validation: Mapping[str, Any] | None,
                 facts: Mapping[str, Any] | None, handoff_path: str | None, handoff_written: bool,
                 handoff_result: Mapping[str, Any] | None, errors: list[dict[str, Any]], closure: Mapping[str, Any] | None = None,
                 action: str = "apply", registration: Mapping[str, Any] | None = None,
                 registration_mode: str | None = None, installs: list[dict[str, Any]] | None = None,
                 workstation_steps: list[dict[str, Any]] | None = None,
                 adoption: Mapping[str, Any] | None = None, workstation: Mapping[str, Any] | None = None,
                 outcome: str | None = None, stopped_after: str | None = None) -> dict[str, Any]:
    """The JSON result (AP-RES-02). ``result`` is the handoff's run summary verbatim, only when this run wrote the file.

    ``mutated`` is true when the playbook recorded a change (exit 0, 5, 9), and also, whatever the exit code, when the launcher ran an
    install (succeeded or not: a failed install can have created guests) or wrote a local registration before the run stopped."""
    local_change = (bool(installs) or bool(registration and registration.get("paths"))
                    or bool(adoption and adoption.get("adopted")))  # an adopted service got its completion marker
    mutated = (bool(facts and facts.get("mutated")) and exit_code in (0, 5, 9)) or local_change
    out = {
        "result_schema_version": 1,
        "action": action,
        "slug": slug,
        "environment": environment,
        "exit_code": exit_code,
        # An extra outcome only with its own exit code; otherwise the exit code's outcome.
        "outcome": outcome if outcome is not None and EXTRA_OUTCOMES.get(outcome) == exit_code else EXIT_OUTCOMES[exit_code],
        "mutated": mutated,
        "validation": None if validation is None else {"valid": bool(validation.get("valid")), "errors": list(validation.get("errors") or []),
                                                        "warnings": list(validation.get("warnings") or [])},
        "closure": closure,
        "result": dict(handoff_result) if (handoff_written and handoff_result is not None) else None,
        "handoff": {"path": handoff_path, "written": bool(handoff_written)},
        "errors": errors,
        "registration": dict(registration) if registration is not None else None,
        "registration_mode": registration_mode,
        "installs": list(installs) if installs is not None else None,
    }
    if workstation_steps:  # a step the workstation still needs (sudo, once), as in the installer's log
        out["workstation_steps"] = list(workstation_steps)
    if workstation:  # what this run did on the workstation: the route's path, the SSH pin (workstation-networking R18)
        out["workstation"] = dict(workstation)
    if adoption:  # services of an earlier release: adopted after their health checks, or not (never reinstalled)
        out["adoption"] = dict(adoption)
    if stopped_after is not None:  # --stop-after: the stop point the installs ran up to
        out["stopped_after"] = stopped_after
    return out


def register_command(manifest_rel: str, cluster_env: str, launcher: str = LAUNCHER) -> str:
    """The command that registers the slug of a manifest (AP-REG-10)."""
    return f"{launcher} register --manifest {manifest_rel} --cluster-env {cluster_env} --wait 1800"


def validate_result(result: Mapping[str, Any]) -> list[str]:
    """Violations of the result schema, as ``<pointer>: <message>`` lines. A violation is exit 9 (AP-RES-03)."""
    found = sorted(_VALIDATOR.iter_errors(result), key=lambda e: [str(p) for p in e.absolute_path])
    return ["/" + "/".join(str(p) for p in e.absolute_path) + f": {e.message[:160]}" for e in found]


def render_text(result: Mapping[str, Any]) -> str:
    """One summary line per finding and error, then ``OUTCOME: <outcome> (exit <n>)`` (AP-RES-01)."""
    lines: list[str] = []
    validation = result.get("validation") or {}
    for item in validation.get("errors", []):
        lines.append(f"ERROR {item['code']} {item.get('path', '')}: {item['message']}")
    for item in validation.get("warnings", []):
        lines.append(f"WARNING {item['code']} {item.get('path', '')}: {item['message']}")
    closure = result.get("closure") or {}
    for kind in ("missing", "unreachable"):
        for entry in closure.get(kind, []):
            command = entry["remedy"].get("command")
            lines.append(f"{kind.upper()} {entry['service']} (needed by {', '.join(entry['required_by'])})" + (f": {command}" if command else ""))
    for err in result.get("errors", []):
        lines.append(f"ERROR {err['code']}: {err['message']}" + (f" Run: {err['remedy']['command']}" if err["remedy"].get("command") else ""))
    summary = result.get("result")
    if summary:
        counts = summary["counts"]
        lines.append("SECTIONS " + ", ".join(f"{k} {counts[k]}" for k in ("created", "reused", "pending", "failed")))
    reg = result.get("registration")
    if reg and reg.get("message"):  # register in local mode: nothing to register here (apply does it)
        lines.append(f"REGISTRATION {reg['slug']}: {reg['message']}")
    elif reg:
        lines.append(f"REGISTRATION {reg['slug']} VLAN {reg['vlan_id']}: " + ("merged" if reg.get("merged") else "merge request open")
                     + (f" {reg['merge_request']}" if reg.get("merge_request") else ""))
    if result["handoff"]["written"]:
        lines.append(f"HANDOFF {result['handoff']['path']}")
    if result.get("stopped_after"):
        for item in result.get("installs") or []:
            lines.append(f"INSTALL {item['service']}: {item['outcome']}" + (f" (re-run after {item['rerun_after']})" if item.get("rerun_after") else ""))
        lines.append(f"STOPPED after {result['stopped_after']}: the apply playbook did not run. Check the platform, then run apply "
                     "--install-missing again (with a later --stop-after, or without it) to continue.")
    lines.append(f"OUTCOME: {result['outcome']} (exit {result['exit_code']})")
    return "\n".join(lines)
