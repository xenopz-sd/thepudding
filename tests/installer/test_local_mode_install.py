"""consumer-local-mode L4/L5: `apply --install-missing` installs the prerequisites, the route and the missing services, in the proven
order, then applies (LM-INS-01 to 11, LM-NET-01, 02). Offline: a fake installer plays each bootstrap (it writes the API token, the
generated inventories, the root CA), a fake cluster and a fake route probe.
"""
from __future__ import annotations
import datetime as dt
import io
import json
from pathlib import Path

import pytest

import consumer_apply as ca
from test_consumer_apply_launcher import FakeRunner, facts_doc, put_manifest, result_of
from test_local_mode_registration import ENV_TEXT, FakeCluster, repo  # noqa: F401

TODAY = dt.date(2026, 12, 8)
FIRST_RUN_ENV = ENV_TEXT.replace("PROXMOX_API_TOKEN=SENTINEL-token-ABC123\n", "PROXMOX_ADMIN_PASSWORD=SENTINEL-admin-pw\n")
INVENTORY = {"svc-07-bootstrap.yml": "svc-07-secrets-manager", "svc-10-bootstrap.yml": "svc-10-internal-dns",
             "svc-08-bootstrap.yml": "svc-08-internal-pki", "svc-09-reverse-proxy.yml": "svc-09-reverse-proxy",
             "svc-09-bootstrap.yml": "svc-09-reverse-proxy", "svc-06-bootstrap.yml": "svc-06-identity-provider",
             "svc-03-bootstrap.yml": "svc-03-object-storage"}


class FakeInstaller:
    """Plays the bootstraps: the prerequisites write the API token and create VNet p20; each service writes its generated inventory;
    SVC-08 publishes the root CA. ``fail_on`` / ``hang_on`` name a playbook that fails or times out."""

    def __init__(self, root: Path, cluster: FakeCluster, fail_on: str = "", hang_on: str = "", partial_on: str = ""):
        # A successful bootstrap ends with its completion marker; ``partial_on`` names a playbook that writes its inventory and then
        # fails, the first time only (the guests exist, the last step did not run).
        self.root, self.cluster, self.fail_on, self.hang_on, self.partial_on = root, cluster, fail_on, hang_on, partial_on
        self.calls: list[dict] = []

    def __call__(self, argv, env, pass_fds, cwd, timeout, interactive):
        playbook = next(a.split("/")[-1] for a in argv if a.endswith(".yml") and "playbooks/" in a)
        self.calls.append({"playbook": playbook, "argv": list(argv), "env": dict(env), "pass_fds": list(pass_fds), "timeout": timeout,
                           "interactive": interactive})
        if playbook == self.hang_on:
            return None, True
        if playbook == self.fail_on:
            return 2, False
        if playbook == "platform-bootstrap.yml" and "bootstrap_scope=all" in argv:
            path = self.root / "cluster.dev.env"
            text = path.read_text()
            if "PROXMOX_API_TOKEN=" not in text:
                path.write_text(text + "PROXMOX_API_TOKEN=minted-SENTINEL\n")
            if "p20" not in self.cluster._vnets:
                self.cluster._vnets.append("p20")
        if playbook in INVENTORY:
            (self.root / "ansible/inventory").mkdir(parents=True, exist_ok=True)
            (self.root / f"ansible/inventory/{INVENTORY[playbook]}.generated.yml").write_text("all: {}\n")
            if playbook == self.partial_on:
                self.partial_on = ""
                return 2, False
            (self.root / f"ansible/inventory/{INVENTORY[playbook]}.installed.json").write_text('{"service": "x"}\n')
        if playbook == "svc-08-bootstrap.yml":
            (self.root / ".pki").mkdir(exist_ok=True)
            (self.root / ".pki/platform-root-ca.pem").write_text("CERT\n")
        return 0, False

    def order(self):
        return [c["playbook"] for c in self.calls]


