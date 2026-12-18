"""Adopting the services of an earlier release (fix MR !264: CITADEL on v0.21.0 has generated inventories and no completion markers).

Apply runs each service's read-only health checks and writes the completion marker without a bootstrap; a service that fails a check is
reported with ``platform_service_unadoptable`` and never reinstalled. An install this clone started (its start marker) is still resumed.
Offline: fake health answers, fake installer.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import service_adopt as sa
from test_local_mode_install import EXPOSE, FakeInstaller, apply, manifest_with
from test_local_mode_registration import FakeCluster, repo  # noqa: F401

#: The v0.21.0 state: the generated inventories (group -> hosts) of every service a manifest with expose needs, no marker at all.
V021 = {
    "svc-07-secrets-manager": {"openbao": {"svc07-20-01": "10.0.20.10"}, "openbao-unsealer": {"svc07-unsealer-20-01": "10.0.20.11"}},
    "svc-10-internal-dns": {"dns": {"svc10-20-01": "10.0.20.25"}},
    "svc-08-internal-pki": {},
    "svc-09-reverse-proxy": {"traefik": {"svc09-20-01": "10.0.20.12"}},
    "svc-06-identity-provider": {"zitadel": {"svc06-20-01": "10.0.20.15"}},
    "svc-03-object-storage": {"garage": {f"svc03-20-0{i}": f"10.0.20.{21 + i}" for i in (1, 2, 3)}},
}


def _v021(root: Path) -> None:
    inv = root / "ansible" / "inventory"
    inv.mkdir(parents=True, exist_ok=True)
    for stem, groups in V021.items():
        doc = {"all": {"children": {g: {"hosts": {h: {"ansible_host": ip, "ansible_user": "root"} for h, ip in hosts.items()}}
                                    for g, hosts in groups.items()}}}
        (inv / f"{stem}.generated.yml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    (root / ".pki").mkdir(exist_ok=True)
    (root / ".pki" / "platform-root-ca.pem").write_text("CERT\n", encoding="utf-8")


class Health:
    """Answers the health checks: everything healthy, except the services named in ``sick``."""

    def __init__(self, sick=()):
        self.sick, self.calls = set(sick), []

    def __call__(self, argv):
        self.calls.append(list(argv))
        text = " ".join(argv)
        bad = any(s in text for s in self.sick)
        if "bao status" in text:
            return 0, json.dumps({"initialized": True, "sealed": bad})
        if argv[0] == "dig":
            return 0, "" if bad else argv[4][1:] + "\n"
        if argv[0] == "openssl":
            return (1 if bad else 0), ""
        if argv[0] == "curl":
            return 0, "000" if bad else "200"
        raise AssertionError(argv)


def _apply(root, health, **kw):
    cluster = FakeCluster()
    installer = FakeInstaller(root, cluster)
    import consumer_apply as ca
    real = ca.run_apply
    def run_apply(*a, **k):
        return real(*a, adopt_run=health, **k)
    ca.run_apply = run_apply
    try:
        code, doc, runner = apply(root, manifest_with(root, EXPOSE), cluster, installer, **kw)
    finally:
        ca.run_apply = real
    return code, doc, runner, installer


def test_an_upgrade_from_v021_runs_zero_bootstraps(repo):  # noqa: F811
    _v021(repo)
    code, doc, runner, installer = _apply(repo, Health())
    assert code == 0 and installer.calls == [], [c["playbook"] for c in installer.calls]
    adopted = {a["service"] for a in doc["adoption"]["adopted"]}
    assert adopted == {"SVC-07", "SVC-10", "SVC-08", "SVC-09", "SVC-06", "SVC-03"} and doc["adoption"]["unadoptable"] == []
    for stem in V021:
        marker = json.loads((repo / "ansible" / "inventory" / f"{stem}.installed.json").read_text(encoding="utf-8"))
        assert marker["adopted"] is True and marker["checks"]
    assert len(runner.calls) == 1 and doc["mutated"] is True
    code, doc, _, installer = _apply(repo, Health())
    assert code == 0 and installer.calls == [] and "adoption" not in doc, "the second run has nothing to adopt"


def test_an_unhealthy_service_is_not_adopted_and_never_reinstalled(repo):  # noqa: F811
    _v021(repo)
    health = Health(sick=["openbao-openbao-1"])
    code, doc, runner, installer = _apply(repo, health)
    err = doc["errors"][0]
    assert code == 8 and err["code"] == "platform_service_unadoptable" and err["context"]["service"] == "SVC-07"
    assert "svc-07-bootstrap.yml" in err["remedy"]["command"] and err["remedy"]["kind"] == "operator"
    assert installer.calls == [] and runner.calls == []
    assert not (repo / "ansible/inventory/svc-07-secrets-manager.installed.json").exists()


def test_an_install_this_clone_started_is_still_resumed(repo):  # noqa: F811  (AC-11: not adopted, finished)
    _v021(repo)
    (repo / "ansible/inventory/svc-07-secrets-manager.install-started.json").write_text("{}\n", encoding="utf-8")
    code, doc, _, installer = _apply(repo, Health())
    assert code == 0 and [c["playbook"] for c in installer.calls][:1] == ["svc-07-bootstrap.yml"]
    assert "SVC-07" not in {a["service"] for a in doc["adoption"]["adopted"]}


def test_the_svc07_checks_read_both_openbao_instances(repo):  # noqa: F811
    _v021(repo)
    env = {"PLATFORM_DOMAIN": "lab.example.test"}
    checks = sa.checks_for("SVC-07", repo, "ansible/inventory/svc-07-secrets-manager.generated.yml", env)
    targets = [next(a for a in c.argv if a.startswith("root@")) for c in checks]
    assert targets == ["root@10.0.20.10", "root@10.0.20.11"] and all("bao status -format=json" in c.argv[-1] for c in checks)
    assert all(not c.judge(0, json.dumps({"initialized": True, "sealed": True})) for c in checks)
