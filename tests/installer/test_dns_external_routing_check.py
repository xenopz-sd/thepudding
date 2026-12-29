"""PLATFORM_DNS_MODE=external: is the platform domain routed to the platform DNS? (fix-dns-external-routing-check)

Before any install, the workstation preflight of `apply --install-missing` asks the workstation's normal resolver for the SOA of
PLATFORM_DOMAIN (when the run takes the DNS step). NXDOMAIN, or an SOA whose owner is a parent zone, means the public DNS answers it:
exit 2 `workstation_dns_not_routed`. The domain's own SOA passes; an undecided answer does not stop. The `auth.<domain>` check
(`workstation_dns_unresolved`) runs as soon as SVC-10 answers. Offline: crafted DNS packets and injected probes.
"""
from __future__ import annotations
import io
import struct
from pathlib import Path

import pytest

import consumer_apply as ca
import consumer_install as ci
import dns_soa
from test_consumer_apply_launcher import FakeRunner, facts_doc, result_of
from test_local_mode_install import EXPOSE, FIRST_RUN_ENV, TODAY, FakeInstaller, manifest_with, workstation_for
from test_local_mode_registration import FakeCluster, repo  # noqa: F401
from test_workstation_network import Desk

REPO = Path(__file__).resolve().parents[2]
DOMAIN = "platform.example.test"
EXTERNAL = "PLATFORM_DNS_MODE=external\n"
HINT = "the platform domain is answered by the public DNS; route it to the platform DNS through your VPN or router"


# --- crafted DNS answers --------------------------------------------------------------------------------------------------------------------
def _name(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".") if p) + b"\x00"


def _soa_rr(owner: bytes) -> bytes:
    rdata = _name("ns1.example.test") + _name("hostmaster.example.test") + struct.pack(">IIIII", 1, 3600, 600, 86400, 300)
    return owner + struct.pack(">HHIH", 6, 1, 300, len(rdata)) + rdata


def answer(qid: int, rcode: int, *, answers=(), authority=(), compress_owner=False, query=DOMAIN) -> bytes:
    question = _name(query) + struct.pack(">HH", 6, 1)
    header = struct.pack(">HHHHHH", qid, 0x8180 | rcode, 1, len(answers), len(authority), 0)
    records = b""
    for owner in (*answers, *authority):
        records += _soa_rr(b"\xc0\x0c" if compress_owner and owner == query else _name(owner))
    return header + question + records


def transport_for(rcode: int, **kw):
    def transport(server, packet, timeout):
        transport.asked = (server, packet, timeout)
        qid = struct.unpack(">H", packet[:2])[0]
        return answer(qid, rcode, **kw)
    return transport


def resolv(tmp_path, text="nameserver 127.0.0.53\noptions edns0\n"):
    path = tmp_path / "resolv.conf"
    path.write_text(text)
    return path


@pytest.mark.parametrize("rcode,kw,state", [
    (3, {"authority": ["example.test"]}, "nxdomain"),                 # the public DNS: no such name
    (3, {}, "nxdomain"),
    (0, {"authority": ["example.test"]}, "public"),                   # NODATA with the parent zone's SOA
    (0, {"authority": [""]}, "public"),                               # the root zone's SOA
    (0, {"answers": [DOMAIN]}, "routed"),                             # the platform zone itself
    (0, {"answers": [DOMAIN], "compress_owner": True}, "routed"),     # a compressed owner name
    (0, {"authority": ["other.test"]}, "unknown"),
    (0, {}, "unknown"),
    (2, {}, "unknown"),                                               # SERVFAIL: the platform DNS may not be up yet
])
def test_the_verdict_of_an_soa_answer(tmp_path, rcode, kw, state):
    result = dns_soa.check(DOMAIN, resolv_conf=resolv(tmp_path), transport=transport_for(rcode, **kw))
    assert result["state"] == state and result["server"] == "127.0.0.53"


def test_the_query_is_an_soa_question_with_recursion_to_the_first_nameserver(tmp_path):
    transport = transport_for(0, answers=[DOMAIN])
    dns_soa.check(DOMAIN, resolv_conf=resolv(tmp_path, "# comment\nsearch lan\nnameserver 10.255.255.254\nnameserver 1.1.1.1\n"),
                  transport=transport)
    server, packet, _ = transport.asked
    assert server == "10.255.255.254" and packet[2:4] == b"\x01\x00"  # RD
    assert packet[12:] == _name(DOMAIN) + struct.pack(">HH", 6, 1)


