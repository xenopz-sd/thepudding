#!/usr/bin/env python3
"""Discover a Proxmox instance and write a local-mode cluster env file (quick-start-simplification QS-WIZ-01 to 06).

``cluster_env_wizard.py --discover --host <address> --domain <platform-domain> --env-file <file>`` calls :func:`discover`.

* **SSH, not the API.** Everything is read with ``pvesh ... --output-format json`` as ``root`` over SSH: the platform prerequisites
  need root SSH anyway, and the API would need a credential the wizard would have to hold.
* **The root password is used at most once.** When the host does not accept the workstation's key, the password is asked once
  (no echo) and ``ssh-copy-id`` installs the public key. The password reaches ``ssh`` only through ``SSH_ASKPASS`` (an environment
  variable of that child process): never an argv, a file or the env file.
* **The default template.** When no ``debian-12-standard`` template is on the template storage, the newest one is downloaded with
  ``pveam`` (``--no-template-download`` stops instead, with the command).
* **No API token.** The first ``apply --install-missing`` mints it (local mode). Every other key already in the file is kept.

The choosers are pure and tested on the shapes recorded in ``tests/fixtures/live-shapes/proxmox-discover.json``.
"""
from __future__ import annotations
import ipaddress
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "platform-foundation" / "scripts"))

__all__ = ["DiscoverError", "Ssh", "choose_node", "choose_datastore", "choose_template_storage", "choose_template", "newest_default",
           "admin_source_cidr", "choose_ssh_key", "merge_env_text", "discover", "DEFAULT_PACKAGE", "choose_platform_index",
           "resolver_conflict", "PREREQUISITE_CHECK", "missing_prerequisites", "prerequisite_command", "INSTALLABLE", "install_command",
           "refused_repositories", "install_prerequisites_on"]
DEFAULT_PACKAGE = "debian-12-standard"
ENV_MODE = 0o600
Runner = Callable[[Sequence[str], Mapping[str, str] | None], tuple[int, str]]


class DiscoverError(Exception):
    """The wizard cannot continue. ``command`` is what the user can run instead, when there is one; ``code`` the error code of the
    wizard's JSON failure document (``discover_failed`` unless a step names its own); ``context`` string details (no secret)."""

    def __init__(self, message: str, command: str = "", code: str = "discover_failed", context: Mapping[str, str] | None = None):
        super().__init__(message)
        self.command, self.code, self.context = command, code, dict(context or {})


def subprocess_runner(argv: Sequence[str], env: Mapping[str, str] | None = None) -> tuple[int, str]:
    """Run ``argv`` (stdin closed) and return ``(exit status, stdout)``. A run over 900 s is ``(124, ...)``, never an exception."""
    try:
        proc = subprocess.run(list(argv), capture_output=True, text=True, check=False, env=None if env is None else dict(env),  # noqa: S603
                              stdin=subprocess.DEVNULL, timeout=900)
    except subprocess.TimeoutExpired as exc:
        return 124, f"timed out after {exc.timeout:.0f} s"
    return proc.returncode, proc.stdout


