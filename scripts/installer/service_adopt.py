"""Adopt the platform services of an earlier release: a health check per service, then the completion marker (fix MR !264).

From this release on, a service counts as installed only when its completion marker ``<service>.installed.json`` exists (the last step of
its bootstrap, the ``install_marker`` role). A platform installed by an earlier release (v0.21.0 and before) has the generated inventories
and no marker. Apply adopts such a service when it is healthy: it runs the service's read-only health checks and then writes the marker
itself, without running the bootstrap again. A service that fails a check is **not** adopted and **never** reinstalled automatically: apply
reports it with ``platform_service_unadoptable`` and a remedy.

Three states of a service with file evidence (``consumer_local``):

* installed: the completion marker exists;
* partial: the inventory and the launcher's start marker ``<service>.install-started.json`` exist, the completion marker does not: an
  install this clone started did not finish; ``apply --install-missing`` finishes it (the AC-11 resume);
* legacy: the inventory exists, neither marker does: installed by an earlier release, or by hand; this module decides.

Every check is read-only and bounded. The guests' addresses come from the generated inventory; the domain and the index from the cluster
env file. No secret is read or printed (the OpenBao status needs none).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "platform-foundation" / "scripts"))
import cluster_env  # noqa: E402
import consumer_closure as cc  # noqa: E402
import platform_ssh  # noqa: E402
from netfoundation import derivation  # noqa: E402

__all__ = ["Check", "checks_for", "evaluate", "adopt", "preview", "STARTED_SUFFIX", "started_marker", "write_completion_marker", "default_run"]

#: The launcher's start marker beside a generated inventory, written right before it runs an install.
STARTED_SUFFIX = ".install-started.json"
# run(argv) -> (return code, stdout). Injected by the tests.
Run = Callable[[Sequence[str]], tuple[int, str]]
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
CURL = ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10"]


def default_run(argv: Sequence[str]) -> tuple[int, str]:
    try:
        out = subprocess.run(list(argv), capture_output=True, text=True, timeout=60, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 124, str(exc)
    return out.returncode, out.stdout


def started_marker(evidence_path: str) -> str:
    return evidence_path[: -len(".generated.yml")] + STARTED_SUFFIX


class Check:
    """One read-only health check: ``name``, the argv, and how to judge its output."""

    def __init__(self, name: str, argv: Sequence[str], judge: Callable[[int, str], bool], expect: str):
        self.name, self.argv, self.judge, self.expect = name, list(argv), judge, expect

    def run(self, run: Run) -> dict[str, Any]:
        rc, out = run(self.argv)
        ok = bool(self.judge(rc, out or ""))
        return {"check": self.name, "ok": ok, "expect": self.expect, "got": (out or "").strip()[:120] if not ok else ""}


def _hosts(repo_root: Path, evidence_path: str) -> dict[str, list[str]]:
    """Group name -> the ``ansible_host`` addresses of a generated inventory."""
    data = yaml.safe_load((repo_root / evidence_path).read_text(encoding="utf-8")) or {}
    out: dict[str, list[str]] = {}
    for group, spec in ((data.get("all") or {}).get("children") or {}).items():
        for _name, hostvars in ((spec or {}).get("hosts") or {}).items():
            address = (hostvars or {}).get("ansible_host")
            if address:
                out.setdefault(group, []).append(str(address))
    return out


def _bao_status(container: str) -> str:
    return (f"docker exec -e BAO_ADDR=https://127.0.0.1:8200 -e BAO_SKIP_VERIFY=true {container} bao status -format=json")


def _unsealed(_rc: int, out: str) -> bool:
    try:
        doc = json.loads(out)
    except ValueError:
        return False
    return doc.get("initialized") is True and doc.get("sealed") is False


def _http(codes: set[str]) -> Callable[[int, str], bool]:
    return lambda rc, out: rc == 0 and out.strip() in codes


def checks_for(node: str, repo_root: Path, evidence_path: str, env: Mapping[str, str]) -> list[Check]:
    """The health checks that adopt ``node``. Raises ``KeyError`` for a node without a check (it is not adopted)."""
    index = cluster_env.resolve_platform_index(dict(env))
    domain = cluster_env.resolve_platform_domain(dict(env)) or ""
    hosts = _hosts(repo_root, evidence_path)
    ingress = derivation.host_ip(20, 2, index)  # SVC-09, host index 2 of the VLAN-20 ledger
    ok2xx = {str(c) for c in range(200, 300)}
    if node == "SVC-07":
        return [Check(f"openbao {ip} initialised and unsealed", [*SSH, *platform_ssh.known_hosts_options(ip), f"root@{ip}", _bao_status("openbao-openbao-1")], _unsealed,
                      "initialized true, sealed false") for ip in hosts.get("openbao", [])] + \
               [Check(f"openbao unsealer {ip} initialised and unsealed",
                      [*SSH, *platform_ssh.known_hosts_options(ip), f"root@{ip}", _bao_status("openbao-unsealer-openbao-unsealer-1")], _unsealed,
                      "initialized true, sealed false") for ip in hosts.get("openbao-unsealer", [])]
    if node == "SVC-10":
        return [Check(f"dns {ip} answers for the zone", ["dig", "+short", "+time=3", "+tries=1", f"@{ip}", f"svc10-20-01.{domain}", "A"],
                      lambda rc, out, ip=ip: rc == 0 and ip in out.split(), f"svc10-20-01.{domain} -> {ip}") for ip in hosts.get("dns", [])]
    if node == "SVC-09":
        return [Check(f"traefik {ip} answers https", [*CURL, "-k", f"https://{ip}/"], lambda rc, out: rc == 0 and out.strip() not in ("", "000"),
                      "any HTTP status") for ip in hosts.get("traefik", [])]
    if node == "SVC-06":
        return [Check("zitadel healthy through the ingress",
                      [*CURL, "-k", "--resolve", f"auth.{domain}:443:{ingress}", f"https://auth.{domain}/debug/healthz"], _http({"200"}), "200")]
    if node == "SVC-08":
        ca = repo_root / ".pki" / "platform-root-ca.pem"
        return [Check("platform root CA present and valid", ["openssl", "x509", "-noout", "-checkend", "0", "-in", str(ca)],
                      lambda rc, _out: rc == 0, "a valid certificate")]
    if node == "SVC-03":
        return [Check(f"garage {ip} healthy", [*CURL, f"http://{ip}:3903/health"], _http(ok2xx), "2xx") for ip in hosts.get("garage", [])]
    if node == "SVC-17-18":
        return ([Check(f"prometheus {ip} ready", [*CURL, f"http://{ip}:9090/-/ready"], _http({"200"}), "200") for ip in hosts.get("prometheus", [])]
                + [Check(f"loki {ip} ready", [*CURL, f"http://{ip}:3100/ready"], _http({"200"}), "200") for ip in hosts.get("loki", [])])
    if node == "mailcatcher":
        return [Check(f"mail catcher {ip} answers", [*CURL, f"http://{ip}:8025/"], _http(ok2xx | {"301", "302"}), "2xx or a redirect")
                for ip in hosts.get("mailcatcher", [])]
    raise KeyError(node)


def write_completion_marker(repo_root: Path, node: str, evidence_path: str, platform_index: int, checks: list[dict[str, Any]]) -> str:
    """The same marker the bootstrap's ``install_marker`` role writes, with ``adopted: true`` and the checks that passed."""
    rel = cc.completion_marker(evidence_path)
    doc = {"service": node, "inventory": evidence_path, "platform_index": platform_index,
           "completed_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "adopted": True,
           "checks": [c["check"] for c in checks]}
    path = repo_root / rel
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return rel


