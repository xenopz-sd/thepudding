"""The workstation DNS lines of the SVC-10 completion banner, and the drop-in names of earlier releases (spec workstation-networking).

Since workstation-networking a platform's DNS on the workstation goes through the local forwarder (dnsmasq on ``127.0.0.153``):
``workstation_network.py`` writes this platform's own ``/etc/thepudding/dnsmasq.d/thepudding-<N>.conf`` and
``/etc/systemd/resolved.conf.d/thepudding-<N>.conf`` through the root-owned helper (``apply --install-missing`` does it after SVC-10).
The global drop-in this module wrote before (MR !264) is gone: two platforms' global servers share one list, so the wrong one answered.
An earlier release's own file (``platform-dns.conf`` for index 0, ``platform-dns-<N>.conf``) is reported by ``workstation_network``
with its removal command when it routes this platform's domain.

**Internal.** A library and the SVC-10 role's helper, not a user command. Its command line has one caller, the
``svc10_handoff`` role, which runs it with ``--banner`` and reads the banner lines as JSON (without ``--banner`` it prints the
by-hand command, ``BY_HAND``); it is not a stable interface and may change with the role. Users set up the workstation DNS with
``workstation_network.py apply`` (run by ``consumer_apply.py apply --install-missing``). The internal command line::

    workstation_dns.py --domain <platform-domain> --server 10.<N>.20.25 --platform-index N [--banner]

No secret is read or printed.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

DROP_IN_DIR = "/etc/systemd/resolved.conf.d"
_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
BY_HAND = "~/venv/devinfra/bin/python scripts/installer/workstation_network.py apply --cluster-env <file>"
SETUP = "sudo python3 scripts/installer/workstation_setup.py install"


def drop_in_path(platform_index: int, directory: str = DROP_IN_DIR) -> str:
    """The drop-in name an earlier release wrote (MR !264): reported for removal, never written any more."""
    return f"{directory}/platform-dns.conf" if platform_index == 0 else f"{directory}/platform-dns-{platform_index}.conf"


def files(platform_index: int) -> list[str]:
    """This platform's two files through the local forwarder (``thepudding-<N>.conf`` for every N, owner decision 5)."""
    return [f"/etc/thepudding/dnsmasq.d/thepudding-{platform_index}.conf", f"{DROP_IN_DIR}/thepudding-{platform_index}.conf"]


def _check(domain: str, server: str, platform_index: int) -> None:
    if not 0 <= platform_index <= 255:
        raise ValueError(f"platform index {platform_index} is not 0 to 255")
    if not _DOMAIN.match(domain):
        raise ValueError(f"{domain!r} is not a platform domain")
    if server != f"10.{platform_index}.20.25":
        raise ValueError(f"{server} is not platform {platform_index}'s DNS server (10.{platform_index}.20.25)")


def banner(domain: str, server: str, platform_index: int) -> list[str]:
    """The workstation lines of the SVC-10 completion banner."""
    _check(domain, server, platform_index)
    forward, resolve = files(platform_index)
    return [
        f"Point your workstation at it for {domain} only (once per platform):",
        "  Linux (systemd-resolved): apply --install-missing does it through the local forwarder on 127.0.0.153, with this",
        f"  platform's own files {forward} and {resolve} (never another platform's).",
        f"  By hand: {BY_HAND}",
        f"  The first time on a workstation it needs the one-time setup: {SETUP}",
        "  macOS:",
        "    sudo mkdir -p /etc/resolver",
        f"    echo 'nameserver {server}' | sudo tee /etc/resolver/{domain}",
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 epilog=("Internal: for the svc10_handoff role only, not a user command and not a stable interface. "
                                         "Set up the workstation DNS with workstation_network.py apply (run by apply --install-missing)."))
    ap.add_argument("--domain", required=True)
    ap.add_argument("--server", required=True, help="the platform's DNS server, 10.<N>.20.25")
    ap.add_argument("--platform-index", type=int, required=True)
    ap.add_argument("--banner", action="store_true", help="print the banner lines as JSON instead of the by-hand command")
    a = ap.parse_args(argv)
    try:
        lines = banner(a.domain, a.server, a.platform_index)
    except ValueError as exc:
        print(f"workstation_dns_invalid: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(lines) if a.banner else BY_HAND)
    return 0


if __name__ == "__main__":
    sys.exit(main())
