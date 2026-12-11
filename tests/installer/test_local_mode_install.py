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

    def __init__(self, root: Path, cluster: FakeCluster, fail_on: str = "", hang_on: str = ""):
        self.root, self.cluster, self.fail_on, self.hang_on = root, cluster, fail_on, hang_on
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
        if playbook == "svc-08-bootstrap.yml":
            (self.root / ".pki").mkdir(exist_ok=True)
            (self.root / ".pki/platform-root-ca.pem").write_text("CERT\n")
        return 0, False

    def order(self):
        return [c["playbook"] for c in self.calls]


def apply(root, manifest, cluster, installer, *, install_missing=True, runner=None, route=lambda _e, _v: (True, "ok"), sudo=True,
          interactive=False, timeout=60.0):
    out = io.StringIO()
    runner = runner or FakeRunner(facts=facts_doc())
    code = ca.run_apply(manifest, "cluster.dev.env", "json", 2, out=out, runner=runner, state_dir=root / ".apply-state", repo_root=root,
                        probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY, install_missing=install_missing, installer=installer,
                        route_probe=route, sudo_ok=lambda: sudo, interactive=interactive, install_timeout=timeout,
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
    for flag in ("bootstrap_scope=all", "bootstrap_pve_identity=true", "devmachine_apply=true", "platform_devmachine_route_scope=platform_range"):
        assert flag in first, flag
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
    assert code == 2 and err["code"] == "workstation_route_missing" and err["remedy"]["command"].startswith("sudo ip route add 10.0.0.0/16 via ")
    assert installer.calls == []


def test_a_missing_route_is_added_once_when_sudo_works(repo):  # LM-NET-01, 02
    cluster = FakeCluster()
    installer = FakeInstaller(repo, cluster)
    state = {"routed": False}

    def route(_env, _vlan):
        return (True, "ok") if state["routed"] else (False, "no route to 10.0.20.1 (VLAN 20)")

    def install(argv, env, fds, cwd, timeout, interactive):
        if "bootstrap_scope=devmachine" in argv:
            state["routed"] = True
        return installer(argv, env, fds, cwd, timeout, interactive)

    code, doc, _ = apply(repo, manifest_with(repo), cluster, install, route=route)
    assert code == 0 and doc["installs"][0]["service"] == "workstation-route"
    assert "platform_devmachine_route_scope=platform_range" in installer.calls[0]["argv"]


def test_a_terminal_asks_for_the_sudo_password(repo):  # LM-NET-02
    cluster = FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    apply(repo, manifest_with(repo), cluster, installer, sudo=False, interactive=True)
    assert "--ask-become-pass" in installer.calls[0]["argv"] and installer.calls[0]["interactive"] is True


def test_a_vpn_overlap_gets_the_specific_route(repo):
    cluster = FakeCluster()
    code, doc, _ = apply(repo, manifest_with(repo), cluster, FakeInstaller(repo, cluster), sudo=False,
                         route=lambda _e, v: (False, f"VLAN {v}: traffic goes via 10.8.0.1 on tun0. Another route overlaps the range"))
    assert code == 2 and doc["errors"][0]["remedy"]["command"].startswith("sudo ip route add 10.0.20.0/24 via ")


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
