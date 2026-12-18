"""Control-node route check for platform VLANs (WS-C64).

The control node reaches every platform VLAN `10.0.<vlan>.0/24` (NET-00) through a static route via the Proxmox
host, which owns the VLAN gateway `.1` (ADR-0004). Anything else that routes an overlapping range at a better metric
(typically a workstation VPN claiming `10.0.0.0/16`) silently takes the traffic, and installers only fail after long
SSH timeouts. This check runs `ip -j route get 10.0.<vlan>.1` and passes only when the route goes via the Proxmox
host's LAN address, or when the control node IS the Proxmox host (the VLAN gateway address is local).

With ``PLATFORM_ROUTE_MODE=external`` (a route managed outside thepudding, through a VPN or a router) any route to the gateway
passes, whatever its next hop: thepudding does not own that route, and ``apply`` checks that the platform answers once its first
guest is up (``workstation_route_unreachable``). No Proxmox host LAN address is needed then.
CLI (exit 0 = ok, 1 = wrong route, 2 = cannot decide)::

    route_check.py --env-file cluster.env --vlan 20 [--vlan 100]

Recorded shapes: tests/fixtures/live-shapes/ip-route-get.json. No secret is read or printed.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cluster_env  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "platform-foundation" / "scripts"))
from netfoundation import derivation  # noqa: E402


def gateway_address(vlan: int, platform_index: int) -> str:
    return derivation.gateway_ip(int(vlan), platform_index)


def overlapping_routes(covering: list[dict], proxmox_lan_ip: str) -> list[dict]:
    """The routes of an `ip -j route show match <gw>` result that genuinely overlap the platform: every covering route except the
    default route and a route through the Proxmox host. Only these can win over the platform's /16, so only these need a /24."""
    return [r for r in covering if r.get("dst") not in (None, "default") and r.get("gateway") != proxmox_lan_ip]


def evaluate(route: list[dict], vlan: int, proxmox_lan_ip: str, platform_index: int,
             covering: list[dict] | None = None) -> tuple[bool, str]:
    """Judge one `ip -j route get` result for the VLAN's gateway address.

    ``covering`` is the `ip -j route show match <gw>` result. With it, a failure names an overlap (and the VLAN's /24) only when a
    route other than the default and the Proxmox host's covers the address; otherwise it asks for the platform's /16. Without it
    (``None``) the message is the one of earlier releases, which always assumed an overlap."""
    gw = gateway_address(vlan, platform_index)
    block = derivation.platform_block(platform_index)
    subnet = derivation.subnet_cidr(int(vlan), platform_index)
    if not route:
        return False, f"no route to {gw} (VLAN {vlan})"
    r = route[0]
    dev, via, src = r.get("dev", "?"), r.get("gateway"), r.get("prefsrc")
    if via == proxmox_lan_ip:
        return True, f"VLAN {vlan}: {gw} via the Proxmox host {via} (dev {dev})"
    if via is None and src == gw:
        return True, f"VLAN {vlan}: control node is the Proxmox host ({gw} is local on {dev})"
    found = f"via {via} on {dev}" if via else f"directly on {dev}"
    if covering is not None:
        overlap = overlapping_routes(covering, proxmox_lan_ip)
        if not overlap:
            return False, (
                f"VLAN {vlan}: traffic to {gw} goes {found}, not via the Proxmox host {proxmox_lan_ip}: this workstation has no "
                f"route for the platform block {block}. Add it: `sudo ip route add {block} via {proxmox_lan_ip}` (WS-C64)."
            )
        names = ", ".join(f"{o['dst']} {'via ' + o['gateway'] + ' ' if o.get('gateway') else ''}on {o.get('dev', '?')}"
                          for o in overlap)
        return False, (
            f"VLAN {vlan}: traffic to {gw} goes {found}, not via the Proxmox host {proxmox_lan_ip}. Another route ({names}) "
            f"overlaps the platform range, so every guest on this VLAN would be unreachable. Disconnect it, or add a more "
            f"specific route that wins over it: `sudo ip route add {subnet} via {proxmox_lan_ip}` (WS-C64)."
        )
    return False, (
        f"VLAN {vlan}: traffic to {gw} goes {found}, not via the Proxmox host {proxmox_lan_ip}. "
        f"Another route (often a VPN claiming {block}) overlaps the platform range, so every guest on this "
        f"VLAN would be unreachable. Disconnect it, or add a more specific route that wins over a /16: "
        f"`sudo ip route add {subnet} via {proxmox_lan_ip}` (WS-C64)."
    )


