"""openbao-agent sidecar-only mode (manifest-apply-entrypoint S10): AT-R06, AP-RDY-01, AP-CRED-01.

With `openbao_agent_workload_enabled: false` the stack is the sidecar only. With the default (`true`) the rendered
Compose inputs are IDENTICAL to what the role rendered before the switch existed: a committed baseline
(`tests/fixtures/openbao-agent-default-compose.baseline.json`, captured from the unchanged role) is compared with a
fresh render of the real tasks. Offline: the real tasks run with `ansible-playbook`; no Docker, no OpenBao.
"""
from __future__ import annotations
import json
import os
import subprocess
from pathlib import Path
import pytest
import yaml
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)
REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "ansible" / "roles" / "openbao-agent"
BASELINE = REPO / "tests" / "fixtures" / "openbao-agent-default-compose.baseline.json"
ANSIBLE = ansible_bin.path()
needs_ansible = ansible_bin.needs_ansible
MAPPINGS = [{"kv_subpath": "db", "kv_field": "database_url", "env_key": "DATABASE_URL"}]
BASE_VARS = {"project_slug": "example-web", "ansible_host": "10.0.108.11", "openbao_agent_secret_mappings": MAPPINGS,
             "openbao_primary_addr": "https://10.0.20.10:8200"}


def render(extra: dict, workdir: Path) -> dict:
    """Run the role's compose-assembling tasks and dump the inputs it hands to docker-compose-app."""
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text(encoding="utf-8"))
    start = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith("4 — Cross-guest ingress swap-gate decision"))
    end = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith("4 — Deploy the Agent sidecar"))
    selected = [t for t in tasks[start : end + 1] if (t.get("ansible.builtin.include_role") or {}).get("name") != "traefik_route"]
    deploy = selected[-1]["vars"]
    selected[-1] = {
        "name": "dump",
        "ansible.builtin.debug": {"msg": "DUMP={{ {'dca_app_name': a, 'dca_services': b, 'dca_networks': c, 'dca_env': d} | to_json }}"},
        "vars": {"a": deploy["dca_app_name"], "b": deploy["dca_services"], "c": deploy["dca_networks"], "d": deploy["dca_env"]},
    }
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars_files": [str(ROLE / "defaults" / "main.yml")],
             "tasks": [{"ansible.builtin.import_role": {"name": "platform_address"}}, *selected]}]  # the platform index first, as every real play
    (workdir / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    env = {**os.environ, "ANSIBLE_CONFIG": str(workdir / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_ROLES_PATH": str(REPO / "ansible" / "roles")}
    proc = subprocess.run([str(ANSIBLE), "-i", "localhost,", str(workdir / "play.yml"), "-e", json.dumps(extra)],
                          capture_output=True, text=True, env=env, cwd=workdir, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    line = next(l for l in proc.stdout.splitlines() if "DUMP=" in l)
    return json.loads(line.split("DUMP=", 1)[1].rstrip('" ').replace('\\"', '"'))


@needs_ansible
def test_the_default_render_is_identical_to_the_baseline(tmp_path):  # AT-R06 regression
    got = render({**BASE_VARS, "workload_image": "busybox:1.36"}, tmp_path)
    assert got == json.loads(BASELINE.read_text(encoding="utf-8"))


@needs_ansible
def test_the_default_still_has_the_workload_and_the_workload_project(tmp_path):
    got = render({**BASE_VARS, "workload_image": "busybox:1.36"}, tmp_path)
    assert got["dca_app_name"] == "example-web-workload"
    assert [s["name"] for s in got["dca_services"]] == ["openbao-agent", "workload"]


@needs_ansible
def test_sidecar_only_mode_has_no_workload_service_and_its_own_project(tmp_path):  # AT-R06
    got = render({**BASE_VARS, "openbao_agent_workload_enabled": False}, tmp_path)
    assert got["dca_app_name"] == "example-web-openbao-agent"
    assert [s["name"] for s in got["dca_services"]] == ["openbao-agent"]
    sidecar = got["dca_services"][0]
    assert "ports" not in sidecar
    assert sidecar["healthcheck"]["test"][-1].endswith("secrets.env")
    assert sidecar["healthcheck"]["test"][:2] == ["CMD", "test"] and "-s" in sidecar["healthcheck"]["test"]


@needs_ansible
def test_sidecar_only_needs_no_workload_image(tmp_path):
    got = render({**BASE_VARS, "openbao_agent_workload_enabled": False}, tmp_path)
    assert "workload_image" not in json.dumps(got)


def test_sidecar_only_stack_dir_and_rendered_file_follow_the_project_name():  # AT-R06
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))
    assert defaults["openbao_agent_workload_enabled"] is True
    assert "-openbao-agent" in defaults["dca_app_name"] and "-workload" in defaults["dca_app_name"]
    ready = yaml.safe_load((REPO / "ansible" / "roles" / "consumer_ready_guest" / "defaults" / "main.yml").read_text(encoding="utf-8"))
    assert ready["consumer_ready_stack_dir"] == "/opt/compose/{{ project_slug }}-openbao-agent"
    assert ready["consumer_ready_rendered_file"] == "{{ consumer_ready_stack_dir }}/rendered/secrets.env"


def test_the_workload_only_tasks_are_all_gated_on_the_switch():  # AT-R06
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text(encoding="utf-8"))
    workload_tasks = ("Assert the workload image", "Cross-guest ingress swap-gate", "Compose the workload Traefik labels",
                      "Assemble the FIXED workload wiring", "Assemble the OPTIONAL", "Compose the final workload service dict",
                      "Render + delegate the workload cross-guest Route_Fragment")
    for needle in workload_tasks:
        task = next(t for t in tasks if needle in str(t.get("name", "")))
        assert "openbao_agent_workload_enabled" in json.dumps(task.get("when")), needle
    deploy = next(t for t in tasks if "Deploy the Agent sidecar" in str(t.get("name", "")))
    assert "openbao_agent_workload_enabled" in deploy["vars"]["dca_services"]


def test_the_ingress_decision_is_not_the_only_thing_skipped():
    """The sidecar-only mode still renders agent.hcl and waits for secrets.env (the healthcheck is the swap-gate)."""
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text(encoding="utf-8"))
    for needle in ("Render agent.hcl onto the workload host", "Assert at least one secret mapping"):
        task = next(t for t in tasks if needle in str(t.get("name", "")))
        assert "openbao_agent_workload_enabled" not in json.dumps(task.get("when"))
