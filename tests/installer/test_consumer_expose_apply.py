"""Expose at apply (manifest-apply-entrypoint S11): AT-P01, AT-P02, AT-P03, AT-P04, AT-P06 (apply part).

The real `consumer_expose` and `traefik_route` tasks run with `ansible-playbook`: the Traefik guest is `localhost`, the fragment
directory is a temporary one, and the probe goes to a local HTTP server that answers with the status the test chooses. Offline.
"""
from __future__ import annotations
import http.server
import json
import os
import subprocess
import threading
from pathlib import Path
import pytest
import yaml
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)
REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
EXPOSE = ROLES / "consumer_expose" / "tasks" / "main.yml"
EXPOSE_DEFAULTS = ROLES / "consumer_expose" / "defaults" / "main.yml"
BOOTSTRAP = ROLES / "consumer_bootstrap" / "tasks" / "main.yml"
AGENT = ROLES / "openbao-agent" / "tasks" / "main.yml"
ANSIBLE = ansible_bin.path()
needs_ansible = ansible_bin.needs_ansible


def load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def flat(tasks):
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from flat(task.get(key))


class Server:
    """A local HTTP server that answers every GET with `status` and records the Host header and path."""

    def __init__(self, status: int):
        outer = self
        self.seen: list[tuple[str, str]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.seen.append((self.headers.get("Host", ""), self.path))
                self.send_response(status)
                self.end_headers()

            def log_message(self, *_a):
                pass

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


def run_expose(tmp_path: Path, manifest: dict, status: int | None = 200, pre_fragment: bool = False):
    tmp_path.mkdir(parents=True, exist_ok=True)
    traefik_dir = tmp_path / "dynamic"
    traefik_dir.mkdir(exist_ok=True)
    if pre_fragment:
        (traefik_dir / "x-workload-route.yml").write_text("http: {}\n", encoding="utf-8")
    server = Server(status) if status is not None else None
    extra = {
        "project_slug": "x", "consumer_manifest": manifest, "consumer_platform_domain": "platform.example.test",
        "consumer_workload_guest_ip": "10.0.108.11", "consumer_expose_traefik_guest_host": "localhost",
        "consumer_expose_traefik_dir": str(traefik_dir), "traefik_dynamic_config_dir": str(traefik_dir),
        "consumer_expose_probe_scheme": "http", "traefik_route_owner": os.environ.get("USER", "root"),
        "consumer_expose_traefik_connection": "local",
        "consumer_expose_ingress_host": f"127.0.0.1:{server.port}" if server else "127.0.0.1:1",
    }
    tasks = [{"ansible.builtin.import_role": {"name": "platform_address"}},  # as every real play: the platform index first (the roles have no fallback)
             {"ansible.builtin.include_role": {"name": "consumer_expose"}},
             {"ansible.builtin.debug": {"msg": "RESULT={{ consumer_expose_result | to_json }}"}}]
    (tmp_path / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    env = {**os.environ, "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_ROLES_PATH": str(ROLES)}
    try:
        proc = subprocess.run([str(ANSIBLE), "-i", "localhost,", str(tmp_path / "play.yml"), "-e", json.dumps(extra)],
                              capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    finally:
        if server:
            server.close()
    result = None
    for line in proc.stdout.splitlines():
        if "RESULT=" in line:
            result = json.loads(line.split("RESULT=", 1)[1].rstrip('" ').replace('\\"', '"'))
    return proc, result, traefik_dir, server


EXPOSED = {"expose": {"enabled": True, "host": "example-shop", "port": 8080, "health_path": "/healthz"}}


def test_route_inputs_equal_the_old_derivation():  # AT-P01
    """The inputs of the apply-side route equal the ones the deploy step handed to openbao-agent's route task."""
    agent_task = next(t for t in flat(load(AGENT)) if "Render + delegate the workload cross-guest Route_Fragment" in str(t.get("name", "")))
    old = agent_task["vars"]
    new = next(t for t in flat(load(EXPOSE)) if (t.get("ansible.builtin.include_role") or {}).get("name") == "traefik_route"
               and t["vars"]["traefik_route_state"] == "present")["vars"]
    defaults = load(EXPOSE_DEFAULTS)
    assert old["route_name"] == "{{ project_slug }}-workload" == defaults["consumer_expose_route_name"]
    assert old["route_entrypoint"] == "websecure" == defaults["consumer_expose_entrypoint"]
    assert old["route_tls"] is True and new["route_tls"] is True
    assert old["route_backend_url"] == "http://{{ openbao_agent_workload_bind_ip }}:{{ openbao_agent_workload_http_port }}"
    assert new["route_backend_url"] == "http://{{ consumer_workload_guest_ip }}:{{ consumer_manifest.expose.port }}"
    assert new["route_host_rule"] == "{{ consumer_manifest.expose.host }}.{{ consumer_platform_domain }}"


@needs_ansible
def test_the_fragment_is_rendered_from_the_same_template_with_the_expected_content(tmp_path):  # AT-P01
    proc, result, directory, _ = run_expose(tmp_path, EXPOSED, status=200)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = (directory / "x-workload-route.yml").read_text(encoding="utf-8")
    assert "Host(`example-shop.platform.example.test`)" in text
    assert "http://10.0.108.11:8080" in text and "websecure" in text
    assert oct((directory / "x-workload-route.yml").stat().st_mode & 0o777) == "0o640"
    for forbidden in ("secret", "token", "password"):
        assert forbidden not in text.lower().replace("serverstransport", "")


@needs_ansible
def test_registering_twice_changes_nothing(tmp_path):  # MC-LIFE-06
    run_expose(tmp_path / "a", EXPOSED, status=200)
    proc, _, directory, _ = run_expose(tmp_path / "b", EXPOSED, status=200)
    assert proc.returncode == 0
    first = tmp_path / "a" / "dynamic" / "x-workload-route.yml"
    assert first.read_text(encoding="utf-8") == (directory / "x-workload-route.yml").read_text(encoding="utf-8")


@needs_ansible
def test_the_result_says_whether_the_fragment_changed(tmp_path):  # live E2E L1 finding (P10)
    """A converged re-apply reported `expose: created` every time: the step counted `registered`, not a changed fragment."""
    proc, first, _, _ = run_expose(tmp_path, EXPOSED, status=200)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert first["fragment_changed"] is True
    proc, second, _, _ = run_expose(tmp_path, EXPOSED, status=200)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert second["fragment_changed"] is False and second["registered"] is True


@needs_ansible
@pytest.mark.parametrize("status, pending", [(404, True), (502, True), (503, True), (504, True), (200, False), (204, False),
                                              (301, False), (401, False), (403, False), (500, False)])
def test_single_probe_and_pending_rule(tmp_path, status, pending):  # AT-P04
    proc, result, _, server = run_expose(tmp_path, EXPOSED, status=status)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert result["probe_status"] == status and result["pending"] is pending and result["registered"] is True
    assert result["route_present"] is True
    assert server.seen == [("example-shop.platform.example.test", "/healthz")], "one GET, Host = the published name, at health_path"


@needs_ansible
def test_no_answer_at_all_is_pending_and_never_fails_the_run(tmp_path):  # AT-P04
    proc, result, _, _ = run_expose(tmp_path, EXPOSED, status=None)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert result["probe_status"] == -1 and result["pending"] is True


@needs_ansible
def test_disable_removes_the_fragment_and_a_missing_one_is_a_no_op(tmp_path):  # AT-P06
    off = {"expose": {"enabled": False, "host": "example-shop", "port": 8080}}
    proc, result, directory, _ = run_expose(tmp_path / "a", off, status=None, pre_fragment=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (directory / "x-workload-route.yml").exists()
    assert result["action"] == "remove" and result["registered"] is False and result["probe_status"] is None
    proc, _, _, _ = run_expose(tmp_path / "b", off, status=None)
    assert proc.returncode == 0, "removing a fragment that is not there changes nothing"


@needs_ansible
def test_no_expose_block_leaves_an_existing_fragment(tmp_path):  # AT-P06
    proc, result, directory, _ = run_expose(tmp_path, {"database": {}}, status=None, pre_fragment=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (directory / "x-workload-route.yml").exists()
    assert result["action"] == "none" and result["registered"] is False


@needs_ansible
def test_removal_only_touches_this_projects_fragment(tmp_path):  # AT-P06
    (tmp_path / "dynamic").mkdir(parents=True)
    other = tmp_path / "dynamic" / "y-workload-route.yml"
    other.write_text("http: {}\n", encoding="utf-8")
    run_expose(tmp_path, {"expose": {"enabled": False, "host": "h", "port": 80}}, status=None, pre_fragment=True)
    assert other.exists()


def test_route_comes_after_staging_and_bridges():  # AT-P03
    steps = [t["vars"]["consumer_step_id"] for t in flat(load(BOOTSTRAP))
             if (t.get("ansible.builtin.include_role") or {}).get("tasks_from") == "step"]
    for earlier in ("s3_bridge", "oidc_bridge", "credential_staging", "agent_sidecar"):
        assert steps.index(earlier) < steps.index("route_registration") < steps.index("app_probe") < steps.index("ready_checks"), earlier
    provision = load(ROLES / "consumer_provision" / "tasks" / "main.yml")
    reach = next(t for t in flat(provision) if "fail closed if Traefik cannot reach the backend" in str(t.get("name", "")))
    assert "failed_when" not in reach and "ignore_errors" not in reach, "the L3 check stays fail-closed"
    traefik_only = next(t for t in flat(load(EXPOSE)) if (t.get("ansible.builtin.include_role") or {}).get("name") == "traefik_route")
    assert "consumer_workload_guest_ip" in json.dumps(traefik_only["vars"]), "the route needs the backend address only"


def test_route_has_one_writer():  # AT-P02
    deploy = load(ROLES / "hello_workload_deploy" / "tasks" / "main.yml")
    include = next(t for t in flat(deploy) if (t.get("ansible.builtin.include_role") or {}).get("name") == "openbao-agent")
    assert include["vars"]["openbao_agent_traefik_route_enabled"] is False
    writers = set()
    for path in sorted(ROLES.glob("*/tasks/*.yml")):
        for task in flat(load(path)):
            if (task.get("ansible.builtin.include_role") or {}).get("name") == "traefik_route":
                vars_ = task.get("vars") or {}
                # Platform services write their own fragments (other names); only the project workload route is in scope.
                if str(vars_.get("traefik_route_state", "present")) == "present" and ("-workload" in str(vars_.get("route_name", "")) or "consumer_expose_route_name" in str(vars_.get("route_name", ""))):
                    writers.add(path.parent.parent.name)
    assert writers == {"consumer_expose", "openbao-agent"}, writers
    for path in sorted((REPO / "ansible").rglob("*.yml")):
        if "defaults" in path.parts:
            continue
        assert "openbao_agent_traefik_route_enabled: true" not in path.read_text(encoding="utf-8"), f"{path} turns the openbao-agent route on"


def test_the_manifest_reading_and_probe_are_gone_from_the_deployer():  # AT-P01
    text = (ROLES / "hello_workload_deploy" / "tasks" / "main.yml").read_text(encoding="utf-8")
    assert "ansible.builtin.uri" not in text and "cluster_env.py" not in text and "hello_workload_route_probe" not in text
