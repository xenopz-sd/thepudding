#!/usr/bin/python3 -I
"""The root-owned workstation helper (spec workstation-networking R6, owner decision 2026-12-14).

Installed once by ``workstation_setup.py install`` as ``/usr/local/libexec/thepudding/workstation-helper`` (root:root 0755, in a
root-owned directory), with one sudoers rule for exactly that path. ``workstation_network.py`` runs it as
``sudo -n <helper> <command> <args>``; after the setup, routes (and DNS, phase 2) need no password.

Every argument is validated before anything changes; a refused argument exits 2 and changes nothing. The helper builds every route
and path itself from the validated index: no argument can name a directory, a file or a route of its own choosing.

Commands:
  check                            print the helper's identity (the sha256 of this file)
  route-add <N> <next-hop> [<vlan>]   ip route replace 10.<N>.0.0/16 (or 10.<N>.<vlan>.0/24) via <next-hop>
  route-del <N> <next-hop> [<vlan>]   ip route del the same route
  dns-forward <N> <domain> <address>  write /etc/thepudding/dnsmasq.d/thepudding-<N>.conf (server=/<domain>/<address>), restart
                                      the forwarder's own unit thepudding-dns.service (never the distribution's dnsmasq)
  dns-resolve <N> <domain>            write /etc/systemd/resolved.conf.d/thepudding-<N>.conf (DNS=127.0.0.153, Domains=~<domain>),
                                      reload systemd-resolved
  dns-remove <N>                      remove both files, reload both

This file is self-contained on purpose: the Python standard library only, run isolated (``python3 -I``), so nothing the user can
write (the clone, ``PYTHONPATH``, the user site) is ever imported by root.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Sequence

NAME = "thepudding-workstation-helper"
INSTALL_PATH = "/usr/local/libexec/thepudding/workstation-helper"
_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
_INDEX = re.compile(r"(0|[1-9][0-9]{0,2})")
_VLAN = re.compile(r"[1-9][0-9]{0,2}")
#: A lowercase LDH domain of at least two labels: no slash, no dot-dot, no newline, no leading or trailing hyphen.
_DOMAIN = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
FORWARDER = "127.0.0.153"
DNSMASQ_DIR = "etc/thepudding/dnsmasq.d"
FORWARDER_UNIT = "thepudding-dns"
RESOLVED_DIR = "etc/systemd/resolved.conf.d"
_IPV4 = re.compile(r"(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])){3}")

Run = Callable[[Sequence[str]], "tuple[int, str]"]


class Refused(Exception):
    """An argument failed validation; nothing was changed."""


def default_run(argv: Sequence[str]) -> tuple[int, str]:
    try:
        out = subprocess.run(list(argv), capture_output=True, text=True, timeout=60, check=False,  # noqa: S603
                             env={"PATH": _PATH, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 124, str(exc)
    return out.returncode, (out.stdout or "") + (out.stderr or "")


def identity(path: str | os.PathLike = __file__) -> str:
    """``thepudding-workstation-helper sha256=<hex of this file>``: the module compares it with the clone's copy."""
    return f"{NAME} sha256={hashlib.sha256(Path(path).read_bytes()).hexdigest()}"


def index(value: str) -> int:
    if not _INDEX.fullmatch(value) or int(value) > 255:
        raise Refused(f"the platform index must be a decimal 0 to 255, not {value!r}")
    return int(value)


def vlan(value: str) -> int:
    if not _VLAN.fullmatch(value) or not 1 <= int(value) <= 254:
        raise Refused(f"the VLAN must be 1 to 254, not {value!r}")
    return int(value)


def next_hop(value: str, n: int, run: Run) -> str:
    """A unicast IPv4 address on a directly connected network (``ip -j route get`` names no gateway), outside ``10.<N>.0.0/16``."""
    if not _IPV4.fullmatch(value):
        raise Refused(f"the next hop must be an IPv4 address, not {value!r}")
    address = ipaddress.IPv4Address(value)
    if (address.is_loopback or address.is_multicast or address.is_link_local or address.is_unspecified or address.is_reserved
            or address == ipaddress.IPv4Address("255.255.255.255")):
        raise Refused(f"the next hop {value} is not a unicast host address")
    if address in ipaddress.IPv4Network(f"10.{n}.0.0/16"):
        raise Refused(f"the next hop {value} lies inside the platform's own block 10.{n}.0.0/16")
    rc, out = run(["ip", "-j", "route", "get", value])
    try:
        routes = json.loads(out) if rc == 0 else []
    except ValueError:
        routes = []
    if not routes or any("gateway" in r or r.get("type") not in (None, "unicast") for r in routes):
        raise Refused(f"the next hop {value} is not on a directly connected network of this workstation")
    return value


