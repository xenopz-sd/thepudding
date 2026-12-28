"""PLATFORM_DNS_MODE: the workstation DNS for the platform domain, set up by thepudding (`managed`) or routed outside it (`external`).

`managed` (the default) is as before: after SVC-10 apply writes the dnsmasq forwarder file and the systemd-resolved drop-in through the
helper, and the preflight stops with `workstation_dns_missing` without the one-time setup. `external` (the platform domain is routed to
the platform DNS through a VPN or a router): none of that runs and no setup is needed; once SVC-10 answers, apply resolves
`auth.<PLATFORM_DOMAIN>` through the workstation's normal resolver and stops with exit 2 `workstation_dns_unresolved` unless it gives
the platform's ingress `10.<N>.20.12`. The wizard writes the mode: `--dns-mode`, else the one in the file, else external when the route
mode is external and the name already resolves.
"""
from __future__ import annotations
import io
import json
from pathlib import Path

import pytest

import cluster_env
import cluster_env_wizard as wiz
import consumer_install as ci
import proxmox_discover as pd
from test_consumer_apply_launcher import FakeRunner, facts_doc, put_manifest, result_of, run
from test_local_mode_install import EXPOSE, FIRST_RUN_ENV, FakeInstaller, manifest_with, workstation_for
from test_local_mode_registration import ENV_TEXT, FakeCluster, repo  # noqa: F401
from test_workstation_network import Desk

EXTERNAL = "PLATFORM_DNS_MODE=external\n"
NAME, INGRESS = "auth.platform.example.test", "10.0.20.12"
HINT = "route the platform domain to the platform DNS through your VPN or router"


class Resolver:
    """The workstation's normal resolver: answers ``answers`` for every name and records what it was asked."""
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, name):
        self.calls.append(name)
        return list(self.answers)


def _apply(repo, manifest, resolver, *, env=FIRST_RUN_ENV + EXTERNAL, setup=False, desk=None, install_missing=True, cluster=None):
    """``setup`` False: the one-time workstation setup was never run (no helper, no forwarder), which stops managed mode."""
    (repo / "cluster.dev.env").write_text(env)
    cluster = cluster or FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    ws = workstation_for(repo, sudo=setup, desk=desk or Desk(nm="denied", helper="ok" if setup else "missing"))
    import consumer_apply as ca
    from test_local_mode_install import TODAY
    out = io.StringIO()
    code = ca.run_apply(manifest, "cluster.dev.env", "json", 2, out=out, runner=FakeRunner(facts=facts_doc()), state_dir=repo / ".apply-state",
                        repo_root=repo, probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY, install_missing=install_missing,
                        installer=installer, route_probe=lambda _e, _v: (True, "ok"), workstation=ws, environ={"PATH": "/usr/bin"},
                        resolve_probe=resolver)
    return code, result_of(out.getvalue()), ws, installer, cluster


# --- the key --------------------------------------------------------------------------------------------------------------------------------
def test_absent_is_managed_and_external_is_read():
    assert cluster_env.resolve_dns_mode({}) == "managed"
    assert cluster_env.resolve_dns_mode({"PLATFORM_DNS_MODE": "managed"}) == "managed"
    assert cluster_env.resolve_dns_mode({"PLATFORM_DNS_MODE": "external"}) == "external"


def test_another_value_is_refused_naming_the_key_never_the_value():
    with pytest.raises(cluster_env.ValidationError, match="PLATFORM_DNS_MODE must be one of managed, external") as exc:
        cluster_env.resolve_dns_mode({"PLATFORM_DNS_MODE": "vpn-SENTINEL"})
    assert "SENTINEL" not in str(exc.value)


def test_apply_with_an_invalid_mode_stops_before_anything(repo):
    resolver = Resolver([INGRESS])
    code, doc, _, installer, _c = _apply(repo, manifest_with(repo), resolver, env=FIRST_RUN_ENV + "PLATFORM_DNS_MODE=vpn\n")
    assert code == 2 and doc["errors"][0]["code"] == "cluster_env_invalid" and installer.calls == [] and resolver.calls == []


def test_cluster_env_example_documents_the_key_and_its_default():
    text = (Path(__file__).resolve().parents[2] / "cluster.env.example").read_text(encoding="utf-8")
    assert '#PLATFORM_DNS_MODE="managed"' in text and "workstation_dns_unresolved" in text


