"""The thepudding Agent Skill (agent-skill AS-SK-01 to 07, A4). Offline.

The package follows the Agent Skills specification (agentskills.io); every command, flag, exit code and code it names exists in the
launcher, the validator and the schemas; its links resolve inside the skill; its generated references are current.
"""
from __future__ import annotations
import json
import re
import subprocess
import sys
from pathlib import Path
import pytest
import yaml
import consumer_apply_result as res

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills" / "thepudding"
FILES = sorted(SKILL.rglob("*.md"))
TEXT = {p: p.read_text(encoding="utf-8") for p in FILES}
VENV_PY = sys.executable


def frontmatter() -> dict:
    text = TEXT[SKILL / "SKILL.md"]
    assert text.startswith("---\n"), "SKILL.md starts with YAML frontmatter"
    return yaml.safe_load(text.split("---\n", 2)[1])


def test_the_frontmatter_follows_the_specification():  # AS-SK-01
    meta = frontmatter()
    assert set(meta) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}, "only the spec's fields"
    name = meta["name"]
    assert name == SKILL.name and 1 <= len(name) <= 64
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name), "lowercase, digits, single inner hyphens"
    assert 1 <= len(meta["description"]) <= 1024
    for word in ("deploy", "database", "secrets", "S3", "HTTPS", "Proxmox"):
        assert word in meta["description"], f"the description names when to use it: {word}"
    assert meta["license"] == "Apache-2.0" and "Apache License" in (REPO / "LICENSE.md").read_text(encoding="utf-8")[:200]
    assert 1 <= len(meta["compatibility"]) <= 500
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in meta["metadata"].items()), "metadata maps strings to strings"


def test_the_version_is_the_latest_release():  # AS-SK-01: the release merge request bumps it with the CHANGELOG
    latest = re.search(r"^## \[(\d+\.\d+\.\d+)\]", (REPO / "CHANGELOG.md").read_text(encoding="utf-8"), flags=re.M).group(1)
    assert frontmatter()["metadata"]["version"] == latest


def test_skill_md_is_short_and_says_how_to_install_it():  # AS-SK-02, AS-SK-06
    text = TEXT[SKILL / "SKILL.md"]
    assert len(text.splitlines()) < 500
    body = text.split("---\n", 2)[2]
    assert "**Install this skill**" in "\n".join(body.splitlines()[:6])
    for step in ("## 0. Find the platform", "## 1. Write the manifest", "## 2. Validate", "## 3. Plan and apply", "## 4. Read the handoff",
                 "## 5. Write the app and its Compose file", "## 6. Deploy and check"):
        assert step in body, step
    assert "PUDDING_HOME" in body and "PUDDING_CLUSTER_ENV" in body and "ask the user once" in body  # D-3


def test_every_link_resolves_inside_the_skill():  # AS-SK-04, AS-SK-05
    for path, text in TEXT.items():
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if target.startswith(("http://", "https://")):
                continue
            assert ".." not in Path(target).parts, f"{path.name}: {target} leaves the skill"
            assert (path.parent / target.split("#", 1)[0]).is_file(), f"{path.name}: {target} does not resolve"
    linked = set(re.findall(r"\]\((references/[^)#\s]+)\)", TEXT[SKILL / "SKILL.md"]))
    assert linked == {f"references/{p.name}" for p in (SKILL / "references").glob("*.md")}, "SKILL.md links every reference, one level deep"


def help_text(script: str, action: str | None = None) -> str:
    argv = [VENV_PY, str(REPO / "scripts" / "installer" / script), *([action] if action else []), "--help"]
    done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)
    assert done.returncode == 0, (argv, done.stderr[-300:])
    return done.stdout


#: Docker Compose's own flags, quoted where the skill says what deploy runs on the guest (consumer_deploy.remote_script).
COMPOSE_FLAGS = {"--build", "--remove-orphans"}


def test_every_action_and_flag_the_skill_names_exists():  # AS-SK-05
    launcher_help = help_text("consumer_apply.py", "apply")
    actions = set(re.search(r"\{(apply,[a-z,-]+)\}", launcher_help).group(1).split(","))
    flags = set(re.findall(r"--[a-z][a-z-]+", launcher_help)) | set(re.findall(r"--[a-z][a-z-]+", help_text("consumer_manifest.py")))
    flags |= set(re.findall(r"--[a-z][a-z-]+", help_text("cluster_env_wizard.py")))  # the set-up step names the wizard's flags
    import consumer_deploy as cd
    assert all(f in cd.remote_script("/s", "x", "compose.yaml") for f in COMPOSE_FLAGS)
    flags |= COMPOSE_FLAGS
    for path, text in TEXT.items():
        named = set(re.findall(r"<launcher> ([a-z][a-z-]+)", text))
        assert named <= actions, (path.name, sorted(named - actions))
        unknown = sorted(set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text)) - flags)
        assert not unknown, (path.name, unknown)