@pytest.mark.parametrize("text", ["", "search lan\n"])
def test_no_nameserver_is_undecided(tmp_path, text):
    assert dns_soa.check(DOMAIN, resolv_conf=resolv(tmp_path, text), transport=transport_for(3))["state"] == "unknown"


def test_a_timeout_or_a_malformed_answer_is_undecided(tmp_path):
    def timeout(*_a):
        raise TimeoutError("timed out")
    assert dns_soa.check(DOMAIN, resolv_conf=resolv(tmp_path), transport=timeout)["state"] == "unknown"
    assert dns_soa.check(DOMAIN, resolv_conf=resolv(tmp_path), transport=lambda *_a: b"\x00\x01")["state"] == "unknown"
    other_id = lambda _s, packet, _t: answer((struct.unpack(">H", packet[:2])[0] + 1) % 65536, 3)  # noqa: E731
    assert dns_soa.check(DOMAIN, resolv_conf=resolv(tmp_path), transport=other_id)["state"] == "unknown"


def test_the_relation_of_an_owner_to_the_domain():
    assert dns_soa.relation("a.b.test", "a.b.test.") == "self"
    assert dns_soa.relation("a.b.test", "b.test") == "parent" and dns_soa.relation("a.b.test", "") == "parent"
    assert dns_soa.relation("a.b.test", "xa.b.test") == "other" and dns_soa.relation("a.b.test", "c.a.b.test") == "other"


# --- the workstation preflight --------------------------------------------------------------------------------------------------------------
class Soa:
    def __init__(self, state, owner=None):
        self.state, self.owner, self.calls = state, owner, []

    def __call__(self, domain):
        self.calls.append(domain)
        return {"state": self.state, "owner": self.owner, "reason": "test", "server": "127.0.0.53"}


def _apply(repo, soa, *, env=FIRST_RUN_ENV + EXTERNAL, manifest_extra=EXPOSE, resolver=lambda _n: ["10.0.20.12"], cluster=None,
           install_missing=True):
    (repo / "cluster.dev.env").write_text(env)
    cluster = cluster or FakeCluster(vnets=[])
    installer = FakeInstaller(repo, cluster)
    out = io.StringIO()
    code = ca.run_apply(manifest_with(repo, manifest_extra), "cluster.dev.env", "json", 2, out=out, runner=FakeRunner(facts=facts_doc()),
                        state_dir=repo / ".apply-state", repo_root=repo, probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY,
                        install_missing=install_missing, installer=installer, route_probe=lambda _e, _v: (True, "ok"),
                        workstation=workstation_for(repo, sudo=False, desk=Desk(nm="denied", helper="missing")),
                        environ={"PATH": "/usr/bin"}, resolve_probe=resolver, soa_probe=soa)
    return code, result_of(out.getvalue()), installer


@pytest.mark.parametrize("state,owner,seen", [("nxdomain", "example.test", "NXDOMAIN"),
                                             ("public", "example.test", "the SOA of the parent zone example.test")])
def test_a_domain_the_public_dns_answers_stops_before_any_install(repo, state, owner, seen):
    soa = Soa(state, owner)
    code, doc, installer = _apply(repo, soa)
    (err,) = doc["errors"]
    assert code == 2 and err["code"] == "workstation_dns_not_routed" and err["retryable"] is False
    assert HINT in err["message"] and seen in err["message"] and DOMAIN in err["message"]
    assert err["context"]["step"] == "preflight" and err["context"]["check"] == DOMAIN
    assert "negative answer from the public DNS is final" in err["remedy"]["description"]
    assert err["remedy"]["command"].startswith(f"resolvectl query -t SOA {DOMAIN}")
    assert installer.calls == [] and doc["mutated"] is False and soa.calls == [DOMAIN]


@pytest.mark.parametrize("state", ["routed", "unknown"])
def test_the_domain_s_own_soa_or_an_undecided_answer_goes_on(repo, state):
    code, doc, installer = _apply(repo, Soa(state, DOMAIN if state == "routed" else None))
    assert code == 0 and "svc-10-bootstrap.yml" in installer.order(), doc["errors"]


def test_managed_mode_does_not_ask_the_resolver(repo):
    soa = Soa("nxdomain")
    _apply(repo, soa, env=FIRST_RUN_ENV, install_missing=True)
    assert soa.calls == []


def test_a_run_without_the_dns_step_does_not_ask(repo):
    soa = Soa("nxdomain")
    code, _, _ = _apply(repo, soa, manifest_extra="")  # no expose or sso: no SVC-10
    assert code == 0 and soa.calls == []