def evaluate(node: str, inventory: str, repo_root: Path, env: Mapping[str, str], run: Run) -> dict[str, Any]:
    """The adoption decision for one legacy service, read-only: ``decision`` ``adopt`` (every check passed) or ``unadoptable`` (with
    the ``reason``), and the check results. :func:`adopt` and :func:`preview` both decide here, so the preview is what apply does."""
    entry: dict[str, Any] = {"service": node, "inventory": inventory}
    try:
        checks = checks_for(node, repo_root, inventory, env)
    except KeyError:
        return {**entry, "decision": "unadoptable", "reason": "no health check for this service", "checks": []}
    if not checks:
        return {**entry, "decision": "unadoptable", "reason": "its inventory lists no host", "checks": []}
    results = [c.run(run) for c in checks]
    failed = [r for r in results if not r["ok"]]
    if failed:
        return {**entry, "decision": "unadoptable", "reason": f"{failed[0]['check']}: expected {failed[0]['expect']}", "checks": results}
    return {**entry, "decision": "adopt", "reason": "", "checks": results}


def adopt(graph: Mapping[str, Any], repo_root: Path, env: Mapping[str, str], nodes: Sequence[tuple[str, str]], *,
          run: Run = default_run) -> dict[str, list[dict[str, Any]]]:
    """Adopt each legacy ``(node, inventory path)``. Returns ``{"adopted": [...], "unadoptable": [...]}``; an adopted service gets its
    completion marker, an unadoptable one nothing (it is reported, never reinstalled here)."""
    index = cluster_env.resolve_platform_index(dict(env))
    adopted, unadoptable = [], []
    for node, inventory in nodes:
        decided = evaluate(node, inventory, repo_root, env, run)
        if decided["decision"] != "adopt":
            unadoptable.append({k: decided[k] for k in ("service", "inventory", "reason", "checks")})
            continue
        marker = write_completion_marker(repo_root, node, inventory, index, decided["checks"])
        adopted.append({"service": node, "marker": marker, "checks": [r["check"] for r in decided["checks"]]})
    return {"adopted": adopted, "unadoptable": unadoptable}


def preview(graph: Mapping[str, Any], repo_root: Path, env: Mapping[str, str], *, run: Run = default_run) -> list[dict[str, Any]]:
    """What apply would do with each unfinished service, writing nothing (the adoption preview, before an upgrade).

    * ``adopt``: an earlier release's install that passes every health check; apply writes its completion marker, no bootstrap;
    * ``unadoptable``: an earlier release's install that fails a check (``reason``); apply never reinstalls it;
    * ``reinstall``: an install this clone started and did not finish; ``apply --install-missing`` runs its bootstrap again. Not
      health-checked: its install did not reach its last step.
    """
    import consumer_local as cl  # noqa: PLC0415 (consumer_local imports this module)

    out = [evaluate(node, inventory, repo_root, env, run) for node, inventory in cl.legacy_nodes(graph, repo_root)]
    out += [{"service": node, "inventory": inventory, "decision": "reinstall",
             "reason": "its install started in this clone and did not finish", "checks": []}
            for node, inventory in cl.partial_nodes(graph, repo_root)]
    return out
