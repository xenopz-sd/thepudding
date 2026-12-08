"""The AI authoring guide has what the end-to-end scenario gives the agent (manifest-apply-entrypoint S17, e2e "Inputs"). Offline."""
from __future__ import annotations
import json
import re
from pathlib import Path
import yaml
import consumer_apply_result as res
import consumer_manifest as cm
REPO = Path(__file__).resolve().parents[2]
GUIDE = REPO / "docs" / "AI-MANIFEST-AUTHORING.md"
TEXT = GUIDE.read_text(encoding="utf-8")


def test_guide_has_the_sections_the_scenario_needs():
    for heading in ("## Step 1 — Write the minimal manifest", "## Step 2 — Validate", "### Error codes and how to fix each",
                    "## Step 3 — Register the slug, plan, apply", "### Exit codes of `register`, `plan` and `apply`",
                    "### When the credential expires", "## Read the handoff", "## After deploying: status and refresh"):
        assert heading in TEXT, heading
    assert "scripts/installer/consumer_apply.py" in TEXT and "<launcher> apply --manifest" in TEXT
    for command in ("<launcher> status", "<launcher> refresh-credential", "<launcher> plan", "<launcher> register"):
        assert command in TEXT, command
    assert "A reader that follows these rules" in TEXT


def test_every_embedded_manifest_example_validates():
    blocks = re.findall(r"```yaml\n(.*?)```", TEXT, flags=re.S)
    manifests = [b for b in blocks if re.search(r"^slug:", b, flags=re.M) and "schema_version" in b]
    assert manifests, "the guide embeds at least one manifest"
    for block in manifests:
        if "INVALID" in block or "# invalid" in block.lower():
            continue
        result = cm.validate_text(block, platform_domain="platform.example.test")
        assert result.valid, (block[:80], [f.to_dict() for f in result.errors])


def test_the_exit_code_table_equals_the_launcher():
    section = TEXT.split("### Exit codes of `register`, `plan` and `apply`", 1)[1].split("\n### ", 1)[0]
    rows = {int(m.group(1)): m.group(2) for m in re.finditer(r"^\| (\d+) \| `([a-z_]+)` \|", section, flags=re.M)}
    assert rows and all(res.EXIT_OUTCOMES[k] == v for k, v in rows.items())


def test_the_error_codes_the_guide_names_exist():
    section = TEXT.split("### Error codes and how to fix each", 1)[1].split("\n## ", 1)[0]
    named = set(re.findall(r"^\| `([a-z_]+)` \|", section, flags=re.M))
    schema = json.loads((REPO / "scripts" / "installer" / "consumer-validation-result.schema.json").read_text(encoding="utf-8"))
    text = json.dumps(schema)
    assert named and all(code in text for code in named), sorted(c for c in named if c not in text)
