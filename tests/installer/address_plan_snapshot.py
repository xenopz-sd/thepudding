"""What the Python side of the address plan produces today, as one JSON-able document (platform-address-plan, phase 1b).

``snapshot()`` uses only the call signatures that existed before the platform index, so the same function produced the N = 0 golden on ``main``
(``fixtures/address-plan/python-n0.json``) and must keep producing it after the change (R3). Run as a script to regenerate the golden:

    ~/venv/devinfra/bin/python tests/installer/address_plan_snapshot.py > tests/installer/fixtures/address-plan/python-n0.json

Offline: fakes for every network and process call.
"""
from __future__ import annotations
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for extra in (REPO / "scripts" / "installer", REPO / "infra" / "platform-foundation" / "scripts", HERE):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

VLANS = (10, 20, 30, 99, 100, 101, 127, 128, 200, 254)
INDEXES = (0, 1, 9, 100, 244)


def _derivation() -> dict:
    from netfoundation import derivation as d
    out = {}
    for vlan in VLANS:
        out[str(vlan)] = {"subnet": d.subnet_cidr(vlan, platform_index=0), "gateway": d.gateway_ip(vlan, platform_index=0),
                          "hosts": {str(i): d.host_ip(vlan, i, platform_index=0) for i in INDEXES}}
    return out


def _consumer_derivation() -> dict:
    import consumer_derivation as cd
    return {f"{v}/{i}": cd.consumer_db_host_ip(v, i, platform_index=0) for v, i in ((100, 0), (100, 1), (254, 1), (20, 5))}


def _route_check() -> dict:
    import route_check as rc
    lan = "192.0.2.7"
    cases = {
        "via_host": [{"dst": "x", "gateway": lan, "dev": "eth0"}],
        "via_other": [{"dst": "x", "gateway": "192.0.2.99", "dev": "eth0"}],
        "direct": [{"dst": "x", "dev": "wg0"}],
        "none": [],
    }
    out = {"gateway": {str(v): rc.gateway_address(v, platform_index=0) for v in (20, 100, 254)}}
    for vlan in (20, 140):
        for name, route in cases.items():
            out[f"evaluate/{vlan}/{name}"] = list(rc.evaluate(route, vlan, lan, platform_index=0))
    out["evaluate/20/local"] = list(rc.evaluate([{"dst": "x", "dev": "p20", "prefsrc": rc.gateway_address(20, platform_index=0)}], 20, lan, platform_index=0))
    return out


def _install_remedies() -> dict:
    import consumer_install as ci
    import test_local_mode_install as t
    import test_local_mode_registration as reg
    out = {"PLATFORM_RANGE": ci.platform_range(0)}  # key kept: the golden is unchanged (the constant is gone, AC-11 fix MR)
    for name, message in (("overlap", "VLAN 20: traffic goes via 10.8.0.1 on tun0. Another route overlaps the range"),
                          ("missing", "no route to the gateway")):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path.cwd()
            root = _repo(Path(tmp))
            cluster = reg.FakeCluster()
            code, doc, _ = t.apply(root, t.manifest_with(root), cluster, t.FakeInstaller(root, cluster), sudo=False,
                                   route=lambda _e, v, m=message: (False, m.replace("VLAN 20", f"VLAN {v}")))
            # The route itself is workstation.route.manual since workstation-networking (the remedy is the one-time setup).
            out[name] = {"exit": code, "code": doc["errors"][0]["code"], "command": doc["workstation"]["route"]["manual"],
                         "description": doc["errors"][0]["remedy"]["description"]}
            import os
            os.chdir(cwd)
    return out


def _repo(tmp: Path) -> Path:
    """The fixture repository of test_local_mode_registration.repo, built outside pytest."""
    import os
    import shutil
    import consumer_local as cl
    import test_local_mode_registration as reg
    root = tmp / "repo"
    tracked = subprocess.run(["git", "ls-files", "--", cl.TEMPLATE], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    for rel in tracked + [cl.REGISTRY, cl.LEDGER, "infra/platform-foundation/consumer-policy.yaml"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, root / rel)
    (root / "cluster.dev.env").write_text(reg.ENV_TEXT, encoding="utf-8")
    os.chdir(root)
    return root


def _endpoints() -> dict:
    import consumer_handoff_facts as chf
    seen = []

    class Conn:
        def close(self):
            pass

    def connect(target, timeout):
        seen.append(list(target))
        return Conn()
    probes = chf.probe_platform("dev", True, connect=connect, platform_index=0)
    view = chf.platform_view("lab.example.test", "dev", probes, True, platform_index=0)
    return {"probe_targets": seen, "platform_view": view}


def _zitadel_app_user() -> dict:
    import zitadel_app_user as zau
    calls = []

    class Done:
        returncode, stdout, stderr = 0, "value\n", ""

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return Done()
    real = zau.subprocess.run
    zau.subprocess.run = fake_run
    try:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "cluster.env"
            env_file.write_text("OPENBAO_ADMIN_TOKEN=SENTINEL-not-shown\n", encoding="utf-8")
            zau.bao_field(env_file, "secret/x", "f")
            zau.create_user("notes", env_file, "demo", "SENTINEL-pw", "lab.example.test", repo=Path(tmp))
            primary = zau.openbao_primary(env_file)
    finally:
        zau.subprocess.run = real
    ssh_target = next(a for a in calls[0] if a.startswith("root@"))
    playbook = [a for a in calls[1] if "zup_openbao_addr=" in a]
    return {"OPENBAO_PRIMARY": primary, "ssh_target": ssh_target, "playbook_addr": playbook}  # an env file without PLATFORM_INDEX


def _cluster_env() -> dict:
    import cluster_env
    env = cluster_env.parse_env((REPO / "cluster.env.example").read_text(encoding="utf-8"))
    resolved, missing, conflicts = cluster_env.resolve(env)
    return {"resolved_keys": sorted(resolved), "missing": sorted(missing), "conflicts": conflicts}


def snapshot() -> dict:
    return {"derivation": _derivation(), "consumer_derivation": _consumer_derivation(), "route_check": _route_check(),
            "install_remedies": _install_remedies(), "endpoints": _endpoints(), "zitadel_app_user": _zitadel_app_user(),
            "cluster_env": _cluster_env()}


if __name__ == "__main__":
    print(json.dumps(snapshot(), indent=2, sort_keys=True))
