#!/usr/bin/env python3
"""Who answers for the platform domain on this workstation: the SOA of ``PLATFORM_DOMAIN`` through the normal resolver
(spec fix-dns-external-routing-check).

With ``PLATFORM_DNS_MODE=external`` the platform domain must be routed to the platform DNS (SVC-10) outside thepudding: by the VPN
client's DNS setting, a systemd-resolved routing domain or a Windows NRPT rule. Then the resolver returns the platform zone's own SOA
(owner = the domain). When it is not routed, the public DNS answers: NXDOMAIN, or the SOA of a parent zone (in the authority section
of a NODATA or NXDOMAIN answer). A resolver does not ask a second server after a negative answer, so that answer is final.

The query goes to the first ``nameserver`` of ``/etc/resolv.conf`` (the workstation's normal resolver: on systemd-resolved the stub
that applies routing domains, on WSL2 the resolver Windows hands to WSL), with recursion desired, over UDP. Standard library only;
read-only. A verdict that cannot be decided (no nameserver, a timeout, SERVFAIL, a malformed answer) is ``unknown``: the check after
SVC-10 (``workstation_dns_unresolved``) still covers it.
"""
from __future__ import annotations

import os
import socket
import struct
from pathlib import Path
from typing import Any, Callable

__all__ = ["build_query", "parse", "relation", "verdict", "nameservers", "query", "check"]

QTYPE_SOA = 6
RCODE_NXDOMAIN = 3
# transport(server, packet, timeout) -> response bytes
Transport = Callable[[str, bytes, float], bytes]


def _norm(name: str) -> str:
    return name.strip().rstrip(".").lower()


def build_query(name: str, qid: int) -> bytes:
    """A standard query (RD set) for the SOA of ``name``."""
    header = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    labels = b"".join(bytes([len(part)]) + part.encode("ascii") for part in _norm(name).split(".") if part)
    return header + labels + b"\x00" + struct.pack(">HH", QTYPE_SOA, 1)


def _name(data: bytes, at: int) -> tuple[str, int]:
    """A (possibly compressed) domain name at ``at``: ``(name, the offset after it in the record)``."""
    labels: list[str] = []
    end = None
    for _ in range(128):  # bounds a pointer loop
        if at >= len(data):
            raise ValueError("name runs past the packet")
        length = data[at]
        if length & 0xC0 == 0xC0:
            if at + 1 >= len(data):
                raise ValueError("truncated pointer")
            end = at + 2 if end is None else end
            at = ((length & 0x3F) << 8) | data[at + 1]
            continue
        if length == 0:
            return ".".join(labels), (at + 1 if end is None else end)
        labels.append(data[at + 1:at + 1 + length].decode("ascii", "replace"))
        at += 1 + length
    raise ValueError("name compression loop")


def parse(data: bytes, qid: int | None = None) -> dict[str, Any]:
    """``{"rcode", "soa_owners"}`` of a response: the owner names of every SOA record in the answer and authority sections."""
    if len(data) < 12:
        raise ValueError("short packet")
    rid, flags, qd, an, ns, _ar = struct.unpack(">HHHHHH", data[:12])
    if qid is not None and rid != qid:
        raise ValueError("answer to another query")
    if not flags & 0x8000:
        raise ValueError("not a response")
    at = 12
    for _ in range(qd):
        _, at = _name(data, at)
        at += 4
    owners: list[str] = []
    for _ in range(an + ns):
        owner, at = _name(data, at)
        if at + 10 > len(data):
            raise ValueError("truncated record")
        rtype, _cls, _ttl, length = struct.unpack(">HHIH", data[at:at + 10])
        at += 10 + length
        if rtype == QTYPE_SOA:
            owners.append(_norm(owner))
    return {"rcode": flags & 0x000F, "soa_owners": owners}


def relation(domain: str, owner: str) -> str:
    """``self`` (the domain's own zone), ``parent`` (a zone above it, the root included) or ``other``."""
    domain, owner = _norm(domain), _norm(owner)
    if owner == domain:
        return "self"
    if owner == "" or domain.endswith("." + owner):
        return "parent"
    return "other"


def verdict(domain: str, rcode: int, owners: list[str]) -> dict[str, Any]:
    """``state``: ``routed`` (the domain's own SOA), ``nxdomain``, ``public`` (a parent zone's SOA), or ``unknown``."""
    if rcode == RCODE_NXDOMAIN:
        return {"state": "nxdomain", "owner": next((o for o in owners if relation(domain, o) == "parent"), None), "reason": "NXDOMAIN"}
    if rcode != 0:
        return {"state": "unknown", "owner": None, "reason": f"rcode {rcode}"}
    if any(relation(domain, o) == "self" for o in owners):
        return {"state": "routed", "owner": _norm(domain), "reason": f"SOA of {_norm(domain)}"}
    parent = next((o for o in owners if relation(domain, o) == "parent"), None)
    if parent is not None:
        return {"state": "public", "owner": parent, "reason": f"SOA of the parent zone {parent or '.'}"}
    return {"state": "unknown", "owner": None, "reason": "no SOA in the answer"}


def nameservers(resolv_conf: Path = Path("/etc/resolv.conf")) -> list[str]:
    """The ``nameserver`` addresses of ``resolv.conf``, in order. ``[]`` when the file cannot be read."""
    try:
        lines = resolv_conf.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        parts = line.split("#", 1)[0].split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            out.append(parts[1].split("%", 1)[0])
    return out


def udp_transport(server: str, packet: bytes, timeout: float) -> bytes:
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(packet, (server, 53))
        return sock.recv(4096)


def query(server: str, name: str, *, timeout: float = 3.0, transport: Transport | None = None) -> dict[str, Any]:
    qid = int.from_bytes(os.urandom(2), "big")
    return parse((transport or udp_transport)(server, build_query(name, qid), timeout), qid)


def check(domain: str, *, resolv_conf: Path = Path("/etc/resolv.conf"), transport: Transport | None = None,
          timeout: float = 3.0) -> dict[str, Any]:
    """The verdict for ``domain`` from the workstation's normal resolver, with ``server`` (the nameserver asked). Never raises."""
    servers = nameservers(resolv_conf)
    if not servers:
        return {"state": "unknown", "owner": None, "reason": f"no nameserver in {resolv_conf}", "server": None}
    try:
        answer = query(servers[0], domain, timeout=timeout, transport=transport)
    except (OSError, ValueError) as exc:
        return {"state": "unknown", "owner": None, "reason": f"{type(exc).__name__}: {exc}"[:120], "server": servers[0]}
    return {**verdict(domain, answer["rcode"], answer["soa_owners"]), "server": servers[0]}
