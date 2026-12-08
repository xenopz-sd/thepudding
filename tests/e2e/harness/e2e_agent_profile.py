#!/usr/bin/env python3
"""The agent under test for the end-to-end AI scenario (e2e-ai-scenario.md E2E-1, TM-15): a kiro-cli (2.x) custom agent profile.

Writes ``<workspace>/.kiro/agents/<name>.json``. The workspace is OUTSIDE the repository, so no steering, spec or ADR is loaded into
the agent's context. The profile:

* fixes the model (the scenario records it; ``auto`` is not allowed);
* gives the tools ``fs_read``, ``fs_write`` and ``execute_bash`` only: no web, no sub-agent, no MCP server;
* loads exactly the two inputs of TM-15 as resources: the AI authoring guide and the manifest JSON Schema;
* denies reading or writing the credential paths in the tool settings, and runs ``e2e_agent_guard.py`` as the ``preToolUse`` and
  ``postToolUse`` hook: it records every call in the transcript and refuses a call that breaks S1, S3 or S5.
"""
from __future__ import annotations
import json
import shlex
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
GUIDE = REPO / "docs" / "AI-MANIFEST-AUTHORING.md"
SCHEMA = REPO / "scripts" / "installer" / "consumer-manifest.schema.json"
GUARD = Path(__file__).resolve().with_name("e2e_agent_guard.py")
DENIED_PATHS = ["**/.env.throwaway", "**/cluster.env", "**/cluster.*.env", "**/.env", "**/.openbao-workload/**", "**/.pki/scratch/**"]


def profile(name: str, model: str, transcript: Path, slug: str, workload: str, resources: list[Path] | None = None) -> dict[str, Any]:
    python = str(Path.home() / "venv" / "devinfra" / "bin" / "python")

    def hook(phase: str) -> str:
        return " ".join(shlex.quote(a) for a in (python, str(GUARD), "--phase", phase, "--transcript", str(transcript),
                                                  "--slug", slug, "--workload-address", workload))

    return {
        "name": name,
        "description": "Agent under test of the manifest-apply end-to-end AI scenario (AT-LV-15).",
        "model": model,
        "tools": ["fs_read", "fs_write", "execute_bash"],
        "allowedTools": ["fs_read", "fs_write", "execute_bash"],
        "toolsSettings": {
            "fs_read": {"deniedPaths": DENIED_PATHS},
            "fs_write": {"deniedPaths": DENIED_PATHS + ["**/consumer-handoff.yml", "**/consumer-policy.yaml"]},
        },
        "includeMcpJson": False,
        "mcpServers": {},
        "resources": [f"file://{p}" for p in (resources if resources is not None else [GUIDE, SCHEMA])],
        "hooks": {
            "preToolUse": [{"matcher": "*", "command": hook("pre")}],
            "postToolUse": [{"matcher": "*", "command": hook("post")}],
        },
    }


def write(workspace: Path, name: str, model: str, transcript: Path, slug: str, workload: str, resources: list[Path] | None = None) -> Path:
    target = workspace / ".kiro" / "agents" / f"{name}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(profile(name, model, transcript, slug, workload, resources), indent=2) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    ws, nm, md, tr, sl, wl = sys.argv[1:7]
    print(write(Path(ws), nm, md, Path(tr), sl, wl))