# --- apply: external ------------------------------------------------------------------------------------------------------------------------
def test_external_skips_the_workstation_dns_step_and_needs_no_setup_when_the_name_resolves(repo):
    desk = Desk(nm="denied", helper="missing")  # the one-time setup was never run: managed mode would stop at the preflight
    resolver = Resolver([INGRESS])
    code, doc, ws, installer, _c = _apply(repo, manifest_with(repo, EXPOSE), resolver, desk=desk)
    assert code == 0, doc.get("errors")
    assert "svc-10-bootstrap.yml" in installer.order()
    assert resolver.calls == [NAME], "the platform name is asked through the normal resolver, once"
    dns = doc["workstation"]["dns"]
    assert dns["path"] == "external" and dns["changed"] is False and dns["files"] == []
    assert not (ws.etc / "thepudding/dnsmasq.d/thepudding-0.conf").exists(), "no forwarder file"
    assert not (ws.etc / "systemd/resolved.conf.d/thepudding-0.conf").exists(), "no resolved drop-in"
    assert not any("dns-forward" in str(c) or "dns-resolve" in str(c) for c in desk.calls), "the helper was not asked for DNS"
    assert "workstation_steps" not in doc


@pytest.mark.parametrize("answers", [[], ["10.0.20.99"], ["192.0.2.7", "10.0.20.25"]])
def test_external_stops_with_exit_2_when_the_name_does_not_resolve_to_the_ingress(repo, answers):
    code, doc, _, installer, _c = _apply(repo, manifest_with(repo, EXPOSE), Resolver(answers))
    (err,) = doc["errors"]
    assert code == 2 and err["code"] == "workstation_dns_unresolved" and err["retryable"] is True
    assert NAME in err["message"] and INGRESS in err["message"]
    assert HINT in err["remedy"]["description"] and "PLATFORM_DNS_MODE=external" in err["remedy"]["description"]
    assert err["remedy"]["command"].startswith(f"getent ahostsv4 {NAME}")
    assert err["context"]["workstation_steps"] == "dns: external" and err["context"]["check"] == NAME
    assert "svc-10-bootstrap.yml" in installer.order() and doc["mutated"] is True, "checked after the installs, before the apply playbook"


def test_external_does_not_check_before_svc10_answers(repo):
    resolver = Resolver([])
    code, doc, _, installer, _c = _apply(repo, manifest_with(repo), resolver)  # no expose or sso block: SVC-10 is not installed
    assert code == 0 and "svc-10-bootstrap.yml" not in installer.order() and resolver.calls == []


def test_external_checks_also_on_a_rerun_without_install_missing(repo):
    code, _, _, _, cluster = _apply(repo, manifest_with(repo, EXPOSE), Resolver([INGRESS]))
    assert code == 0
    resolver = Resolver([])  # the platform is installed now (token in the file, p20, SVC-10 evidence); the name stopped resolving
    token = "PROXMOX_API_TOKEN=minted-SENTINEL\n"
    code, doc, _, _, _ = _apply(repo, manifest_with(repo, EXPOSE), resolver, install_missing=False, cluster=cluster,
                                env=ENV_TEXT.replace("PROXMOX_API_TOKEN=SENTINEL-token-ABC123\n", token) + EXTERNAL)
    assert code == 2 and doc["errors"][0]["code"] == "workstation_dns_unresolved" and resolver.calls == [NAME]


def test_the_playbook_preflight_hint_becomes_the_external_error(repo):  # a non-install run: the control node does not resolve the name
    (repo / "cluster.dev.env").write_text((repo / "cluster.dev.env").read_text(encoding="utf-8") + EXTERNAL, encoding="utf-8")
    code, text = run(repo, put_manifest(repo), FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="workstation_dns_missing")),
                     proxmox=FakeCluster(), route_probe=lambda _e, _v: (True, "ok"), workstation=workstation_for(repo))
    err = result_of(text)["errors"][0]
    assert code == 2 and err["code"] == "workstation_dns_unresolved" and HINT in err["remedy"]["description"]
    assert "setup" not in (err["remedy"]["command"] or "")


# --- apply: managed (unchanged) -------------------------------------------------------------------------------------------------------------
def test_managed_still_stops_without_the_setup_and_never_asks_the_resolver(repo):
    resolver = Resolver([INGRESS])
    code, doc, _, installer, _c = _apply(repo, manifest_with(repo, EXPOSE), resolver, env=FIRST_RUN_ENV)
    err = doc["errors"][0]
    assert code == 2 and err["code"] == "workstation_dns_missing" and err["remedy"]["command"].endswith("workstation_setup.py install")
    assert resolver.calls == [] and installer.calls == []


def test_managed_with_the_setup_writes_the_files_and_never_asks_the_resolver(repo):
    resolver = Resolver([])
    code, doc, ws, _, _c = _apply(repo, manifest_with(repo, EXPOSE), resolver, env=FIRST_RUN_ENV + "PLATFORM_DNS_MODE=managed\n", setup=True)
    assert code == 0 and doc["workstation"]["dns"]["path"] == "helper" and resolver.calls == []
    assert (ws.etc / "thepudding/dnsmasq.d/thepudding-0.conf").exists()