def workstation_for(root, sudo=True, desk=None):
    """The workstation of these tests (workstation-networking): ``sudo`` true means the one-time setup was run (the root-owned helper,
    allowed, and the local DNS forwarder), false that neither NetworkManager nor the helper can change anything (the announced setup
    step). The helper runs in-process against a scratch root next to the repo; its home is the scratch repo."""
    import workstation_network as wn
    from test_workstation_network import Desk, Forwarder
    sysroot = root.parent / "workstation-root"
    etc = sysroot / "etc"
    (etc / "thepudding" / "dnsmasq.d").mkdir(parents=True, exist_ok=True)
    (etc / "systemd" / "resolved.conf.d").mkdir(parents=True, exist_ok=True)
    if sudo:
        (etc / "systemd" / "system").mkdir(parents=True, exist_ok=True)
        (etc / "systemd" / "system" / "thepudding-dns.service").write_text("[Service]\n", encoding="utf-8")
    desk = desk or Desk(nm="denied", helper="ok" if sudo else "missing")
    if desk.root is None:
        desk.root = sysroot
    timing = {"sleep": desk.sleep, "clock": desk.clock} if hasattr(desk, "clock") else {"sleep": lambda _s: None}
    return wn.Workstation(run=desk, home=root, etc=etc, resolve=Forwarder(etc), **timing)


def apply(root, manifest, cluster, installer, *, install_missing=True, runner=None, route=lambda _e, _v: (True, "ok"), sudo=True,
          timeout=60.0, workstation=None):
    out = io.StringIO()
    runner = runner or FakeRunner(facts=facts_doc())
    code = ca.run_apply(manifest, "cluster.dev.env", "json", 2, out=out, runner=runner, state_dir=root / ".apply-state", repo_root=root,
                        probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY, install_missing=install_missing, installer=installer,
                        route_probe=route, workstation=workstation or workstation_for(root, sudo), install_timeout=timeout,
                        environ={"OPENBAO_ADMIN_TOKEN": "stale-SENTINEL", "PATH": "/usr/bin"})
    return code, result_of(out.getvalue()), runner


def manifest_with(root, extra: str = "") -> str:
    manifest = put_manifest(root, "database-only")
    path = root / manifest
    path.write_text(path.read_text() + "secrets: {}\nworkload:\n  enabled: true\n" + extra)
    return manifest


EXPOSE = "expose:\n  enabled: true\n  port: 8080\n  health_path: /healthz\n"


def test_a_bare_platform_is_installed_registered_and_applied_in_one_run(repo):  # LM-INS-01, 02, LM-DOC-01 (the quick start)
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, runner = apply(repo, manifest_with(repo), cluster, installer)
    assert code == 0 and installer.order() == ["platform-bootstrap.yml", "svc-07-bootstrap.yml"] and len(runner.calls) == 1
    first = " ".join(installer.calls[0]["argv"])
    for flag in ("bootstrap_scope=all", "bootstrap_pve_identity=true", "platform_devmachine_route_scope=platform_range"):
        assert flag in first, flag
    assert "devmachine_apply" not in first and "--ask-become-pass" not in first, "the route is workstation_network's, not the role's"
    assert [i["service"] for i in doc["installs"]] == ["platform-foundation", "SVC-07"] and all(i["outcome"] == "succeeded" for i in doc["installs"])
    assert doc["registration"]["registered_locally"] is True


def test_the_identity_is_minted_only_without_a_token(repo):
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    apply(repo, manifest_with(repo), cluster, installer)
    argv = installer.calls[0]["argv"]
    assert "bootstrap_pve_identity=true" not in argv and "bootstrap_pve_token_force=true" not in argv and "bootstrap_scope=all" in argv


def test_without_the_flag_missing_prerequisites_are_exit_4_with_the_flag_as_remedy(repo):  # LM-INS-08
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, runner = apply(repo, manifest_with(repo), cluster, installer, install_missing=False)
    err = doc["errors"][0]
    assert code == 4 and err["code"] == "missing_platform_service" and err["context"]["service"] == "platform-foundation"
    assert err["remedy"]["command"].endswith("--install-missing") and installer.calls == [] and runner.calls == []


def test_the_first_run_needs_no_admin_password_and_rotates_the_token(repo):  # QS-ID-01, QS-ID-02
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV.replace("PROXMOX_ADMIN_PASSWORD=SENTINEL-admin-pw\n", ""))
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo), cluster, installer)
    first = installer.calls[0]["argv"]
    assert code == 0 and "bootstrap_pve_identity=true" in first and "bootstrap_pve_token_force=true" in first


def test_expose_installs_dns_and_pki_and_reruns_openbao_before_the_edge(repo):  # LM-INS-09, 10, 11
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, installer)
    assert code == 0
    assert installer.order() == ["svc-07-bootstrap.yml", "svc-10-bootstrap.yml", "svc-08-bootstrap.yml", "svc-07-bootstrap.yml",
                                 "svc-09-bootstrap.yml"]
    edge = installer.calls[-1]["argv"]
    assert "traefik_dashboard_auth_disabled=true" in edge and "traefik_tls_self_signed=true" not in edge, "the root CA is present"


