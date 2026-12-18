#!/usr/bin/env python3
"""The duplicate-gateway check of ``status`` (platform-address-plan R14, R15).

Another platform with the same index on a shared VLAN 20 answers ARP for this platform's gateway ``10.<N>.20.1``. Over root SSH on the
Proxmox host (the cluster env file's host and key, ``BatchMode``), read-only:

* ``ip -j link show``: the host's own MACs (every interface, ``vmbr0v20`` and ``p20`` included: the host answers through them);
* ``arping -c 3 -w 3 -I p20 -s 10.<N>.20.1 10.<N>.20.1``: a few ARP requests on the platform's own VLAN, from the gateway address. Not
  ``-D``: duplicate-address detection sends from 0.0.0.0 and the host's own ``vmbr0v20`` answers it (a false positive in practice).

Replies from the host's own MACs are dropped. No remaining reply is ``none``; any remaining reply is ``found`` with the MAC(s); a missing
``arping``, a missing ``p20``, a failed SSH or no host address is ``unknown``, never ``none``. Nothing is changed on the host.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "platform-foundation" / "scripts"))
from netfoundation import derivation  # noqa: E402

__all__ = ["check", "default_run", "COMMAND_TIMEOUT"]
COMMAND_TIMEOUT = 30
Run = Callable[[Sequence[str]], tuple[int, str]]
_REPLY = re.compile(r"reply from \S+ \[([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\]")


def default_run(argv: Sequence[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(list(argv), capture_output=True, text=True, timeout=COMMAND_TIMEOUT, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return 255, ""
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _ssh(env: Mapping[str, str], remote: str) -> list[str] | None:
    host = (env.get("PROXMOX_HOST_LAN_IP") or "").strip()
    if not host:
        return None
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    key = (env.get("PROXMOX_SSH_PUBLIC_KEY_FILE") or "").strip()
    if key:
        argv += ["-i", str(Path(key).expanduser()).removesuffix(".pub")]
    return argv + [f"root@{host}", remote]


def check(env: Mapping[str, str], platform_index: int, run: Run = default_run) -> dict[str, Any]:
    """``platform.address_plan`` for ``status``: ``index``, ``block``, ``duplicate_gateway`` (``none``, ``found``, ``unknown``), ``macs``
    (the foreign responders) and, when ``unknown``, ``reason``."""
    result: dict[str, Any] = {"index": platform_index, "block": derivation.platform_block(platform_index), "duplicate_gateway": "unknown",
                              "macs": []}
    links = _ssh(env, "ip -j link show")
    if links is None:
        return {**result, "reason": "PROXMOX_HOST_LAN_IP is not set in the cluster env file"}
    rc, out = run(links)
    try:
        own = {str(i.get("address", "")).lower() for i in json.loads(out) if isinstance(i, dict)} if rc == 0 else None
    except ValueError:
        own = None
    if own is None:
        return {**result, "reason": "the host's interfaces could not be read over SSH"}
    gateway = derivation.gateway_ip(20, platform_index)
    rc, out = run(_ssh(env, f"arping -c 3 -w 3 -I p20 -s {gateway} {gateway}"))
    replies = sorted({m.lower() for m in _REPLY.findall(out)})
    if rc not in (0, 1) or (rc == 1 and not re.search(r"Received \d+ response", out)):
        reason = ("arping is not installed on the host (package iputils-arping)" if rc == 127 or "not found" in out
                  else "the host has no p20 interface" if "p20" in out and rc != 255 else "the check could not run over SSH")
        return {**result, "reason": reason}
    foreign = [m for m in replies if m not in own]
    return {**result, "duplicate_gateway": "found" if foreign else "none", "macs": foreign}


if __name__ == "__main__":  # pragma: no cover - a manual probe
    import cluster_env

    env_file = sys.argv[1]
    env = cluster_env.load_env_file(env_file)
    print(json.dumps(check(env, cluster_env.resolve_platform_index(env)), indent=2))