def test_every_exit_code_the_skill_names_exists():  # AS-SK-05
    for path, text in TEXT.items():
        codes = {int(c) for c in re.findall(r"\b[Ee]xit (\d+)\b", text)} | {int(c) for c in re.findall(r"^\| (\d+) \|", text, flags=re.M)}
        assert codes <= set(res.EXIT_OUTCOMES), (path.name, sorted(codes - set(res.EXIT_OUTCOMES)))


def vocabulary() -> set[str]:
    """Every key, enum value and string constant of every schema the skill relies on."""
    words: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                words.add(key)
                if key in ("enum", "const", "required") or key == "propertyNames":
                    for item in value if isinstance(value, list) else [value]:
                        if isinstance(item, str):
                            words.add(item)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
    for schema in (REPO / "scripts" / "installer").glob("*.schema.json"):
        walk(json.loads(schema.read_text(encoding="utf-8")))
    return words


#: Names in the skill that are not schema words: the result of apply's exit codes and the handoff's notes, both checked elsewhere.
NOT_SCHEMA = {"workstation_route_missing", "vlan_in_use", "ledger_rows_missing", "install_failed", "install_timeout", "host_unreachable",
              "ssh_agent_refused",
              "consume_via_rendered_secret_file", "credential_refresh_unavailable", "registration_mode", "not_verified",
              "env_file",  # a Compose key the deploy override sets
              "conflicts_with",  # a policy error's context key (consumer_policy.py)
              "jwks_uri",  # a field of the OIDC discovery document (the handoff reference)
              # the setup wizard's --json result and failure codes (proxmox_discover.py, host-prerequisites-auto-install)
              "host_prerequisites", "host_prerequisites_missing", "host_prerequisites_install_failed", "package_repository_unauthorized"}


def test_every_code_and_field_the_skill_names_exists():  # AS-SK-05: a renamed code or field fails here
    words = vocabulary() | NOT_SCHEMA
    for path, text in TEXT.items():
        named = {w for w in re.findall(r"`([a-z]+(?:_[a-z0-9]+)+)`", text)}
        dotted = {seg for d in re.findall(r"`([a-z_]+(?:\.[a-z_\[\]]+)+)`", text) for seg in re.split(r"[.\[\]]+", d)
                  if re.fullmatch(r"[a-z]+(?:_[a-z0-9]+)+", seg)}
        unknown = sorted((named | dotted) - words)
        assert not unknown, (path.name, unknown)


def test_the_not_schema_names_are_real():
    sources = "".join((REPO / "scripts" / "installer" / name).read_text(encoding="utf-8")
                      for name in ("consumer_apply.py", "consumer_install.py", "consumer_local.py", "consumer_apply_result.py",
                                   "consumer_handoff_facts.py", "consumer_handoff.py", "consumer_deploy.py", "consumer_policy.py",
                                   "proxmox_discover.py", "cluster_env_wizard.py"))
    sources += (REPO / "docs" / "CONSUMER-HANDOFF-REFERENCE.md").read_text(encoding="utf-8")
    for name in NOT_SCHEMA:
        assert name in sources, name


def test_the_generated_references_are_current():  # AS-SK-07
    done = subprocess.run([VENV_PY, str(REPO / "scripts" / "docs" / "skill_refs.py"), "--check"], capture_output=True, text=True,
                          check=False, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("name", ["manifest.md", "errors.md", "handoff.md", "boundary.md", "example-notes.md"])
def test_each_reference_says_it_is_generated(name):
    assert "Generated by `scripts/docs/skill_refs.py`" in TEXT[SKILL / "references" / name]


def test_the_skill_manifest_example_validates():
    import consumer_manifest as cm

    block = re.findall(r"```yaml\n(.*?)```", TEXT[SKILL / "SKILL.md"], flags=re.S)[0]
    result = cm.validate_text(block, platform_domain="platform.example.test")
    assert result.valid and not result.warnings, [f.to_dict() for f in result.errors]


def test_the_skill_never_tells_the_agent_to_edit_the_clone():  # AS-SK-03
    text = TEXT[SKILL / "SKILL.md"]
    assert "Never open the cluster env file" in text and "Never edit files in `$PUDDING_HOME`" in text
    assert "infra/projects/<slug>/consumer-manifest.yml" not in text, "the manifest lives in the app repository (D-1, D-2)"