def test_the_re_run_after_svc08_is_labelled_not_reported_as_a_second_install(repo):  # AC-12 run 4 observation
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, installer)
    installs = doc["installs"]
    assert code == 0 and [i["service"] for i in installs] == ["SVC-07", "SVC-10", "SVC-08", "SVC-07", "SVC-09"]
    assert [i.get("rerun_after") for i in installs] == [None, None, None, "SVC-08", None]
def test_sso_installs_the_edge_and_zitadel_without_its_stand_ins(repo):  # LM-INS-09, 11
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    sso = ("sso:\n  app_registrations:\n    - name: web\n      app_type: public-spa\n      redirect_uris:\n"
           "        - \"https://${platform_domain}/cb\"\n")
    code, doc, _ = apply(repo, manifest_with(repo, sso), cluster, installer)
    assert code == 0 and installer.order()[-2:] == ["svc-09-bootstrap.yml", "svc-06-bootstrap.yml"]
    zitadel = installer.calls[-1]["argv"]
    assert "svc06_zitadel_vmid=1103" in zitadel and not any("zitadel_mock_edge_network" in a or "zitadel_tls_self_signed" in a for a in zitadel)


def test_a_second_run_installs_nothing(repo):
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    apply(repo, manifest_with(repo, EXPOSE), cluster, installer)
    before = len(installer.calls)
    code, doc, _ = apply(repo, (repo / "infra/projects").as_posix() and "infra/projects/" + next(
        p.name for p in (repo / "infra/projects").iterdir() if p.name != "_TEMPLATE") + "/consumer-manifest.yml", cluster, installer)
    assert code == 0 and len(installer.calls) == before and doc["installs"] == []


def test_a_failed_install_stops_and_the_same_command_resumes(repo):  # LM-INS-05
    cluster = FakeCluster()
    manifest = manifest_with(repo, EXPOSE)
    failing = FakeInstaller(repo, cluster, fail_on="svc-08-bootstrap.yml")
    code, doc, runner = apply(repo, manifest, cluster, failing)
    err = doc["errors"][0]
    assert code == 5 and err["code"] == "run_failed" and err["context"] == {"reason": "install_failed", "service": "SVC-08"}
    assert err["retryable"] is True and err["remedy"]["command"].endswith("--install-missing") and runner.calls == []
    assert [i["outcome"] for i in doc["installs"]] == ["succeeded", "succeeded", "failed"]
    resumed = FakeInstaller(repo, cluster)
    code, _, _ = apply(repo, manifest, cluster, resumed)
    assert code == 0 and resumed.order() == ["svc-08-bootstrap.yml", "svc-07-bootstrap.yml", "svc-09-bootstrap.yml"]


def test_an_install_that_times_out_is_exit_5_install_timeout(repo):  # LM-INS-04
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster, hang_on="svc-07-bootstrap.yml")
    code, doc, _ = apply(repo, manifest_with(repo), cluster, installer, timeout=7.0)
    assert code == 5 and doc["errors"][0]["context"]["reason"] == "install_timeout" and installer.calls[0]["timeout"] == 7.0
    assert doc["installs"][0]["outcome"] == "timed_out"


def test_a_missing_route_without_sudo_is_exit_2_with_the_one_command(repo):  # LM-NET-01
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo), cluster, installer, route=lambda _e, v: (False, f"VLAN {v}: traffic goes via 192.168.0.1"),
                         sudo=False)
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "workstation_route_missing" and err["remedy"]["command"].endswith("workstation_setup.py install")
    assert doc["workstation"]["route"]["path"] == "announced" and doc["workstation"]["route"]["target"] == "10.0.0.0/16"
    assert doc["workstation"]["route"]["manual"].startswith("sudo ip route add 10.0.0.0/16 via ")
    assert installer.calls == []