def proxmox_lan_ip(env: dict[str, str]) -> str | None:
    explicit = (env.get("PROXMOX_HOST_LAN_IP") or "").strip()
    if explicit:
        return explicit
    host = urlparse((env.get("PROXMOX_ENDPOINT") or "").strip()).hostname or ""
    if not host:
        return None
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        try:
            return socket.gethostbyname(host)
        except OSError:
            return None


def route_get(addr: str) -> list[dict]:
    out = subprocess.run(["ip", "-j", "route", "get", addr], capture_output=True, text=True, check=False)
    if out.returncode != 0:
        return []
    return json.loads(out.stdout or "[]")


def route_match(addr: str) -> list[dict]:
    """Every route that covers ``addr`` (`ip -j route show match`), the default route included. ``[]`` when ip fails."""
    out = subprocess.run(["ip", "-j", "route", "show", "match", addr], capture_output=True, text=True, check=False)
    if out.returncode != 0:
        return []
    return json.loads(out.stdout or "[]")


def check(vlan: int, proxmox_lan_ip: str | None, platform_index: int, mode: str = "managed") -> tuple[bool, str]:
    """The live check of one VLAN: the route the kernel picks and the routes that cover the gateway address."""
    gw = gateway_address(vlan, platform_index)
    if mode == "external":
        return evaluate_external(route_get(gw), vlan, platform_index)
    return evaluate(route_get(gw), vlan, proxmox_lan_ip or "", platform_index, covering=route_match(gw))
def evaluate_external(route: list[dict], vlan: int, platform_index: int) -> tuple[bool, str]:
    """PLATFORM_ROUTE_MODE=external: the route is managed outside thepudding, so any route to the gateway passes (the default route
    too: a router may carry the block). Only no route at all fails. Whether the platform answers is apply's TCP check."""
    gw = gateway_address(vlan, platform_index)
    if not route:
        return False, (f"no route to {gw} (VLAN {vlan}). PLATFORM_ROUTE_MODE=external: route {derivation.platform_block(platform_index)} "
                       "through your VPN or router to the Proxmox host.")
    r = route[0]
    via = f"via {r['gateway']}" if r.get("gateway") else f"dev {r.get('dev', '?')}"
    return True, f"VLAN {vlan}: {gw} is routed {via}, outside thepudding (PLATFORM_ROUTE_MODE=external)."


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env-file", required=True)
    ap.add_argument("--vlan", action="append", type=int, default=[])
    a = ap.parse_args(argv)
    env = cluster_env.load_env_file(a.env_file)
    try:
        mode = cluster_env.resolve_route_mode(env)
    except cluster_env.ValidationError as exc:
        print(json.dumps({"ok": False, "messages": [str(exc)]}))
        return 2
    lan = proxmox_lan_ip(env)
    if not lan and mode == "managed":
        print(json.dumps({"ok": False, "messages": ["cannot determine the Proxmox host LAN address: set "
                                                    "PROXMOX_HOST_LAN_IP in the cluster env file"]}))
        return 2
    try:
        index = cluster_env.resolve_platform_index(env)
    except cluster_env.ValidationError as exc:
        print(json.dumps({"ok": False, "messages": [str(exc)]}))
        return 2
    results = [check(v, lan, index, mode) for v in (a.vlan or [20])]
    ok = all(r[0] for r in results)
    print(json.dumps({"ok": ok, "messages": [m for _, m in results]}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_main())