def domain(value: str) -> str:
    if not _DOMAIN.fullmatch(value):
        raise Refused(f"the domain must be lowercase letters, digits and hyphens in dot-separated labels, not {value!r}")
    return value


def dns_address(value: str, n: int) -> str:
    if value != f"10.{n}.20.25":
        raise Refused(f"the DNS address of platform {n} is 10.{n}.20.25, not {value!r}")
    return value


def marker(name: str, n: int) -> str:
    return f"# thepudding DNS {name} (10.{n}.0.0/16)"


def _write(path: Path, text: str) -> None:
    """Atomic, mode 0644, in a directory that must exist (the setup creates the forwarder's)."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _reload(unit: str, run: Run) -> int:
    """systemd-resolved reloads; the forwarder restarts (dnsmasq's SIGHUP does not read a conf-dir's server= lines again)."""
    verb = "restart" if unit == FORWARDER_UNIT else "reload-or-restart"
    rc, out = run(["systemctl", verb, f"{unit}.service"])
    if rc != 0:
        print(f"{NAME}: systemctl {verb} {unit} failed (exit {rc}): {out.strip()[:200]}", file=sys.stderr)
        return 1
    return 0


def _dns_command(command: str, args: Sequence[str], root: Path, run: Run) -> int:
    want = {"dns-forward": 3, "dns-resolve": 2, "dns-remove": 1}[command]
    if len(args) != want:
        raise Refused(f"{command} takes {want} argument(s)")
    n = index(args[0])
    forward, resolve = root / DNSMASQ_DIR / f"thepudding-{n}.conf", root / RESOLVED_DIR / f"thepudding-{n}.conf"
    if command == "dns-forward":
        name, address = domain(args[1]), dns_address(args[2], n)
        if not forward.parent.is_dir():
            print(f"{NAME}: {forward.parent} does not exist: the forwarder is not set up (run workstation_setup.py install).",
                  file=sys.stderr)
            return 1
        _write(forward, f"{marker(name, n)}\nserver=/{name}/{address}\n")
        print(f"wrote {forward}")
        return _reload(FORWARDER_UNIT, run)
    if command == "dns-resolve":
        name = domain(args[1])
        resolve.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        _write(resolve, f"{marker(name, n)}\n[Resolve]\nDNS={FORWARDER}\nDomains=~{name}\n")
        print(f"wrote {resolve}")
        return _reload("systemd-resolved", run)
    for path in (resolve, forward):
        try:
            path.unlink()
            print(f"removed {path}")
        except FileNotFoundError:
            pass
    failed = _reload("systemd-resolved", run)
    return _reload(FORWARDER_UNIT, run) or failed


def _route(n: int, hop: str, vlan_id: int | None) -> list[str]:
    target = f"10.{n}.{vlan_id}.0/24" if vlan_id is not None else f"10.{n}.0.0/16"
    return [target, "via", hop]


def _route_command(verb: str, args: Sequence[str], run: Run) -> int:
    if len(args) not in (2, 3):
        raise Refused(f"route-{verb} takes <N> <next-hop> [<vlan>]")
    n = index(args[0])
    hop = next_hop(args[1], n, run)
    vlan_id = vlan(args[2]) if len(args) == 3 else None
    rc, out = run(["ip", "route", "replace" if verb == "add" else "del", *_route(n, hop, vlan_id)])
    if rc != 0 and not (verb == "del" and "No such process" in out):  # deleting a route that is gone already is done
        print(f"{NAME}: ip route failed (exit {rc}): {out.strip()[:200]}", file=sys.stderr)
        return 1
    print(f"route-{verb} {' '.join(_route(n, hop, vlan_id))}")
    return 0


def main(argv: Sequence[str], *, root: Path = Path("/"), run: Run = default_run) -> int:
    """Run one command. ``root`` and ``run`` exist for the tests only: the installed script calls ``main(sys.argv[1:])``."""
    args = list(argv)
    try:
        if not args or any(a.startswith("-") for a in args):
            raise Refused("usage: check | route-add|route-del <N> <next-hop> [<vlan>] | dns-forward <N> <domain> <address> | "
                          "dns-resolve <N> <domain> | dns-remove <N> (no options)")
        command, rest = args[0], args[1:]
        if command == "check":
            if rest:
                raise Refused("check takes no argument")
            print(identity())
            return 0
        if command in ("route-add", "route-del"):
            return _route_command(command.split("-")[1], rest, run)
        if command in ("dns-forward", "dns-resolve", "dns-remove"):
            return _dns_command(command, rest, root, run)
        raise Refused(f"unknown command {command!r}")
    except Refused as exc:
        print(f"{NAME}: refused: {exc}. Nothing was changed.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