def test_a_missing_route_is_added_once_when_the_helper_works(repo):  # LM-NET-01, 02; workstation-networking R4
    from test_workstation_network import Desk
    import workstation_network as wn
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    desk = Desk(nm="denied", helper="ok")

    def route(_env, _vlan):
        added = any(c[:4] == ["sudo", "-n", wn.HELPER, "route-add"] for c in desk.calls)
        return (True, "ok") if added else (False, "no route to 10.0.20.1 (VLAN 20)")

    code, doc, _ = apply(repo, manifest_with(repo), cluster, installer, route=route, workstation=workstation_for(repo, desk=desk))
    assert code == 0 and [c for c in desk.calls if c[:2] == ["sudo", "-n"] and c[3] == "route-add"] == [
        ["sudo", "-n", wn.HELPER, "route-add", "0", LAN_IP]]
    route_doc = doc["workstation"]["route"]
    assert {k: route_doc[k] for k in ("path", "target", "via", "changed", "persistent", "manual")} == {
        "path": "helper", "target": "10.0.0.0/16", "via": LAN_IP, "changed": True, "persistent": False,
        "manual": f"sudo ip route add 10.0.0.0/16 via {LAN_IP}"}
    assert all("bootstrap_scope=devmachine" not in c["argv"] for c in installer.calls), "no install runs for the route any more"
    assert "workstation-route" not in [i["service"] for i in doc["installs"]]


def test_networkmanager_adds_the_route_without_sudo(repo):  # workstation-networking R3, AC-9's path
    from test_workstation_network import Desk
    cluster = FakeCluster()
    desk = Desk(nm="managed", helper="missing")
    with (repo / "cluster.dev.env").open("a", encoding="utf-8") as env:
        env.write("PROXMOX_SSH_PUBLIC_KEY_FILE=/home/u/.ssh/id_ed25519.pub\n")

    def route(_env, _vlan):
        return (True, "ok") if any(c[:3] == ["nmcli", "device", "reapply"] for c in desk.calls) else (False, "no route (VLAN 20)")

    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), route=route,
                         workstation=workstation_for(repo, desk=desk))
    assert code == 0, json.dumps(doc.get("errors"))[:1500]
    assert doc["workstation"]["route"]["path"] == "nm" and doc["workstation"]["route"]["persistent"] is True
    assert desk.sudo_calls() == [] and doc["workstation"]["ssh_pin"]["written"] is True
    assert "Host 10.0.*" in (repo / ".ssh" / "config").read_text()


def test_an_install_that_fails_after_its_inventory_is_finished_on_resume(repo):  # AC-11: the half-installed SVC-07 was skipped
    cluster = FakeCluster()
    manifest = manifest_with(repo)
    partial = FakeInstaller(repo, cluster, partial_on="svc-07-bootstrap.yml")
    code, doc, runner = apply(repo, manifest, cluster, partial)
    err = doc["errors"][0]
    assert code == 5 and err["context"] == {"reason": "install_failed", "service": "SVC-07"} and runner.calls == []
    assert "partly installed one (SVC-07) is finished" in err["remedy"]["description"]
    assert (repo / "ansible/inventory/svc-07-secrets-manager.generated.yml").exists()
    assert not (repo / "ansible/inventory/svc-07-secrets-manager.installed.json").exists()
    resumed = FakeInstaller(repo, cluster)
    code, doc, runner = apply(repo, manifest, cluster, resumed)
    assert code == 0 and len(runner.calls) == 1
    assert resumed.order()[0] == "svc-07-bootstrap.yml", "the partial SVC-07 is installed again, not skipped"
    assert (repo / "ansible/inventory/svc-07-secrets-manager.installed.json").exists()


def test_prerequisites_installed_before_a_route_stop_are_reported_as_mutated(repo):  # AC-11: mutated was false after an install
    # The helper is set up, so the preflight passes; the route it adds after the prerequisites is still not used (another route
    # wins), so apply stops after an install, and that run is mutated.
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo), cluster, installer, sudo=True,
                         route=lambda _e, v: (False, f"no route to 10.0.{v}.1 (VLAN {v})"))
    assert code == 2 and doc["errors"][0]["code"] == "workstation_route_missing"
    assert (doc["errors"][0]["context"] or {}).get("step") != "preflight"
    assert doc["installs"][0]["outcome"] == "succeeded" and doc["mutated"] is True


def test_a_stop_before_any_change_is_not_mutated(repo):
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), sudo=False,
                         route=lambda _e, v: (False, f"no route to 10.0.{v}.1 (VLAN {v})"))
    assert code == 2 and doc["installs"] == [] and doc["mutated"] is False