# --- the default resolver probe -------------------------------------------------------------------------------------------------------------
def test_the_default_probe_uses_getaddrinfo_and_returns_ipv4_addresses(monkeypatch):
    import socket
    asked = []

    def fake(name, port, family=0, type=0, **_kw):
        asked.append((name, family))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.20.12", 0)), (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.20.12", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert ci.default_resolve_probe(NAME) == ["10.0.20.12"] and asked == [(NAME, socket.AF_INET)]

    def refuse(*_a, **_k):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    assert ci.default_resolve_probe(NAME) == []


# --- the wizard -----------------------------------------------------------------------------------------------------------------------------
def test_the_wizard_proposes_external_only_for_an_external_route_and_a_resolving_name():
    assert pd.choose_dns_mode("external", "lab.example.test", lambda _n: True)[0] == "external"
    assert pd.choose_dns_mode("external", "lab.example.test", lambda _n: False)[0] == "managed"
    assert pd.choose_dns_mode("managed", "lab.example.test", lambda _n: True)[0] == "managed"
    asked = []
    pd.choose_dns_mode("external", "lab.example.test", lambda n: asked.append(n) or True)
    assert asked == ["auth.lab.example.test"]


def _discover(home, env_file, **kw):
    from test_proxmox_discover import FakeHost
    (home / ".ssh").mkdir(exist_ok=True)
    (home / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAA test\n")
    report: dict = {}
    pd.discover(host="192.0.2.10", domain="lab.example.test", env_file=env_file, runner=FakeHost(), ssh_dir=home / ".ssh", out=io.StringIO(),
                report=report, persistence=lambda _v: {"persistent": True, "reason": "x"}, resolver_root=home / "r", **kw)
    return report


def test_the_wizard_writes_the_mode_proposes_it_keeps_it_and_the_option_wins(tmp_path):
    env_file = tmp_path / "cluster.dev.env"
    report = _discover(tmp_path, env_file, route_mode="external", dns_resolves=lambda _n: True)  # proposed
    assert "PLATFORM_DNS_MODE=external" in env_file.read_text() and report["dns_mode"] == "external" and report["dns_mode_reason"]
    report = _discover(tmp_path, env_file, dns_resolves=lambda _n: False)  # kept: the file wins over a new proposal
    assert report["dns_mode"] == "external" and report["dns_mode_reason"].startswith("kept from")
    report = _discover(tmp_path, env_file, dns_mode="managed")  # the option wins over the file
    assert "PLATFORM_DNS_MODE=managed" in env_file.read_text() and report["dns_mode_reason"] == "--dns-mode"
    other = tmp_path / "other.env"
    report = _discover(tmp_path, other, route_mode="external", dns_resolves=lambda _n: False)  # route external, name unresolved
    assert "PLATFORM_DNS_MODE=managed" in other.read_text() and report["dns_mode"] == "managed"


def test_the_wizard_cli_accepts_dns_mode_and_refuses_another_value(monkeypatch, tmp_path, capsys):
    seen = {}
    monkeypatch.setattr(pd, "discover", lambda **kw: seen.update(kw) or {})
    args = ["--env-file", str(tmp_path / "c.env"), "--discover", "--host", "192.0.2.10", "--domain", "lab.example.test"]
    assert wiz.main([*args, "--dns-mode", "external"]) == 0 and seen["dns_mode"] == "external"
    wiz.main(args)
    assert seen["dns_mode"] is None
    with pytest.raises(SystemExit):
        wiz.main([*args, "--dns-mode", "vpn"])
    capsys.readouterr()


# --- the result schemas and the docs --------------------------------------------------------------------------------------------------------
def test_the_schemas_know_the_new_code_and_the_external_dns_path():
    root = Path(__file__).resolve().parents[2] / "scripts" / "installer"
    apply_schema = json.loads((root / "consumer-apply-result.schema.json").read_text(encoding="utf-8"))
    flat = json.dumps(apply_schema)
    assert '"workstation_dns_unresolved"' in flat
    assert "workstation_dns_unresolved" in (root / "consumer-plan-result.schema.json").read_text(encoding="utf-8")


def test_the_docs_and_the_changelog_describe_the_mode():
    repo_root = Path(__file__).resolve().parents[2]
    for rel in ("README.md", "docs/CONSUMER-APPLY-REFERENCE.md", "skills/thepudding/SKILL.md"):
        text = (repo_root / rel).read_text(encoding="utf-8")
        assert "PLATFORM_DNS_MODE=external" in text and "workstation_dns_unresolved" in text, rel
    assert "workstation_dns_unresolved" in (repo_root / "skills/thepudding/references/errors.md").read_text(encoding="utf-8")
    assert "PLATFORM_DNS_MODE" in (repo_root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [0.23.1]", 1)[0]  # added after v0.23.1 (Unreleased or a later version)