class Ssh:
    """Root SSH to the host with the user's key. ``options`` are extra ``-o`` options (for example an agent to bypass)."""

    def __init__(self, host: str, key_file: str, options: Sequence[str] = (), runner: Runner = subprocess_runner):
        self.host, self.key, self.options, self.runner = host, key_file, list(options), runner

    def base(self, batch: bool = True) -> list[str]:
        argv = ["ssh", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new"]
        argv += ["-o", "BatchMode=yes"] if batch else []
        private = self.key[:-4] if self.key.endswith(".pub") else self.key
        argv += ["-i", private, "-o", "IdentitiesOnly=yes"]
        for option in self.options:
            argv += ["-o", option]
        return argv + [f"root@{self.host}"]

    def works(self) -> bool:
        return self.runner(self.base() + ["true"], None)[0] == 0

    def json(self, command: str) -> Any:
        rc, out = self.runner(self.base() + [command], None)
        if rc != 0:
            raise DiscoverError(f"`{command}` failed on {self.host} (exit {rc}).")
        try:
            return json.loads(out or "null")
        except ValueError:
            raise DiscoverError(f"`{command}` on {self.host} did not return JSON.") from None

    def run(self, command: str) -> int:
        return self.runner(self.base() + [command], None)[0]

    def copy_id(self, password: str) -> bool:
        """Install the public key with the root password. The password is given to ssh through SSH_ASKPASS only."""
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "askpass"
            helper.write_text('#!/bin/sh\nprintf "%s\\n" "$PUDDING_ASKPASS_VALUE"\n', encoding="utf-8")
            helper.chmod(stat.S_IRWXU)
            env = {**os.environ, "SSH_ASKPASS": str(helper), "SSH_ASKPASS_REQUIRE": "force", "DISPLAY": os.environ.get("DISPLAY", ":0"),
                   "PUDDING_ASKPASS_VALUE": password}
            argv = ["ssh-copy-id", "-i", self.key, "-o", "StrictHostKeyChecking=accept-new"]
            for option in self.options:
                argv += ["-o", option]
            rc, _ = self.runner(argv + [f"root@{self.host}"], env)
        return rc == 0


# --- pure choosers -----------------------------------------------------------------------------------------------------------------


def choose_node(status: list[Mapping[str, Any]], host: str) -> str:
    nodes = [n for n in status if n.get("type") == "node"]
    match = [n for n in nodes if n.get("ip") == host] or [n for n in nodes if n.get("local")] or nodes
    if not match:
        raise DiscoverError("The host reports no Proxmox node.")
    return str(match[0]["name"])


def _usable(storage: list[Mapping[str, Any]], content: str) -> list[Mapping[str, Any]]:
    return [s for s in storage if content in str(s.get("content", "")).split(",") and s.get("active", 1) and s.get("enabled", 1)]


def choose_datastore(storage: list[Mapping[str, Any]]) -> str:
    usable = _usable(storage, "rootdir")
    for preferred in ("local-zfs", "local-lvm"):
        if any(s["storage"] == preferred for s in usable):
            return preferred
    if not usable:
        raise DiscoverError("No storage on the node holds container disks (content `rootdir`).")
    return str(max(usable, key=lambda s: s.get("avail", 0))["storage"])


def choose_template_storage(storage: list[Mapping[str, Any]]) -> str:
    usable = _usable(storage, "vztmpl")
    if any(s["storage"] == "local" for s in usable):
        return "local"
    if not usable:
        raise DiscoverError("No storage on the node holds container templates (content `vztmpl`).")
    return str(usable[0]["storage"])


def _version(name: str) -> tuple[int, ...]:
    found = re.search(rf"{DEFAULT_PACKAGE}_([0-9.]+)-([0-9]+)", name)
    return tuple(int(p) for p in (found.group(1).split(".") + [found.group(2)])) if found else ()


def choose_template(content: list[Mapping[str, Any]]) -> str | None:
    """The newest ``debian-12-standard`` template already on the storage (its volid), or None."""
    names = [str(c["volid"]) for c in content if DEFAULT_PACKAGE + "_" in str(c.get("volid", ""))]
    return max(names, key=_version) if names else None


def newest_default(aplinfo: list[Mapping[str, Any]]) -> str:
    """The newest ``debian-12-standard`` template the Proxmox repository offers (its file name)."""
    names = [str(a["template"]) for a in aplinfo if a.get("package") == DEFAULT_PACKAGE and a.get("section") == "system"]
    if not names:
        raise DiscoverError(f"The Proxmox template repository offers no {DEFAULT_PACKAGE}; run `pveam update` on the host.")
    return max(names, key=_version)


def admin_source_cidr(route: list[Mapping[str, Any]]) -> str:
    """This workstation's own address toward the host, as a /32 (``ip -j route get``): the least privilege for the management access
    the host gateway allows (a whole LAN would let every machine on it in)."""
    if not route or not route[0].get("prefsrc"):
        raise DiscoverError("This workstation has no route to the host.")
    return str(ipaddress.ip_network(f"{route[0]['prefsrc']}/32"))


def validate_admin_cidr(value: str) -> str:
    """``--admin-source-cidr``: an IPv4 network in CIDR form without host bits, not the whole address space. Returns it normalised."""
    try:
        net = ipaddress.ip_network(value.strip(), strict=True)
    except ValueError:
        net = None
    if net is None or net.version != 4 or net.prefixlen == 0:
        raise DiscoverError("--admin-source-cidr must be an IPv4 network in CIDR form without host bits, for example 192.0.2.7/32 "
                            "(not 0.0.0.0/0).", code="admin_source_cidr_invalid")
    return str(net)


def validate_interface(option: str, value: str) -> str:
    """``--sdn-bridge`` / ``--egress-interface``: a Linux interface name (a letter, then letters, digits, '.', '_' or '-', at most 15)."""
    import cluster_env

    if not cluster_env._IFNAME_RE.match(value):
        raise DiscoverError(f"{option} is not a network interface name (a letter, then letters, digits, '.', '_' or '-', at most 15).",
                            code="interface_name_invalid")
    return value


def check_host_interfaces(links: Any, wanted: Mapping[str, str], host: str) -> None:
    """Stop with ``host_interface_missing`` for every wanted interface (option -> name) that ``ip -j link`` of the host does not list."""
    names = sorted({str(link.get("ifname")) for link in (links if isinstance(links, list) else []) if isinstance(link, Mapping)
                    and link.get("ifname")})
    missing = {opt: name for opt, name in wanted.items() if name not in names}
    if missing:
        listed = ", ".join(f"{opt} {name}" for opt, name in missing.items())
        raise DiscoverError(f"{host} has no network interface {listed}. The host has: {', '.join(names)[:200] or 'none listed'}.",
                            code="host_interface_missing", context={opt: name for opt, name in missing.items()},
                            command=f"ssh root@{host} 'ip -j link'")


def _route_net(route: Mapping[str, Any]) -> ipaddress.IPv4Network | None:
    dst = str(route.get("dst") or "")
    if not dst or dst == "default":
        return None
    try:
        net = ipaddress.ip_network(dst if "/" in dst else f"{dst}/32", strict=False)
    except ValueError:
        return None
    return net if isinstance(net, ipaddress.IPv4Network) else None


def _route_text(route: Mapping[str, Any]) -> str:
    via = f"via {route['gateway']}" if route.get("gateway") else f"dev {route.get('dev', '?')}"
    return f"route {route.get('dst')} {via}"


ARPHRD_ETHER = "1"  # /sys/class/net/<dev>/type of an Ethernet device (a bridge, a NIC, a VLAN); a tunnel (wg, tun) is 65534 or other


def choose_route_mode(route: list[Mapping[str, Any]], host: str, sys_root: Path = Path("/")) -> tuple[str, str]:
    """``managed`` when the Proxmox host is on this workstation's LAN (no router between them, reached over an Ethernet device), so
    apply can add the platform route via it; ``external`` when it is reached through a router or a VPN tunnel, where the route to
    10.<N>.0.0/16 must be managed there (PLATFORM_ROUTE_MODE). Returns the mode and the reason. An unreadable device type: managed."""
    first = route[0] if route and isinstance(route[0], Mapping) else {}
    if first.get("gateway"):
        return "external", f"the Proxmox host {host} is reached via {first['gateway']}, not on this workstation's LAN"
    dev = str(first.get("dev") or "")
    try:
        kind = (sys_root / "sys" / "class" / "net" / dev / "type").read_text(encoding="utf-8").strip() if dev else ""
    except OSError:
        kind = ""
    if kind and kind != ARPHRD_ETHER:
        return "external", f"the Proxmox host {host} is reached over {dev}, not an Ethernet device (a VPN tunnel)"
    return "managed", f"the Proxmox host {host} is on this workstation's LAN ({dev or 'its route'})"


def _existing_key(text: str, key: str) -> str | None:
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#") and line.split("=", 1)[0].strip() == key:
            return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    return None


def _existing_route_mode(text: str) -> str | None:
    return _existing_key(text, "PLATFORM_ROUTE_MODE")


def default_name_resolves(name: str) -> bool:
    """Whether this workstation's normal resolver (``socket.getaddrinfo``) gives ``name`` an IPv4 address. Read-only."""
    import socket
    try:
        return bool(socket.getaddrinfo(name, None, family=socket.AF_INET, type=socket.SOCK_STREAM))
    except OSError:
        return False


def choose_dns_mode(route_mode: str, domain: str, resolves: Callable[[str], bool] = default_name_resolves) -> tuple[str, str]:
    """PLATFORM_DNS_MODE proposal: ``external`` when the route mode is ``external`` and the platform name ``auth.<domain>`` already
    resolves on this workstation (the domain is already routed to a platform DNS through the VPN or router that carries the route);
    else ``managed``. Returns the mode and the reason."""
    if route_mode != "external":
        return "managed", "the route is managed by thepudding, so is the workstation DNS"
    if resolves(f"auth.{domain}"):
        return "external", f"auth.{domain} already resolves on this workstation (routed outside thepudding)"
    return "managed", f"auth.{domain} does not resolve on this workstation yet"


def choose_platform_index(routes: list[Mapping[str, Any]], host: str) -> tuple[int, str]:
    """The lowest platform index whose block ``10.<N>.0.0/16`` is free on this workstation, and why (platform-address-plan R13).

    An index is taken (owner decision) when a route of the main table lies inside its block (any prefix length, ``/24``s and the
    ``/16`` itself), whatever its gateway, or covers addresses inside it from a wider prefix (the default route excepted) through a
    gateway other than ``host``. The reason names the route that took the lower indexes, or that the chosen block is unrouted."""
    import cluster_env  # noqa: F401 (the range is the parser's)
    from netfoundation import derivation  # noqa: E402

    nets = [(r, n) for r in routes if isinstance(r, Mapping) for n in [_route_net(r)] if n is not None]
    first_reason = ""
    for index in range(derivation.MAX_PLATFORM_INDEX + 1):
        block = ipaddress.ip_network(derivation.platform_block(index))
        taker = next((r for r, n in nets if n.subnet_of(block) or (n.prefixlen < 16 and block.subnet_of(n) and r.get("gateway") != host)), None)
        if taker is None:
            return index, first_reason or f"{block}: no route of this workstation in it"
        first_reason = first_reason or f"{block}: {_route_text(taker)}"
    raise DiscoverError("This workstation has no free platform index: every 10.<N>.0.0/16 is routed. Pass --platform-index.")


def _nameservers_resolver(path: Path) -> list[str]:
    return [line.split()[1] for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip().startswith("nameserver") and len(line.split()) > 1]


def _resolved_entries(path: Path) -> tuple[list[str], list[str]]:
    """The ``DNS=`` addresses and ``Domains=`` of a systemd-resolved file (read-only, ``[Resolve]`` section)."""
    dns, domains, section = [], [], ""
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip() if raw.lstrip().startswith(("#", ";")) else raw.strip()
        if line.startswith("["):
            section = line
        elif section == "[Resolve]" and "=" in line:
            key, value = (p.strip() for p in line.split("=", 1))
            if key == "DNS":
                dns += [v.split("#", 1)[0].rsplit(":", 1)[0] if v.count(":") == 1 else v.split("#", 1)[0] for v in value.split()]
            elif key == "Domains":
                domains += [d.lstrip("~") for d in value.split()]
    return dns, domains


def _overlaps(domain: str, routed: str) -> bool:
    """Whether a routing domain covers ``domain`` or part of it: the same domain, a parent of it, or a subdomain of it."""
    return domain == routed or domain.endswith("." + routed) or routed.endswith("." + domain)


def _forwarded(domain: str, root: Path) -> list[str]:
    """The servers the local forwarder (workstation-networking, ``127.0.0.153``) sends ``domain`` (or part of it) to:
    ``server=/<d>/<ip>`` lines of ``/etc/thepudding/dnsmasq.d/thepudding-*.conf``."""
    out = []
    for path in sorted((root / "etc" / "thepudding" / "dnsmasq.d").glob("thepudding-*.conf")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.strip().split("/")
            if line.startswith("server=/") and len(parts) == 3 and _overlaps(domain, parts[1]):
                out.append(parts[2])
    return out


def resolver_conflict(domain: str, expected: str, root: Path = Path("/")) -> str | None:
    """Why ``domain`` cannot be this platform's, or ``None`` (platform-address-plan R11): the workstation already resolves it through an
    address other than ``expected`` (``/etc/resolver/<domain>``, or a systemd-resolved file whose ``Domains=`` routes it, a parent of it
    or a subdomain of it to another server). A platform's DNS drop-in is recognised by the domain it routes (workstation_dns.py), so a
    domain another platform already routes is refused. A drop-in that names the local forwarder (``127.0.0.153``) is read through the
    forwarder's files: the address that counts is the one the forwarder sends the domain to (workstation-networking). Read-only."""
    resolver = root / "etc" / "resolver" / domain
    candidates: list[tuple[Path, list[str]]] = []
    if resolver.is_file():
        candidates.append((resolver, _nameservers_resolver(resolver)))
    resolved = [root / "etc" / "systemd" / "resolved.conf", *sorted((root / "etc" / "systemd" / "resolved.conf.d").glob("*.conf"))]
    for path in resolved:
        if path.is_file():
            dns, domains = _resolved_entries(path)
            if any(_overlaps(domain, routed) for routed in domains):
                candidates.append((path, dns))
    for path, addresses in candidates:
        addresses = [x for a in addresses for x in (_forwarded(domain, root) if a == "127.0.0.153" else [a])]
        other = [a for a in addresses if a != expected]
        if other:
            return (f"This workstation already resolves {domain} through {', '.join(other)} ({path.relative_to(root)}); this platform's "
                    f"resolver is {expected}. Two platforms reachable from one workstation need different PLATFORM_DOMAINs.")
    return None


#: The host prerequisites (owner decision 2026-12-13): ``sudo`` (the gateway role calls it on the host) and iputils ``arping`` (the
#: duplicate check of ``status``; Debian's other ``arping`` package has another command line). One read-only command over root SSH.
PREREQUISITE_CHECK = ("command -v sudo >/dev/null 2>&1 && echo sudo=ok; "
                      "if arping -V 2>&1 | grep -q iputils; then echo arping=iputils; "
                      "elif command -v arping >/dev/null 2>&1; then echo arping=other; fi")


def missing_prerequisites(out: str) -> list[str]:
    """The Debian packages the host lacks, from the output of :data:`PREREQUISITE_CHECK`."""
    lines = {line.strip() for line in out.splitlines()}
    return [pkg for pkg, ok in (("sudo", "sudo=ok"), ("iputils-arping", "arping=iputils")) if ok not in lines]


def prerequisite_command(host: str, missing: Sequence[str]) -> str:
    """The one command that installs what is missing (``iputils-arping`` replaces Debian's other ``arping`` package)."""
    return f"ssh root@{host} 'apt-get install -y {' '.join(missing)}'"


# --- the install (spec host-prerequisites-auto-install; owner decisions 2026-12-13 and 2026-12-14) ------------------------------

#: The only packages the wizard ever installs. Any other name is refused before SSH.
INSTALLABLE = ("sudo", "iputils-arping")
#: Bounded on the host (coreutils ``timeout``, exit 124) and on the dpkg lock; the SSH runner's own 900 s limit is caught too.
_APT = "DEBIAN_FRONTEND=noninteractive timeout 600 apt-get -o DPkg::Lock::Timeout=120"
#: Read-only: whether Debian's other ``arping`` package is installed (``iputils-arping`` replaces it).
ARPING_STATUS = "dpkg-query -W -f='${Status}' arping 2>/dev/null"
REFRESH_COMMAND = f"{_APT} update 2>&1"
#: A failed install whose output matches is a stale index (R2): the index does not know the package, or names a file the mirror no
#: longer has (a 404 on the fetch). Only these lead to the one refresh and retry.
STALE_INDEX = re.compile(r"Unable to locate package|has no installation candidate|\b404\s+Not Found|Unable to fetch some archives")


def install_command(names: Sequence[str]) -> str:
    """The non-interactive, minimal install of ``names`` (a subset of :data:`INSTALLABLE`): no upgrade, no recommends."""
    names = list(names)
    if not names or any(n not in INSTALLABLE for n in names):
        raise ValueError(f"not an installable prerequisite: {names}")
    return f"{_APT} install -y --no-install-recommends {' '.join(shlex.quote(n) for n in names)} 2>&1"


def refused_repositories(out: str) -> list[str]:
    """The repository URLs a refresh's output shows refused with 401 (R2a): the ``Failed to fetch <url> ... 401`` lines, else each
    ``Err:<n> <url> ...`` line followed by a ``401`` line."""
    fetched = [m.group(1) for m in re.finditer(r"Failed to fetch (\S+)\s+401\b", out)]
    if fetched:
        return list(dict.fromkeys(fetched))
    lines = out.splitlines()
    errs = [re.match(r"Err:\d+\s+(\S+)", line) for i, line in enumerate(lines[:-1]) if re.search(r"^\s*401\b", lines[i + 1])]
    return list(dict.fromkeys(m.group(1) for m in errs if m))


def _tail(out: str, n: int) -> str:
    return "\n".join((out or "").strip().splitlines()[-n:])


def _refresh_warnings(rc: int, out: str) -> list[dict[str, Any]]:
    refused = refused_repositories(out)
    if refused:
        return [{"code": "package_repository_unauthorized",
                 "message": (f"The package index refresh was refused (401) by {', '.join(refused)}: most likely the Proxmox enterprise "
                             "repository without a subscription. The wizard does not change the host's repositories; the install used "
                             "the others."),
                 "context": {"repositories": " ".join(refused)}}]
    if rc != 0:
        return [{"code": "package_index_refresh_failed",
                 "message": f"The package index refresh exited {rc}; the install was retried anyway.",
                 "context": {"exit_status": str(rc), "output": _tail(out, 5)}}]
    return []


def install_prerequisites_on(ssh: "Ssh", host: str, missing: Sequence[str], out, report: dict[str, Any]) -> None:
    """Install ``missing`` over root SSH (R1 to R5): one install, one refresh and retry on a stale index, the check again.

    Fills ``report`` (the ``host_prerequisites`` object) as it goes, so a stop still carries the refresh and its warnings. Raises :class:`DiscoverError` ``host_prerequisites_install_failed`` (with the exit
    status, the install's last 10 lines and today's command) when the install fails or the check still finds a package missing."""
    command = install_command(missing)  # raises before SSH for a name outside the allow-list
    report.update({"missing": list(missing), "action": "not_installed"})
    replaces = "iputils-arping" in missing and ssh.runner(ssh.base() + [ARPING_STATUS], None)[1].strip() == "install ok installed"
    print(f"Installing {', '.join(missing)} on {host}" + (" (replaces Debian's arping)" if replaces else "") + " ...", file=out, flush=True)
    by_hand = prerequisite_command(host, missing)

    def failed(message: str, rc: int, output: str) -> DiscoverError:
        return DiscoverError(message, command=by_hand, code="host_prerequisites_install_failed",
                             context={"exit_status": str(rc), "output": _tail(output, 10)})

    rc, output = ssh.runner(ssh.base() + [command], None)
    if rc != 0 and STALE_INDEX.search(output or ""):
        refresh_rc, refresh_out = ssh.runner(ssh.base() + [REFRESH_COMMAND], None)
        report["refreshed"] = True
        report["warnings"] = _refresh_warnings(refresh_rc, refresh_out or "")
        for warning in report["warnings"]:
            print(f"warning: {warning['message']}", file=out)
        rc, output = ssh.runner(ssh.base() + [command], None)
    if rc != 0:
        raise failed(f"Installing {', '.join(missing)} on {host} failed (exit {rc}). Nothing was written.", rc, output or "")
    rc, check = ssh.runner(ssh.base() + [PREREQUISITE_CHECK], None)
    still = missing_prerequisites(check if rc == 0 else "")
    if still:
        raise failed(f"After the install, {host} still lacks {' and '.join(still)}. Nothing was written.", rc, check or "")
    for name in missing:
        print(f"Installed {name} on {host}.", file=out)
    if replaces:
        print("Replaced Debian's arping with iputils-arping (the platform needs iputils' command line).", file=out)
    report.update({"installed": list(missing), "replaced": ["arping"] if replaces else [], "action": "installed"})


def _existing_index(text: str) -> str | None:
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#") and line.split("=", 1)[0].strip() == "PLATFORM_INDEX":
            return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    return None


def choose_ssh_key(explicit: str | None, ssh_dir: Path) -> str:
    if explicit:
        if not Path(explicit).expanduser().is_file():
            raise DiscoverError(f"The SSH key {explicit} does not exist.")
        return str(Path(explicit).expanduser())
    preferred = ssh_dir / "id_ed25519.pub"
    if preferred.is_file():
        return str(preferred)
    keys = sorted(ssh_dir.glob("*.pub"))
    if len(keys) == 1:
        return str(keys[0])
    if not keys:
        raise DiscoverError("No SSH public key in ~/.ssh.", command="ssh-keygen -t ed25519")
    raise DiscoverError("Several SSH keys in ~/.ssh: choose one with --ssh-key (" + ", ".join(k.name for k in keys) + ").")


def merge_env_text(existing: str, values: Mapping[str, str]) -> str:
    """``existing`` with each key of ``values`` set: a line ``KEY=...`` is replaced in place, a missing key is appended. Every other
    line (comments, the API token, the OpenBao token) is kept as it is."""
    lines, seen = existing.splitlines(), set()
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in values:
            lines[i] = f"{key}={values[key]}"
            seen.add(key)
    added = [f"{k}={v}" for k, v in values.items() if k not in seen]
    if added:
        lines += ([""] if lines and lines[-1].strip() else []) + ["# Written by cluster_env_wizard.py --discover"] + added
    return "\n".join(lines) + "\n"


def _write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent if str(path.parent) else ".")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(tmp, ENV_MODE)
    os.replace(tmp, path)


# --- the wizard ------------------------------------------------------------------------------------------------------------------


def discover(*, host: str, domain: str, env_file: Path, ssh_key: str | None = None, environment: str = "dev", mode: str = "local",
             download: bool = True, ssh_options: Sequence[str] = (), runner: Runner = subprocess_runner,
             ask_password: Callable[[str], str] | None = None, ssh_dir: Path | None = None, out=None,
             platform_index: int | None = None, resolver_root: Path = Path("/"), report: dict | None = None,
             install_prerequisites: bool = True, persistence: Callable[[Mapping[str, str]], dict] | None = None,
             route_mode: str | None = None, sys_root: Path = Path("/"), dns_mode: str | None = None,
             dns_resolves: Callable[[str], bool] = default_name_resolves, admin_cidr: str | None = None,
             sdn_bridge: str | None = None, egress_interface: str | None = None) -> dict[str, str]:
    """Discover, write ``env_file`` (0600) and return the values written. Raises :class:`DiscoverError`.

    The platform index (platform-address-plan R13): ``platform_index`` wins, then a ``PLATFORM_INDEX`` already in ``env_file``, then the
    lowest index this workstation's routes leave free. It is always written, so a re-run keeps it; ``report`` gets ``platform_index``
    and ``platform_index_reason``. A ``domain`` this workstation resolves through another address is refused (R11).
    The route mode (PLATFORM_ROUTE_MODE): ``route_mode`` wins, then one already in ``env_file``, then :func:`choose_route_mode` (the
    Proxmox host on this workstation's LAN: managed; through a router or a VPN tunnel: external). It is always written; ``report``
    gets ``route_mode`` and ``route_mode_reason``.
    The DNS mode (PLATFORM_DNS_MODE): ``dns_mode`` wins, then one already in ``env_file``, then :func:`choose_dns_mode` (external when the
    route mode is external and ``auth.<domain>`` already resolves here). It is always written; ``report`` gets ``dns_mode`` and
    ``dns_mode_reason``.
    Overrides: ``admin_cidr`` (ADMIN_SOURCE_CIDR, a validated IPv4 CIDR), ``sdn_bridge`` (PLATFORM_SDN_BRIDGE) and ``egress_interface``
    (PLATFORM_EGRESS_INTERFACE) replace the discovered or absent values; each interface is checked on the host with ``ip -j link``
    over the discovery SSH session (``host_interface_missing``). ``report`` gets ``admin_source_cidr`` (+ ``_reason``), ``sdn_bridge`` and
    ``egress_interface`` (the given value, else one already in ``env_file``, else ``None``: the platform uses vmbr0).

    The host prerequisites (host-prerequisites-auto-install): missing ones are installed in the root-access step
    (:func:`install_prerequisites_on`) unless ``install_prerequisites`` is false, which stops with ``host_prerequisites_missing`` and
    the command as before; ``report["host_prerequisites"]`` says what was found and done.

    The workstation (workstation-networking R22): ``persistence`` (default ``workstation_network.persistence``, read-only) says whether
    this workstation keeps the platform route over a reboot; when it does not, ``report["warnings"]`` gets
    ``workstation_route_not_persistent`` and a ``warning:`` line is printed."""
    import getpass

    import cluster_env

    out = out or sys.stdout
    ask_password = ask_password or getpass.getpass
    cluster_env.resolve_platform_domain({"PLATFORM_DOMAIN": domain})  # fail early on a bad domain
    if admin_cidr is not None:
        admin_cidr = validate_admin_cidr(admin_cidr)
    wanted_links = {opt: validate_interface(opt, name) for opt, name in (("--sdn-bridge", sdn_bridge), ("--egress-interface", egress_interface))
                    if name is not None}
    if platform_index is not None:
        index = cluster_env.resolve_platform_index({"PLATFORM_INDEX": str(platform_index)})
        index_reason = "--platform-index"
    else:
        kept = _existing_index(env_file.read_text(encoding="utf-8")) if env_file.exists() else None
        if kept is not None:
            index, index_reason = cluster_env.resolve_platform_index({"PLATFORM_INDEX": kept}), f"kept from {env_file}"
        else:
            rc, table = runner(["ip", "-j", "route", "show"], None)
            index, index_reason = choose_platform_index(json.loads(table or "[]") if rc == 0 else [], host)
    from netfoundation import derivation

    conflict = resolver_conflict(domain, derivation.host_ip(20, 15, index), resolver_root)
    if conflict:
        raise DiscoverError(conflict)
    key = choose_ssh_key(ssh_key, ssh_dir or Path.home() / ".ssh")
    ssh = Ssh(host, key, ssh_options, runner)
    if not ssh.works():
        print(f"The host does not accept the key {key} yet. It is installed once with the root password (not stored).", file=out)
        if not ssh.copy_id(ask_password(f"root password of {host}: ")) or not ssh.works():
            raise DiscoverError("The SSH key could not be installed.", command=f"ssh-copy-id -i {key} root@{host}")
    if wanted_links:
        check_host_interfaces(ssh.json("ip -j link"), wanted_links, host)
    # Still the root-access step: the host's prerequisites, before anything is read or written.
    rc, prerequisites = runner(ssh.base() + [PREREQUISITE_CHECK], None)
    missing = missing_prerequisites(prerequisites if rc == 0 else "")
    hp: dict[str, Any] = {"checked": list(INSTALLABLE), "missing": missing, "installed": [], "replaced": [], "refreshed": False,
                          "warnings": [], "action": "none" if not missing else "not_installed"}
    if report is not None:
        report["host_prerequisites"] = hp  # before any stop, so a failure document has it
    if missing and not install_prerequisites:
        raise DiscoverError(f"The Proxmox host lacks {' and '.join(missing)}, which the platform needs on the host (sudo for the "
                            "gateway, iputils-arping for the duplicate check of status). Install it once as root, then run the wizard again.",
                            command=prerequisite_command(host, missing), code="host_prerequisites_missing")
    if missing:
        install_prerequisites_on(ssh, host, missing, out, hp)
    node = choose_node(ssh.json("pvesh get /cluster/status --output-format json"), host)
    storage = ssh.json(f"pvesh get /nodes/{node}/storage --output-format json")
    datastore, template_storage = choose_datastore(storage), choose_template_storage(storage)
    content = ssh.json(f"pvesh get /nodes/{node}/storage/{template_storage}/content --content vztmpl --output-format json")
    template = choose_template(content)
    if template is None:
        name = newest_default(ssh.json(f"pvesh get /nodes/{node}/aplinfo --output-format json"))
        command = f"pveam download {template_storage} {name}"
        if not download:
            raise DiscoverError(f"No {DEFAULT_PACKAGE} template on {template_storage}.", command=f"ssh root@{host} {command}")
        print(f"Downloading the default template {name} to {template_storage} ...", file=out, flush=True)
        if ssh.run(command) != 0:
            raise DiscoverError(f"The template download failed.", command=f"ssh root@{host} {command}")
        template = f"{template_storage}:vztmpl/{name}"
    rc, route = runner(["ip", "-j", "route", "get", host], None)
    route_to_host = json.loads(route or "[]") if rc == 0 else []
    cidr, cidr_reason = (admin_cidr, "--admin-source-cidr") if admin_cidr is not None else (
        admin_source_cidr(route_to_host), "discovered: this workstation's address toward the host")
    if route_mode is not None:
        chosen_mode, mode_reason = cluster_env.resolve_route_mode({"PLATFORM_ROUTE_MODE": route_mode}), "--route-mode"
    else:
        kept_mode = _existing_route_mode(env_file.read_text(encoding="utf-8")) if env_file.exists() else None
        if kept_mode is not None:
            chosen_mode, mode_reason = cluster_env.resolve_route_mode({"PLATFORM_ROUTE_MODE": kept_mode}), f"kept from {env_file}"
        else:
            chosen_mode, mode_reason = choose_route_mode(route_to_host, host, sys_root)
    if dns_mode is not None:
        chosen_dns, dns_reason = cluster_env.resolve_dns_mode({"PLATFORM_DNS_MODE": dns_mode}), "--dns-mode"
    else:
        kept_dns = _existing_key(env_file.read_text(encoding="utf-8"), "PLATFORM_DNS_MODE") if env_file.exists() else None
        if kept_dns is not None:
            chosen_dns, dns_reason = cluster_env.resolve_dns_mode({"PLATFORM_DNS_MODE": kept_dns}), f"kept from {env_file}"
        else:
            chosen_dns, dns_reason = choose_dns_mode(chosen_mode, domain, dns_resolves)
    values = {"PROXMOX_ENDPOINT": f"https://{host}:8006", "PROXMOX_HOST_LAN_IP": host, "PROXMOX_NODE_NAME": node,
              "PROXMOX_DATASTORE_ID": datastore, "PROXMOX_TEMPLATE_STORAGE": template_storage, "PROXMOX_LXC_TEMPLATE": template,
              "PROXMOX_SSH_PUBLIC_KEY_FILE": key, "ADMIN_SOURCE_CIDR": cidr, "PLATFORM_DOMAIN": domain,
              "PLATFORM_ENVIRONMENT": environment, "REGISTRATION_MODE": mode, "PLATFORM_INDEX": str(index),
              "PLATFORM_ROUTE_MODE": chosen_mode, "PLATFORM_DNS_MODE": chosen_dns}
    if sdn_bridge is not None:
        values["PLATFORM_SDN_BRIDGE"] = sdn_bridge
    if egress_interface is not None:
        values["PLATFORM_EGRESS_INTERFACE"] = egress_interface
    cluster_env.resolve_platform_environment(values)
    cluster_env.resolve_registration_mode(values)
    existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    _write(env_file, merge_env_text(existing, values))
    for k, v in values.items():
        print(f"  {k}={v}", file=out)
    print(f"Platform index {index} ({index_reason}).", file=out)
    print(f"Route mode {chosen_mode} ({mode_reason})." + ("" if chosen_mode == "managed" else
          " Route the platform's block 10.<N>.0.0/16 to the Proxmox host through your VPN or router; apply adds no route and checks that "
          "the platform answers once its first guest is up."), file=out)
    print(f"DNS mode {chosen_dns} ({dns_reason})." + ("" if chosen_dns == "managed" else
          " Route the platform domain to the platform DNS through your VPN or router; apply sets up no workstation DNS and checks "
          "that auth.<domain> resolves."), file=out)
    print(f"Wrote {env_file} (mode 0600). No API token yet: the first `apply --install-missing` creates it.", file=out)
    if persistence is None:
        import workstation_network

        persistence = workstation_network.persistence
    kept = persistence(values)
    if not kept["persistent"]:
        print(f"warning: {kept['warning']['message']}", file=out)
    if report is not None:
        report.update({"platform_index": index, "platform_index_reason": index_reason, "route_mode": chosen_mode,
                       "route_mode_reason": mode_reason,
                       "dns_mode": chosen_dns, "dns_mode_reason": dns_reason,
                       "admin_source_cidr": cidr, "admin_source_cidr_reason": cidr_reason,
                       "sdn_bridge": values.get("PLATFORM_SDN_BRIDGE") or _existing_key(existing, "PLATFORM_SDN_BRIDGE"),
                       "egress_interface": values.get("PLATFORM_EGRESS_INTERFACE") or _existing_key(existing, "PLATFORM_EGRESS_INTERFACE"),
                       "workstation": {"route_persistent": kept["persistent"], "reason": kept["reason"]}})
        if not kept["persistent"]:
            report["warnings"] = [*report.get("warnings", []), kept["warning"]]
    return values