def test_no_install_asks_for_a_sudo_password(repo):  # workstation-networking AC-6 (replaces LM-NET-02's one prompt)
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    apply(repo, manifest_with(repo), cluster, installer, sudo=False)
    assert "--ask-become-pass" not in installer.calls[0]["argv"] and installer.calls[0]["interactive"] is False


def test_a_vpn_overlap_gets_the_specific_route(repo):
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), sudo=False,
                         route=lambda _e, v: (False, f"VLAN {v}: traffic goes via 10.8.0.1 on tun0. Another route overlaps the range"))
    assert code == 2 and doc["workstation"]["route"]["target"] == "10.0.20.0/24"
    assert doc["workstation"]["route"]["manual"].startswith("sudo ip route add 10.0.20.0/24 via ")


LAN_IP = "192.0.2.1"  # the Proxmox host of ENV_TEXT (PROXMOX_ENDPOINT); the remedy names it
_MATCH = json.loads((Path(__file__).resolve().parents[2] / "tests/fixtures/live-shapes/ip-route-show-match.json").read_text())


def _real_probe(case_name):
    """A route probe that returns route_check's own message for a recorded live shape, moved to index 0 and VLAN v."""
    import route_check as rc
    case = _MATCH["cases"][case_name]
    def shift(routes):
        return [{**r, **({"dst": r["dst"].replace(f"10.{case['platform_index']}.", "10.0.", 1)} if r.get("dst", "").startswith("10.") else {})}
                for r in routes]
    return lambda _env, v: rc.evaluate(shift(case["route_get"]), v, _MATCH["proxmox_lan_ip"], 0, covering=shift(case["match"]))


def test_only_a_default_route_gets_the_platform_block_with_the_real_message(repo):  # AC-11: the /24 was printed
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), sudo=False,
                         route=_real_probe("missing_platform_route"))
    assert code == 2 and doc["errors"][0]["code"] == "workstation_route_missing"
    assert doc["workstation"]["route"]["manual"] == f"sudo ip route add 10.0.0.0/16 via {LAN_IP}"


def test_a_genuine_overlap_gets_the_vlan_route_with_the_real_message(repo):
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), sudo=False,
                         route=_real_probe("vpn_captures_range"))
    assert code == 2 and doc["workstation"]["route"]["manual"] == f"sudo ip route add 10.0.20.0/24 via {LAN_IP}"


def test_gitlab_mode_refuses_the_flag(repo):  # LM-MODE-02
    (repo / "cluster.dev.env").write_text(ENV_TEXT + "REGISTRATION_MODE=gitlab\n")
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster))
    assert code == 2 and doc["errors"][0]["code"] == "usage_error" and cluster.reads == 0


def test_no_secret_reaches_an_install_argv_or_the_result_and_the_lock_is_passed(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, installer)
    assert code == 0
    for call in installer.calls:
        assert "SENTINEL" not in " ".join(call["argv"]) and "OPENBAO_ADMIN_TOKEN" not in call["env"] and call["pass_fds"]
    assert "SENTINEL" not in json.dumps(doc)


@pytest.mark.parametrize("environment", ["acc", "prod"])
def test_a_command_with_a_placeholder_is_never_run(repo, environment):  # LM-INS-06
    (repo / "cluster.dev.env").write_text(ENV_TEXT.replace("PLATFORM_ENVIRONMENT=dev", f"PLATFORM_ENVIRONMENT={environment}"))
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, installer)
    err = doc["errors"][0]
    assert code == 4 and err["context"]["service"] == "SVC-09" and "<address>" in err["remedy"]["command"]
    assert "svc-09-bootstrap.yml" not in installer.order()


def test_an_exit_4_from_the_playbook_names_the_flag_in_local_mode(repo):  # LM-INS-08
    cluster = FakeCluster()
    runner = FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="missing_platform_service"))
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), install_missing=False, runner=runner)
    assert code == 4 and any(e["code"] == "missing_platform_service" and e["remedy"]["command"].endswith("--install-missing")
                             for e in doc["errors"])


