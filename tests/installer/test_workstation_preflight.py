"""The workstation preflight: apply --install-missing stops before any install when the workstation cannot take its steps.

Without the one-time workstation setup, the first apply used to stop with `workstation_route_missing` only after the platform
prerequisites were installed, or with `workstation_dns_missing` after SVC-10 (about 10 minutes in). Now a read-only check comes
first: a route that neither NetworkManager nor the helper can add, and, when the run takes the DNS step (an `expose` or `sso`
block), DNS this workstation cannot set up (systemd-resolved, the helper, the forwarder installed and running). Apply then stops
with the same codes, exit 2, `context.step: preflight`, the one-time setup as the command and nothing installed or written; `plan`
in local mode reports the same as warnings.
"""
from __future__ import annotations
import io
import json
import shutil
import consumer_apply as ca
import consumer_plan as cp
from test_consumer_plan_contract import Readers
from test_local_mode_install import EXPOSE, FIRST_RUN_ENV, TODAY, FakeInstaller, apply, manifest_with, workstation_for
from test_local_mode_registration import FakeCluster, repo  # noqa: F401
from test_workstation_network import Desk

NO_ROUTE = staticmethod(lambda _e, v: (False, f"no route to 10.0.{v}.1 (VLAN {v})"))


class ForwarderDown(Desk):
    """The setup was run, but the forwarder unit is not running."""
    def __call__(self, argv):
        if list(argv)[:3] == ["systemctl", "is-active", "--quiet"]:
            self.calls.append(list(argv))
            return 3, ""
        return super().__call__(argv)


def test_without_the_setup_a_bare_host_stops_before_the_prerequisites(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo), cluster, installer, sudo=False, route=NO_ROUTE.__func__)
    (err,) = doc["errors"]
    assert code == 2 and err["code"] == "workstation_route_missing" and err["context"]["step"] == "preflight"
    assert err["remedy"]["command"].endswith("workstation_setup.py install") and "Nothing was installed" in err["remedy"]["description"]
    assert installer.calls == [] and doc["installs"] == [] and doc["mutated"] is False
    assert doc["workstation"]["route"]["path"] == "announced" and doc["workstation"]["route"]["manual"].startswith("sudo ip route add ")
    assert not (repo / ".ssh" / "config").exists(), "the preflight writes nothing, not even the SSH pin"


def test_with_networkmanager_the_route_needs_no_setup_and_the_preflight_passes(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    ws = workstation_for(repo, sudo=False, desk=Desk(nm="managed", helper="missing"))
    code, doc, _ = apply(repo, manifest_with(repo), cluster, installer, workstation=ws)
    assert code == 0 and installer.calls, doc.get("errors")


def test_a_route_that_is_there_needs_no_setup(repo):
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), sudo=False)
    assert code == 0, doc.get("errors")


def test_a_forwarder_that_does_not_run_stops_before_svc10_is_installed(repo):
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    ws = workstation_for(repo, sudo=True, desk=ForwarderDown(nm="denied", helper="ok"))
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, installer, workstation=ws)
    (err,) = doc["errors"]
    assert code == 2 and err["code"] == "workstation_dns_missing" and err["context"]["step"] == "preflight"
    assert "thepudding-dns.service is not running" in err["message"] and err["remedy"]["command"].endswith("workstation_setup.py install")
    assert installer.calls == [] and doc["mutated"] is False
    (step,) = doc["workstation_steps"]
    assert step["step"] == "dns" and step["command"] == err["remedy"]["command"]


def test_without_systemd_resolved_the_stop_says_so_and_offers_no_setup(repo):
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    ws = workstation_for(repo, sudo=True)
    shutil.rmtree(ws.etc / "systemd" / "resolved.conf.d")
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, installer, workstation=ws)
    (err,) = doc["errors"]
    assert code == 2 and err["code"] == "workstation_dns_missing" and err["remedy"]["command"] is None
    assert "systemd-resolved" in err["message"] and "systemd-resolved" in err["remedy"]["description"]
    assert installer.calls == []


def test_without_an_svc10_install_the_dns_part_is_not_checked(repo):
    cluster = FakeCluster()
    ws = workstation_for(repo, sudo=True)
    shutil.rmtree(ws.etc / "systemd" / "resolved.conf.d")
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), workstation=ws)
    assert code == 0, doc.get("errors")


def test_without_install_missing_there_is_no_preflight(repo):
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, FakeInstaller(repo, cluster), install_missing=False, sudo=False)
    assert all((e.get("context") or {}).get("step") != "preflight" for e in doc.get("errors") or [])


def _plan(root, manifest, cluster, **kwargs):
    out = io.StringIO()
    code = ca.run_read("plan", manifest, "cluster.dev.env", "json", False, 2, out=out, runner=Readers({"vlan_id": 0}),
                       state_dir=root / ".apply-state", repo_root=root, proxmox=cluster, today=TODAY, **kwargs)
    doc = json.loads(out.getvalue())
    assert cp.validate_plan(doc) == [], cp.validate_plan(doc)  # the new warning codes are in the plan schema
    return code, doc


def test_plan_warns_with_the_same_codes_and_the_setup_command_and_keeps_its_exit_code(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    manifest = manifest_with(repo, EXPOSE)
    code, doc = _plan(repo, manifest, FakeCluster(vnets=[]), workstation_preflight=workstation_for(repo, sudo=False),
                      route_probe=NO_ROUTE.__func__)
    warnings = {w["code"]: w for w in doc["warnings"]}
    assert code == 0 and {"workstation_route_missing", "workstation_dns_missing"} <= set(warnings)
    for code_ in ("workstation_route_missing", "workstation_dns_missing"):
        context = warnings[code_]["context"]
        assert context["step"] == "preflight" and context["command"].endswith("workstation_setup.py install")
    code, doc = _plan(repo, manifest, FakeCluster(vnets=[]), workstation_preflight=workstation_for(repo, sudo=True),
                      route_probe=NO_ROUTE.__func__)
    assert not any(w["code"].startswith("workstation_") for w in doc["warnings"])
    code, doc = _plan(repo, manifest, FakeCluster(vnets=[]))
    assert not any(w["code"].startswith("workstation_") for w in doc["warnings"]), "a library call runs no preflight"