def test_plan_reports_it_as_a_warning(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV + EXTERNAL)
    ws = workstation_for(repo, sudo=False, desk=Desk(nm="denied", helper="missing"))
    problems = ci.workstation_preflight(ws, ca.cluster_env.load_env_file(str(repo / "cluster.dev.env")), dns_needed=True,
                                        route_probe=lambda _e, _v: (True, "ok"), soa_probe=Soa("public", "example.test"))
    assert [p["code"] for p in problems] == ["workstation_dns_not_routed"]
    schema = (REPO / "scripts/installer/consumer-plan-result.schema.json").read_text(encoding="utf-8")
    assert "workstation_dns_not_routed" in schema


# --- the auth.<domain> check runs as soon as SVC-10 answers ---------------------------------------------------------------------------------
def test_the_auth_check_runs_right_after_the_svc10_install(repo):
    code, doc, installer = _apply(repo, Soa("unknown"), resolver=lambda _n: [])
    assert code == 2 and doc["errors"][0]["code"] == "workstation_dns_unresolved"
    assert installer.order()[-1] == "svc-10-bootstrap.yml", "stopped right after SVC-10, before SVC-08"


def test_with_svc10_installed_the_auth_check_runs_before_the_next_install(repo):
    cluster = FakeCluster()
    code, _, _ = _apply(repo, Soa("routed", DOMAIN), cluster=cluster)
    assert code == 0
    sso = ("sso:\n  app_registrations:\n    - name: web\n      app_type: public-spa\n      redirect_uris:\n"
           "        - \"https://${platform_domain}/cb\"\n")
    code, doc, installer = _apply(repo, Soa("routed", DOMAIN), cluster=cluster, manifest_extra=EXPOSE + sso, resolver=lambda _n: [],
                                  env=(repo / "cluster.dev.env").read_text())
    assert code == 2 and doc["errors"][0]["code"] == "workstation_dns_unresolved"
    assert installer.calls == [], "SVC-06 is not installed before the platform name resolves"


# --- schema and docs -------------------------------------------------------------------------------------------------------------------------
def test_the_result_schema_knows_the_code():
    assert '"workstation_dns_not_routed"' in (REPO / "scripts/installer/consumer-apply-result.schema.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("rel", ["docs/CONSUMER-APPLY-REFERENCE.md", "cluster.env.example"])
def test_the_docs_explain_per_domain_routing_the_final_negative_answer_and_wsl2(rel):
    text = " ".join((REPO / rel).read_text(encoding="utf-8").replace("#", " ").split()).lower()
    for phrase in ("per-domain routing", "nrpt", "routing domain", "vpn client's dns setting", "negative answer from the public dns is final",
                   "wsl2", "wireguard tunnel", "workstation_dns_not_routed"):
        assert phrase in text, (rel, phrase)


def test_the_changelog_records_it():
    unreleased = (REPO / "CHANGELOG.md").read_text(encoding="utf-8").split("## [0.24.0]", 1)[0]
    assert "workstation_dns_not_routed" in unreleased and "workstation_dns_unresolved" in unreleased


# --- with --stop-after (fix-apply-stop-after): a staged run takes no workstation DNS step, so neither check runs ---------------------------
def test_a_staged_run_runs_neither_dns_check_and_the_final_run_runs_both(repo):
    (repo / "cluster.dev.env").write_text(FIRST_RUN_ENV + EXTERNAL)
    cluster = FakeCluster(vnets=[])
    soa, asked = Soa("nxdomain"), []

    def resolver(name):
        asked.append(name)
        return []

    def go(stop_after):
        installer = FakeInstaller(repo, cluster)
        out = io.StringIO()
        code = ca.run_apply(manifest_with(repo, EXPOSE), "cluster.dev.env", "json", 2, out=out, runner=FakeRunner(facts=facts_doc()),
                            state_dir=repo / ".apply-state", repo_root=repo, probe=lambda *_a, **_k: {}, proxmox=cluster, today=TODAY,
                            install_missing=True, installer=installer, route_probe=lambda _e, _v: (True, "ok"),
                            workstation=workstation_for(repo, sudo=False, desk=Desk(nm="denied", helper="missing")),
                            environ={"PATH": "/usr/bin"}, resolve_probe=resolver, soa_probe=soa, stop_after=stop_after)
        return code, result_of(out.getvalue())

    code, doc = go("SVC-08")
    assert code == 0 and doc["outcome"] == "stopped_after_install" and soa.calls == [] and asked == []
    code, doc = go(None)
    assert code == 2 and doc["errors"][0]["code"] == "workstation_dns_not_routed" and soa.calls == ["platform.example.test"]