def test_an_outside_manifest_gives_the_installs_the_cluster_env_relative_to_the_clone(repo, tmp_path):  # agent-skill A1, found live at A7
    """The roles join cluster_env_file onto the clone; an absolute path became <clone>//<path> and the prerequisites failed."""
    inside = repo / manifest_with(repo)
    outside = tmp_path / "my-app" / "thepudding" / "consumer-manifest.yml"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(inside.read_bytes())
    inside.unlink()
    inside.parent.rmdir()  # the local registration copies _TEMPLATE/ into an absent slug directory
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV)
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    code, doc, runner = apply(repo, str(outside), cluster, installer)
    assert code == 0, doc["errors"]
    for call in installer.calls:
        assert "cluster_env_file=cluster.dev.env" in call["argv"], call["argv"]
    assert "cluster_env_file=cluster.dev.env" in runner.calls[0]["argv"]
    assert (outside.parent / "consumer-handoff.yml").exists() or doc["handoff"]["written"] is False


def test_after_svc10_installs_the_workstation_s_dns_goes_through_the_forwarder(repo):  # AC-11; workstation-networking R12, R13
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    ws = workstation_for(repo)
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, installer, workstation=ws)
    assert code == 0 and "svc-10-bootstrap.yml" in installer.order() and "workstation_steps" not in doc
    dns = doc["workstation"]["dns"]
    assert dns["path"] == "helper" and dns["changed"] is True and dns["files"][-1].endswith("resolved.conf.d/thepudding-0.conf")
    assert (ws.etc / "thepudding/dnsmasq.d/thepudding-0.conf").read_text().endswith("server=/platform.example.test/10.0.20.25\n")


def test_without_the_setup_the_dns_step_is_the_announced_setup_and_a_stop(repo):  # workstation-networking R5, R13, R18
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    code, doc, _ = apply(repo, manifest_with(repo, EXPOSE), cluster, installer, sudo=False)
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "workstation_dns_missing" and err["remedy"]["command"].endswith("workstation_setup.py install")
    (step,) = doc["workstation_steps"]
    assert step["step"] == "dns" and step["path"] == str(Path(doc["workstation"]["dns"]["files"][-1]))
    assert step["command"] == err["remedy"]["command"] and err["context"]["step"] == "preflight"
    assert installer.calls == [] and doc["installs"] == [] and doc["mutated"] is False  # stopped before any install


def test_no_workstation_step_without_an_svc10_install(repo):
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster))
    assert code == 0 and "workstation_steps" not in doc

def test_a_route_networkmanager_applies_late_is_waited_for_and_apply_goes_on(repo):  # AC-12 run 2: probed before NM applied it
    from test_workstation_network import LateDesk
    cluster = FakeCluster()
    desk = LateDesk(4.0, nm="managed", helper="missing")
    with (repo / "cluster.dev.env").open("a", encoding="utf-8") as env:
        env.write("PROXMOX_SSH_PUBLIC_KEY_FILE=/home/u/.ssh/id_ed25519.pub\n")
    import route_check
    def route(_env, vlan):  # the real decision on what the fake kernel answers now
        rc_, out = desk(["ip", "-j", "route", "get", f"10.0.{vlan}.1"])
        via = json.loads(out)[0].get("gateway")
        return (via == LAN_IP, f"VLAN {vlan}: traffic to 10.0.{vlan}.1 goes via {via}")
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), route=route,
                         workstation=workstation_for(repo, desk=desk))
    assert code == 0, doc.get("errors")
    assert doc["workstation"]["route"]["applied"] is True and 4.0 <= doc["workstation"]["route"]["waited_seconds"] <= 5.5
def test_a_route_networkmanager_does_not_apply_names_the_cause_and_the_diagnosis_not_the_setup(repo):
    from test_workstation_network import LateDesk
    cluster = FakeCluster()
    desk = LateDesk(300.0, nm="managed", helper="missing")
    with (repo / "cluster.dev.env").open("a", encoding="utf-8") as env:
        env.write("PROXMOX_SSH_PUBLIC_KEY_FILE=/home/u/.ssh/id_ed25519.pub\n")
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster),
                         route=lambda _e, v: (False, f"VLAN {v}: traffic to 10.0.{v}.1 goes via 192.0.2.254"),
                         workstation=workstation_for(repo, desk=desk))
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "workstation_route_not_applied", err
    assert "NetworkManager has not applied the route 10.0.0.0/16" in err["remedy"]["description"] and "30 s" in err["remedy"]["description"]
    assert err["remedy"]["kind"] == "operator" and "workstation_setup.py" not in json.dumps(err)
    for command in ("nmcli -g IP4.ROUTE device show enp86s0", "ip route get 10.0.20.1", "journalctl -u NetworkManager --since"):
        assert command in err["remedy"]["command"], command
    assert err["retryable"] is True and doc["workstation"]["route"]["applied"] is False
