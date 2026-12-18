"""A healthy ZITADEL behind a missing workstation DNS step is ``workstation_dns_missing``, not ``platform_service_unreachable``
(AC-11 of platform-address-plan: the workstation did not resolve ``auth.<domain>``, and apply blamed ZITADEL with ``errors: []``).

The preflight resolves the name first, then checks the health; when either fails it checks once more straight through this
platform's ingress (``curl --resolve``). The real tasks of ``consumer_preflight`` run with fake ``getent`` and ``curl`` on PATH. The
launcher maps the hint to exit 2 with this platform's DNS step as the remedy, and every non-zero exit carries an error. Offline.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from test_consumer_apply_launcher import FakeRunner, closure_error, facts_doc, put_manifest, result_of, run
from test_consumer_apply_launcher import repo  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
TASKS = REPO / "ansible/roles/consumer_preflight/tasks/main.yml"
FIRST, LAST = "Preflight | Resolve the issuer name", "Preflight | Halt when the workstation does not resolve the platform domain"


def _dns_tasks() -> list[dict]:
    tasks = yaml.safe_load(TASKS.read_text(encoding="utf-8"))
    start = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith(FIRST))
    end = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith(LAST))
    return tasks[start:end + 1]


def _run(tmp_path: Path, *, resolves: bool, direct_code: str) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "getent").write_text("#!/bin/sh\n" + ('echo "10.0.20.12 STREAM $3"\n' if resolves else "exit 2\n"), encoding="utf-8")
    (bin_dir / "curl").write_text(f"#!/bin/sh\nprintf '%s' '{direct_code}'\n", encoding="utf-8")
    for name in ("getent", "curl"):
        (bin_dir / name).chmod(0o755)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "vars": {
        "consumer_manifest": {"sso": {}}, "consumer_platform_domain": "throwaway.example.test",
        "consumer_zitadel_health_url": "http://127.0.0.1:1/debug/healthz", "consumer_validate_certs": False,
        "dependency_probe_timeout": 1, "consumer_probe_retries": 1, "consumer_probe_retry_delay": 0,
        "consumer_preflight_ingress_host": "10.1.20.12"},
        "tasks": [*_dns_tasks(), {"ansible.builtin.debug": {"msg": "HINT={{ consumer_preflight_outcome_hint | default('none') }}"}}]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False"}
    return subprocess.run([str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(tmp_path / "play.yml")],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def test_an_unresolved_name_with_a_healthy_ingress_is_workstation_dns_missing(tmp_path):
    proc = _run(tmp_path, resolves=False, direct_code="200")
    assert proc.returncode != 0 and "workstation_dns_missing: auth.throwaway.example.test does not resolve" in proc.stdout, proc.stdout[-2000:]


def test_a_name_that_resolves_elsewhere_with_a_healthy_ingress_is_workstation_dns_missing(tmp_path):
    proc = _run(tmp_path, resolves=True, direct_code="200")  # resolves to the other platform's 10.0.20.12; the GET fails
    assert proc.returncode != 0 and "resolves to 10.0.20.12" in proc.stdout and "workstation_dns_missing" in proc.stdout


def test_an_ingress_that_does_not_answer_is_left_to_the_unreachable_check(tmp_path):
    proc = _run(tmp_path, resolves=False, direct_code="000")
    assert proc.returncode == 0, proc.stdout[-2000:]
    assert "HINT=none" in proc.stdout, "ZITADEL itself does not answer: the closure reports platform_service_unreachable"


class _N1Cluster:
    """The cluster of an installed N = 1 platform: p20 is 10.1.20.0/24 (the launcher's index check reads it)."""
    def __init__(self, _env):
        pass
    def vnets(self):
        return ["p20"]
    def vnet_subnets(self, _vnet):
        return ["10.1.20.0/24"]
    def guests(self):
        return []


def test_the_launcher_gives_this_platform_s_dns_step(repo):  # noqa: F811
    (repo / "cluster.dev.env").write_text((repo / "cluster.dev.env").read_text(encoding="utf-8") + "PLATFORM_INDEX=1\n", encoding="utf-8")
    code, text = run(repo, put_manifest(repo), FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="workstation_dns_missing")),
                     proxmox=_N1Cluster)
    doc = result_of(text)
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "workstation_dns_missing" and err["retryable"] is False
    assert err["context"]["workstation_steps"] == "dns" and err["context"]["path"] == "/etc/systemd/resolved.conf.d/thepudding-1.conf"
    # The offline workstation has neither the helper nor the forwarder: the remedy is the one-time setup (workstation-networking).
    assert err["remedy"]["command"].endswith("workstation_setup.py install") and "platform-dns" not in err["remedy"]["command"]


@pytest.mark.parametrize("preflight_errors", [None, "with"])
def test_an_unreachable_service_is_never_an_empty_error_list(repo, preflight_errors):  # noqa: F811
    errors = None
    if preflight_errors:
        errors = {"sso": [{**closure_error("SVC-06", "sso"), "code": "platform_service_unreachable", "retryable": True,
                           "remedy": {"kind": "retry", "command": None, "description": "Check that SVC-06 is running, then run apply again."}}]}
    code, text = run(repo, put_manifest(repo), FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="platform_service_unreachable",
                                                                                 preflight_errors=errors)))
    doc = result_of(text)
    assert code == 8 and doc["errors"] and doc["errors"][0]["code"] == "platform_service_unreachable"
