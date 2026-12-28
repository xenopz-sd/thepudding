#!/usr/bin/env python3
"""The developer workstation's part of one platform: its route, its SSH pin and its DNS (spec workstation-networking).

One module owns it (R1). Everything it writes carries this platform's marker or index (R2), and it changes nothing it does not own.

**The route** (R3 to R7), ``10.<N>.0.0/16 via <Proxmox host>`` (a genuine overlap: the VLAN's ``/24``, MR !264), through the
least-privileged path the workstation offers, in this order:

* ``nm``: NetworkManager manages the interface toward the host and allows ``settings.modify.system`` and ``network-control``
  (``yes``, never ``auth``, which would prompt): the route is added to the active profile and applied with ``nmcli device reapply``.
  No sudo; persistent with the profile.
* ``helper``: the root-owned helper (``workstation_helper.py``, installed by the one-time setup) answers ``sudo -n <helper> check``
  with the clone's own copy: ``sudo -n <helper> route-add``. Not persistent (owner decision 6).
* ``announced``: neither; nothing that needs a privilege is changed and the one step is the one-time setup (``workstation_setup.py
  install``, the one stop per workstation, owner decision 3).

**The SSH pin** (R8 to R10): ``Host 10.<N>.*`` and ``Host <host>`` with ``User root``, ``IdentitiesOnly yes``, the env file's
public-key ``IdentityFile`` and this platform's ``UserKnownHostsFile``, on every path (it needs no sudo), in the marker block the
``platform_devmachine`` role wrote before, before any ``Host *``; a manual block with the same pattern is replaced in place and
reported; ``~/.ssh/config`` keeps mode 0600 and gets one backup per change.

**DNS** (R11 to R15) through the local forwarder (its own dnsmasq unit ``thepudding-dns.service`` on ``127.0.0.153``, set up once by
the one-time setup): the helper writes ``/etc/thepudding/dnsmasq.d/thepudding-<N>.conf`` (``server=/<domain>/10.<N>.20.25``), the module checks that ``127.0.0.153`` answers for the
platform, and only then the helper writes ``/etc/systemd/resolved.conf.d/thepudding-<N>.conf`` (``DNS=127.0.0.153``,
``Domains=~<domain>``). No NetworkManager path for DNS (owner decision 2). An earlier release's own drop-in is reported with its
removal command (``workstation_dns_legacy_file``; the helper writes only ``thepudding-<N>.conf``); a foreign drop-in that adds a
global DNS server is reported as ``workstation_dns_conflict``.

**State and undo** (R16): ``~/.local/state/thepudding/workstation-<N>.json`` records what was written and how; ``undo`` removes
exactly that.

The module never runs ``sudo`` without ``-n``, never for anything but the helper, and never prompts (AC-6).
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import json
import os
import re
import socket
import struct
import subprocess
import time
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "platform-foundation" / "scripts"))
import cluster_env  # noqa: E402
import route_check  # noqa: E402
import workstation_helper as wh  # noqa: E402

__all__ = ["Platform", "platform_of", "Workstation", "default_run", "HELPER", "setup_command", "pin_block", "write_pin",
           "remove_pin", "persistence", "query_a", "dns_files", "legacy_dns_file", "main"]

HELPER = wh.INSTALL_PATH
FORWARDER_UNIT = f"{wh.FORWARDER_UNIT}.service"
EXTERNAL_MANUAL = "route {block} to the Proxmox host {host} through your VPN or router (PLATFORM_ROUTE_MODE=external)"  # the forwarder's own unit, installed by workstation_setup.py
EXTERNAL_DNS_REASON = "PLATFORM_DNS_MODE=external: the platform domain is routed outside thepudding; apply sets up no workstation DNS"
#: How long apply waits for NetworkManager to apply a route it was given (``nmcli device reapply`` returns before that).
ROUTE_APPLY_TIMEOUT = 30.0
REPO = Path(__file__).resolve().parents[2]
HELPER_SOURCE = Path(wh.__file__).resolve()
SETUP = Path(__file__).resolve().with_name("workstation_setup.py")
#: The marker of the SSH block, as the platform_devmachine role wrote it (index 0 as is, another index with its block and host).
PIN_MARKER = "ANSIBLE MANAGED BLOCK — platform_devmachine SDN ssh identity pin"
Run = Callable[[Sequence[str]], "tuple[int, str]"]


def default_run(argv: Sequence[str]) -> tuple[int, str]:
    """Run a read or a change, bounded, without a terminal (stdin closed): ``(exit status, stdout + stderr)``."""
    try:
        out = subprocess.run(list(argv), capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL,  # noqa: S603
                             env={**os.environ, "LC_ALL": "C"})
    except FileNotFoundError:
        return 127, f"{argv[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, f"{argv[0]}: timed out"
    return out.returncode, (out.stdout or "") + (out.stderr or "")


def _home() -> Path:
    return Path.home()


def _etc() -> Path:
    return Path("/etc")
def _helper_root() -> Path:
    return Path("/")


def setup_command() -> str:
    """The one-time setup, the one announced stop per workstation (it needs the sudo password, once)."""
    return f"sudo python3 {SETUP} install"


def query_a(server: str, name: str, timeout: float = 2.0, port: int = 53) -> list[str]:
    """The A records ``server`` returns for ``name`` (one UDP query, standard library only); ``[]`` on any failure or refusal."""
    ident = int(time.monotonic() * 1000) & 0xFFFF
    question = b"".join(bytes([len(part)]) + part.encode("ascii") for part in name.rstrip(".").split(".")) + b"\0"
    packet = struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0) + question + struct.pack(">HH", 1, 1)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(packet, (server, port))
            data = sock.recv(4096)
    except OSError:
        return []
    if len(data) < 12 or struct.unpack(">H", data[:2])[0] != ident or data[3] & 0x0F:
        return []
    answers, at = struct.unpack(">H", data[6:8])[0], 12 + len(question) + 4
    out = []
    for _ in range(answers):
        if at >= len(data):
            break
        if data[at] & 0xC0 == 0xC0:
            at += 2
        else:
            while at < len(data) and data[at]:
                at += data[at] + 1
            at += 1
        rtype, _cls, _ttl, length = struct.unpack(">HHIH", data[at:at + 10])
        at += 10
        if rtype == 1 and length == 4:
            out.append(socket.inet_ntoa(data[at:at + 4]))
        at += length
    return out


@dataclass(frozen=True)
class Platform:
    index: int
    domain: str
    host: str
    key_file: str

    @property
    def block(self) -> str:
        return f"10.{self.index}.0.0/16"

    @property
    def dns_server(self) -> str:
        return f"10.{self.index}.20.25"


def platform_of(env: Mapping[str, str]) -> Platform:
    """This platform from its cluster env file (no default index, MR !264)."""
    env = dict(env)
    host = route_check.proxmox_lan_ip(env)
    if not host:
        raise ValueError("cannot determine the Proxmox host LAN address: set PROXMOX_HOST_LAN_IP in the cluster env file")
    return Platform(cluster_env.resolve_platform_index(env), cluster_env.resolve_platform_domain(env) or "", host,
                    (env.get("PROXMOX_SSH_PUBLIC_KEY_FILE") or env.get("TF_VAR_operator_ssh_public_key_file") or "").strip())


# --- probes (read-only) ----------------------------------------------------------------------------------------------------------


def _lines(out: str) -> list[str]:
    return [line for line in (out or "").splitlines() if line.strip()]


def probe_nm(run: Run, host: str) -> dict[str, Any]:
    """Whether path (a) applies: ``{"available": bool, "reason": str, "device", "uuid"}``."""
    rc, out = run(["ip", "-j", "route", "get", host])
    try:
        device = (json.loads(out) if rc == 0 else [{}])[0].get("dev")
    except (ValueError, IndexError):
        device = None
    if not device:
        return {"available": False, "reason": f"no route to the Proxmox host {host}", "device": None, "uuid": None}
    base = {"device": device, "uuid": None}
    rc, out = run(["nmcli", "-t", "-f", "RUNNING", "general"])
    if rc != 0 or out.strip() != "running":
        return {**base, "available": False, "reason": "NetworkManager is not running"}
    rc, out = run(["nmcli", "-t", "-f", "GENERAL.STATE,GENERAL.CONNECTION", "device", "show", device])
    fields = dict(line.split(":", 1) for line in _lines(out) if ":" in line)
    if rc != 0 or not fields.get("GENERAL.STATE", "").startswith("100") or not fields.get("GENERAL.CONNECTION"):
        return {**base, "available": False, "reason": f"NetworkManager does not manage {device}"}
    rc, out = run(["nmcli", "-t", "-f", "UUID,DEVICE", "connection", "show", "--active"])
    uuid = next((line.split(":")[0] for line in _lines(out) if line.split(":")[1:2] == [device]), None)
    if not uuid:
        return {**base, "available": False, "reason": f"no active NetworkManager profile on {device}"}
    rc, out = run(["nmcli", "-t", "-f", "PERMISSION,VALUE", "general", "permissions"])
    perms = dict(line.rsplit(":", 1) for line in _lines(out) if ":" in line)
    needed = ("org.freedesktop.NetworkManager.settings.modify.system", "org.freedesktop.NetworkManager.network-control")
    denied = [p.rsplit(".", 1)[-1] if "settings" not in p else "settings.modify.system" for p in needed if perms.get(p) != "yes"]
    if denied:
        return {**base, "uuid": uuid, "available": False,
                "reason": f"NetworkManager does not allow {' and '.join(denied)} without a password"}
    return {**base, "uuid": uuid, "available": True, "reason": f"NetworkManager manages {device}"}


def helper_state(run: Run, source: Path = HELPER_SOURCE) -> dict[str, Any]:
    """``ok`` (the installed helper is the clone's own copy and sudo allows it), ``outdated``, ``missing`` or ``refused``."""
    rc, out = run(["sudo", "-n", HELPER, "check"])
    if rc == 0:
        mine = wh.identity(source)
        if out.strip() == mine:
            return {"state": "ok", "reason": "the helper is installed and allowed"}
        return {"state": "outdated", "reason": "the installed helper is another version than this clone's"}
    if not (_helper_root() / HELPER.lstrip("/")).exists():
        return {"state": "missing", "reason": "the workstation helper is not installed"}
    return {"state": "refused", "reason": "sudo does not allow the helper without a password"}


def persistence(env: Mapping[str, str], run: Run | None = None) -> dict[str, Any]:
    """Read-only: whether this workstation keeps the platform route over a reboot (path a). For the setup wizard (R22)."""
    run = run or default_run
    platform = platform_of(env)
    if cluster_env.resolve_route_mode(dict(env)) == "external":
        return {"persistent": True, "reason": "PLATFORM_ROUTE_MODE=external: the route is managed outside thepudding"}
    nm = probe_nm(run, platform.host)
    if nm["available"]:
        return {"persistent": True, "reason": nm["reason"]}
    return {"persistent": False, "reason": nm["reason"],
            "warning": {"code": "workstation_route_not_persistent",
                        "message": (f"This workstation's route to the platform ({platform.block}) will not be persistent ({nm['reason']}): "
                                    "after a reboot the platform and its DNS are unreachable until apply runs again.")}}


# --- the SSH pin -------------------------------------------------------------------------------------------------------------------


def _markers(platform: Platform) -> tuple[str, str]:
    suffix = "" if platform.index == 0 else f" ({platform.block} via {platform.host})"
    return f"# BEGIN {PIN_MARKER}{suffix}", f"# END {PIN_MARKER}{suffix}"


def _marker_matches(line: str, mark: str, platform: Platform) -> bool:
    """This platform's BEGIN/END line, whatever host its suffix named (index 0: the bare marker)."""
    head = f"# {mark} {PIN_MARKER}"
    if platform.index == 0:
        return line.rstrip() == head
    return line.startswith(f"{head} (10.{platform.index}.0.0/16 via ") and line.rstrip().endswith(")")


def pin_block(platform: Platform) -> list[str]:
    """The block, the same lines as the platform_devmachine role's (IdentityFile is the public key on purpose, see that role)."""
    begin, end = _markers(platform)
    prefix = f"10.{platform.index}"
    return [begin,
            "# All SDN guests (VLAN 20 shared services + every project VLAN 100+):",
            f"# {prefix}.<vlan>.0/24 per NET-00, so {prefix}.0.0/16 covers them all in one block.",
            f"Host {prefix}.*",
            "    User root",
            "    IdentitiesOnly yes",
            f"    IdentityFile {platform.key_file}",
            f"    UserKnownHostsFile ~/.ssh/known_hosts.d/thepudding-{platform.index}",
            f"# The Proxmox host itself (reached over the LAN, not via {prefix}.*):",
            f"Host {platform.host}",
            "    User root",
            "    IdentitiesOnly yes",
            f"    IdentityFile {platform.key_file}",
            end]


def _host_patterns(line: str) -> list[str] | None:
    m = re.match(r"\s*Host\s+(.+?)\s*$", line, flags=re.I)
    return m.group(1).split() if m else None


def _is_section(line: str) -> bool:
    return bool(re.match(r"\s*(Host|Match)\s", line, flags=re.I))


def _managed_range(lines: list[str], platform: Platform) -> tuple[int, int] | None:
    start = next((i for i, line in enumerate(lines) if _marker_matches(line, "BEGIN", platform)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if _marker_matches(lines[i], "END", platform)), None)
    return (start, end) if end is not None else None


def _manual_range(lines: list[str], platform: Platform) -> tuple[int, int] | None:
    """A ``Host 10.<N>.*`` block nobody marked: from its Host line to the line before the next Host/Match or a marker line."""
    for i, line in enumerate(lines):
        if _host_patterns(line) == [f"10.{platform.index}.*"]:
            j = i + 1
            while j < len(lines) and not _is_section(lines[j]) and not lines[j].startswith("# BEGIN ") and lines[j].strip() != "":
                j += 1
            return i, j - 1
    return None


def _shadowing(lines: list[str], before: int, platform: Platform) -> list[str]:
    """Earlier blocks (not ``Host *``) that match this platform's guests and set an identity option differently."""
    probe = f"10.{platform.index}.20.10"
    found, current, start = [], None, 0
    for i, line in enumerate(lines[:before]):
        patterns = _host_patterns(line)
        if patterns is not None:
            current = patterns if patterns != ["*"] and any(fnmatch.fnmatch(probe, p) for p in patterns if not p.startswith("!")) else None
            start = i
        elif current and re.match(r"\s*(IdentityFile|IdentitiesOnly|User)\s", line, flags=re.I):
            found.append(f"line {start + 1}: Host {' '.join(current)}")
            current = None
    return found


def _atomic_write(path: Path, text: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def write_pin(home: Path, platform: Platform, now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)) -> dict[str, Any]:
    """Write or update this platform's block (R8 to R10). Returns ``{written, replaced_manual_block, backup, warnings}``."""
    report: dict[str, Any] = {"written": False, "replaced_manual_block": None, "backup": None, "warnings": []}
    if not platform.key_file:
        report["warnings"].append({"code": "ssh_pin_skipped", "message": "PROXMOX_SSH_PUBLIC_KEY_FILE is not set in the cluster env "
                                                                         "file, so no SSH identity pin was written."})
        return report
    path = home / ".ssh" / "config"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = old.splitlines()
    block = pin_block(platform)
    managed = _managed_range(lines, platform)
    if managed:
        lines[managed[0]:managed[1] + 1] = []
        at = managed[0]
    else:
        manual = _manual_range(lines, platform)
        if manual:
            report["replaced_manual_block"] = f"lines {manual[0] + 1}-{manual[1] + 1}"
            lines[manual[0]:manual[1] + 1] = []
            at = manual[0]
        else:
            at = len(lines)
    star = next((i for i, line in enumerate(lines) if _host_patterns(line) == ["*"]), None)
    if star is not None and star < at:
        at = star  # the managed block comes before any Host * (ssh takes the first value of each option)
    lines[at:at] = block + ([""] if at < len(lines) and lines[at].strip() else [])
    new = "\n".join(lines).rstrip("\n") + "\n"
    report["warnings"] += [{"code": "ssh_pin_shadowed", "message": f"An earlier ~/.ssh/config block matches this platform's guests and "
                                                                   f"sets its own identity ({s}); ssh uses its values first."}
                           for s in _shadowing(new.splitlines(), at, platform)]
    (home / ".ssh" / "known_hosts.d").mkdir(parents=True, exist_ok=True, mode=0o700)
    if new == old:
        return report
    if path.exists():
        backup = path.with_name(f"config.thepudding-{now().strftime('%Y%m%dT%H%M%SZ')}")
        backup.write_text(old, encoding="utf-8")
        os.chmod(backup, 0o600)
        report["backup"] = str(backup)
    _atomic_write(path, new, 0o600)
    report["written"] = True
    return report


def remove_pin(home: Path, platform: Platform) -> bool:
    """Remove this platform's marked block (never a block without its marker)."""
    path = home / ".ssh" / "config"
    if not path.exists():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    managed = _managed_range(lines, platform)
    if not managed:
        return False
    end = managed[1] + 1
    if end < len(lines) and not lines[end].strip():
        end += 1
    lines[managed[0]:end] = []
    _atomic_write(path, "\n".join(lines).rstrip("\n") + ("\n" if lines else ""), 0o600)
    return True


# --- DNS files (read-only here; the helper writes them) -----------------------------------------------------------------------------


def dns_files(platform: Platform, etc: Path = Path("/etc")) -> dict[str, Path]:
    return {"forwarder": etc / "thepudding" / "dnsmasq.d" / f"thepudding-{platform.index}.conf",
            "resolved": etc / "systemd" / "resolved.conf.d" / f"thepudding-{platform.index}.conf"}


def _expected(platform: Platform) -> dict[str, str]:
    mark = wh.marker(platform.domain, platform.index)
    return {"forwarder": f"{mark}\nserver=/{platform.domain}/{platform.dns_server}\n",
            "resolved": f"{mark}\n[Resolve]\nDNS={wh.FORWARDER}\nDomains=~{platform.domain}\n"}


def _resolve_section(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"DNS": [], "Domains": []}
    section = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith("["):
            section = line
        elif section == "[Resolve]" and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            if key in out:
                out[key] += value.split()
    return out


def legacy_dns_file(platform: Platform, etc: Path = Path("/etc")) -> Path | None:
    """An earlier release's own drop-in (``platform-dns.conf`` for N = 0, ``platform-dns-<N>.conf``), only if it routes this platform's
    own domain (owner decision 5)."""
    name = "platform-dns.conf" if platform.index == 0 else f"platform-dns-{platform.index}.conf"
    path = etc / "systemd" / "resolved.conf.d" / name
    try:
        entries = _resolve_section(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    return path if f"~{platform.domain}" in entries["Domains"] else None


def dns_conflicts(platform: Platform, etc: Path = Path("/etc")) -> list[dict[str, Any]]:
    """Files of another platform or tool that add a global DNS server: resolved may send this platform's domain there too."""
    legacy = legacy_dns_file(platform, etc)
    candidates = [etc / "systemd" / "resolved.conf"] + sorted((etc / "systemd" / "resolved.conf.d").glob("*.conf"))
    out = []
    for path in candidates:
        if path.name.startswith("thepudding-") or path == legacy:
            continue
        try:
            servers = [d for d in _resolve_section(path.read_text(encoding="utf-8"))["DNS"] if d.split("#")[0] != wh.FORWARDER]
        except OSError:
            continue
        if servers:
            out.append({"code": "workstation_dns_conflict",
                        "message": (f"{path} adds the global DNS server {' '.join(servers)[:60]}; systemd-resolved may send lookups of "
                                    f"{platform.domain} there too and accept its answer. That file is not this platform's and stays; "
                                    "move it to the forwarder to be sure.")[:300]})
    return out


# --- the workstation ---------------------------------------------------------------------------------------------------------------


class Workstation:
    """The workstation as the launcher, the teardown and the CLI see it. ``run`` and ``home`` are injected by the tests."""

    def __init__(self, run: Run | None = None, home: Path | None = None, helper_source: Path = HELPER_SOURCE, etc: Path | None = None,
                 resolve: Callable[[str, str], list[str]] | None = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        # Looked up at call time, so the offline suite's conftest can point both at a scratch home and an offline runner.
        self.run, self.home, self.helper_source = run or default_run, home or _home(), helper_source
        self.etc, self.resolve, self.sleep, self.clock = etc or _etc(), resolve or query_a, sleep, clock
        self._report: dict[str, Any] = {}

    # state ------------------------------------------------------------------------------------------------------------------------
    def state_path(self, platform: Platform) -> Path:
        return self.home / ".local" / "state" / "thepudding" / f"workstation-{platform.index}.json"

    def _state(self, platform: Platform) -> dict[str, Any]:
        try:
            return json.loads(self.state_path(platform).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, platform: Platform, **changes: Any) -> None:
        state = {**self._state(platform), "platform_index": platform.index, "domain": platform.domain, "host": platform.host, **changes}
        _atomic_write(self.state_path(platform), json.dumps(state, indent=2, sort_keys=True) + "\n", 0o600)

    def report(self) -> dict[str, Any] | None:
        """The ``workstation`` object of the apply result (R18), or ``None`` when nothing was looked at."""
        out = {k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in self._report.items()}
        for part in ("route", "dns"):
            if part in out:
                out[part]["reason"] = str(out[part]["reason"])[:300]
        return out or None

    # the SSH pin ------------------------------------------------------------------------------------------------------------------
    def ensure_pin(self, env: Mapping[str, str]) -> dict[str, Any]:
        platform = platform_of(env)
        pin = write_pin(self.home, platform)
        if pin["written"] or self._state(platform).get("ssh_pin"):
            self._save(platform, ssh_pin={"marker": _markers(platform)[0]})
        self._report["ssh_pin"] = {"written": pin["written"], "replaced_manual_block": pin["replaced_manual_block"]}
        if pin["warnings"]:
            self._report["warnings"] = [*self._report.get("warnings", []), *pin["warnings"]]
        return pin

    # the route --------------------------------------------------------------------------------------------------------------------
    def route_plan(self, env: Mapping[str, str], vlan: int, overlap: bool) -> dict[str, Any]:
        """Which path would add the route, read-only: ``{path, target, reason, persistent, command?}``. ``external`` with
        PLATFORM_ROUTE_MODE=external: the route is managed outside thepudding and nothing is added."""
        if cluster_env.resolve_route_mode(dict(env)) == "external":  # a route managed outside thepudding (a VPN, a router)
            platform = platform_of(env)
            return {"path": "external", "target": platform.block, "persistent": True, "manual": EXTERNAL_MANUAL.format(
                        block=platform.block, host=platform.host),
                    "reason": "PLATFORM_ROUTE_MODE=external: the route is managed outside thepudding; apply adds none"}
        platform = platform_of(env)
        target = f"10.{platform.index}.{vlan}.0/24" if overlap else platform.block
        nm = probe_nm(self.run, platform.host)
        manual = f"sudo ip route add {target} via {platform.host}"
        if nm["available"]:
            return {"path": "nm", "target": target, "persistent": True, "reason": nm["reason"], "nm": nm, "manual": manual}
        helper = helper_state(self.run, self.helper_source)
        if helper["state"] == "ok":
            return {"path": "helper", "target": target, "persistent": False, "reason": f"{nm['reason']}; {helper['reason']}", "nm": nm,
                    "manual": manual}
        return {"path": "announced", "target": target, "persistent": False, "command": setup_command(), "manual": manual,
                "reason": f"{nm['reason']}, and {helper['reason']}", "nm": nm}

    def ensure_route(self, env: Mapping[str, str], vlan: int, overlap: bool) -> dict[str, Any]:
        """Add the route by the first path that applies (R3 to R5). Returns the route report (R7); an ``announced`` one changed nothing."""
        platform = platform_of(env)
        plan = self.route_plan(env, vlan, overlap)
        report = {"path": plan["path"], "target": plan["target"], "via": platform.host, "changed": False,
                  "persistent": plan["persistent"], "reason": plan["reason"], "manual": plan["manual"]}
        if plan["path"] == "nm":
            uuid, device, value = plan["nm"]["uuid"], plan["nm"]["device"], f"{plan['target']} {platform.host}"
            rc, routes = self.run(["nmcli", "-g", "ipv4.routes", "connection", "show", uuid])
            if value not in [r.strip() for r in routes.replace("\n", ",").split(",")]:
                rc, out = self.run(["nmcli", "connection", "modify", uuid, "+ipv4.routes", value])
                if rc != 0:
                    return self._announce(report, f"nmcli connection modify failed: {out.strip()[:120]}")
            self._save(platform, route={"path": "nm", "target": plan["target"], "via": platform.host, "uuid": uuid, "device": device})
            rc, out = self.run(["nmcli", "device", "reapply", device])
            if rc != 0:
                report["reason"] = f"the profile has the route; nmcli device reapply failed ({out.strip()[:80]}), so it applies on the next reconnect"
                helper = helper_state(self.run, self.helper_source)
                if helper["state"] != "ok":
                    return self._announce(report, report["reason"])
                return self._helper_route(platform, plan, report, live_only=True)
            report["changed"] = True
            report.update(self._wait_applied(platform, plan["target"], device, vlan))
        elif plan["path"] == "helper":
            return self._helper_route(platform, plan, report)
        elif plan["path"] == "external":
            pass  # nothing to add or record: the route is not this module's
        else:
            report["command"] = plan["command"]
        self._report["route"] = report
        return report

    def _wait_applied(self, platform: Platform, target: str, device: str, vlan: int) -> dict[str, Any]:
        """Wait until NetworkManager has applied ``target`` and the kernel uses it (AC-12 run 2). ``nmcli device reapply`` returns
        before NM has applied the configuration: it restarts DHCP and commits the IPv4 configuration, the static route with it, after
        the new lease. So: first NM's own view (``IP4.ROUTE`` of the device lists the route), then the kernel's choice (``ip route
        get`` of the VLAN's gateway goes via the Proxmox host). Read-only; bounded at ``ROUTE_APPLY_TIMEOUT`` seconds."""
        gateway = f"10.{platform.index}.{vlan}.1"
        wanted = f"dst = {target}, nh = {platform.host}"
        start, delay, stage, via = self.clock(), 0.1, "nm", None
        while True:
            if stage == "nm":
                rc, out = self.run(["nmcli", "-g", "IP4.ROUTE", "device", "show", device])
                if rc == 0 and any(entry.strip().startswith(wanted) for entry in out.replace("\n", "|").split("|")):
                    stage = "kernel"
                    continue
            else:
                rc, out = self.run(["ip", "-j", "route", "get", gateway])
                try:
                    via = (json.loads(out) if rc == 0 else [{}])[0].get("gateway")
                except (ValueError, IndexError):
                    via = None
                if via == platform.host:
                    return {"applied": True, "waited_seconds": round(self.clock() - start, 2)}
            waited = self.clock() - start
            if waited >= ROUTE_APPLY_TIMEOUT:
                break
            self.sleep(min(delay, ROUTE_APPLY_TIMEOUT - waited))
            delay = min(delay * 2, 1.0)
        if stage == "nm":
            reason = (f"NetworkManager has not applied the route {target} via {platform.host} on {device} within "
                      f"{ROUTE_APPLY_TIMEOUT:.0f} s after nmcli device reapply (the profile has it; the device's IP4.ROUTE does not list it)")
        else:
            reason = (f"NetworkManager lists the route {target} via {platform.host} on {device}, but after {ROUTE_APPLY_TIMEOUT:.0f} s "
                      f"the kernel still sends {gateway} via {via or 'another route'} (a more specific or lower-metric route wins)")
        diagnosis = (f"nmcli -g IP4.ROUTE device show {device}; ip route show {target}; ip route get {gateway}; "
                     f"journalctl -u NetworkManager --since '-10min' --no-pager")
        return {"applied": False, "waited_seconds": round(self.clock() - start, 2), "reason": reason[:300], "diagnosis": diagnosis}
    def _helper_route(self, platform: Platform, plan: Mapping[str, Any], report: dict[str, Any], live_only: bool = False) -> dict[str, Any]:
        args = [str(platform.index), platform.host] + ([plan["target"].split(".")[2]] if plan["target"].endswith("/24") else [])
        rc, out = self.run(["sudo", "-n", HELPER, "route-add", *args])
        if rc != 0:
            return self._announce(report, f"the helper refused or failed: {out.strip()[:120]}")
        if live_only:  # the profile has the route; the helper added it live because reapply failed: the undo removes both
            self._save(platform, route={**self._state(platform)["route"], "live_helper": True})
        else:
            self._save(platform, route={"path": "helper", "target": plan["target"], "via": platform.host})
        report.update(changed=True, path=report["path"] if live_only else "helper")
        self._report["route"] = report
        return report

    def _announce(self, report: dict[str, Any], reason: str) -> dict[str, Any]:
        report.update(path="announced", changed=False, persistent=False, reason=reason, command=setup_command())
        self._report["route"] = report
        return report

    # DNS ----------------------------------------------------------------------------------------------------------------------------
    def dns_plan(self, env: Mapping[str, str]) -> dict[str, Any]:
        """Which path would set up this platform's DNS, read-only: ``helper`` or ``announced`` (with ``command`` or none)."""
        if cluster_env.resolve_dns_mode(dict(env)) == "external":  # the platform domain is routed outside thepudding
            return {"path": "external", "reason": EXTERNAL_DNS_REASON}
        platform = platform_of(env)
        resolv = self.etc / "resolv.conf"
        target = os.path.realpath(resolv) if resolv.exists() else ""
        if "/run/systemd/resolve/" not in target and not (self.etc / "systemd" / "resolved.conf.d").is_dir():
            return {"path": "announced", "reason": "systemd-resolved is not this workstation's resolver", "command": None}
        helper = helper_state(self.run, self.helper_source)
        forwarder = ((self.etc / "systemd" / "system" / "thepudding-dns.service").exists()
                     and (self.etc / "thepudding" / "dnsmasq.d").is_dir())
        if helper["state"] != "ok" or not forwarder:
            reason = helper["reason"] if helper["state"] != "ok" else "the local DNS forwarder is not set up"
            return {"path": "announced", "reason": reason, "command": setup_command(), "forwarder": forwarder}
        current = {k: (p.read_text(encoding="utf-8") if p.exists() else None) for k, p in dns_files(platform, self.etc).items()}
        return {"path": "helper", "reason": "the helper and the local forwarder are set up", "forwarder": True,
                "current": current == _expected(platform)}

    # preflight (read-only, before any install) -----------------------------------------------------------------------------------
    def route_preflight(self, env: Mapping[str, str], vlan: int, overlap: bool) -> dict[str, Any]:
        """Read-only: the path :meth:`ensure_route` would take. An ``announced`` one (neither NetworkManager nor the helper) is
        recorded as the route report, the same object ensure_route records, so the result names the setup and the manual route."""
        platform = platform_of(env)
        plan = self.route_plan(env, vlan, overlap)
        if plan["path"] == "announced":
            self._report["route"] = {"path": "announced", "target": plan["target"], "via": platform.host, "changed": False,
                                     "persistent": False, "reason": plan["reason"], "manual": plan["manual"], "command": plan["command"]}
        return plan
    def dns_preflight(self, env: Mapping[str, str]) -> dict[str, Any]:
        """Read-only: can this workstation take the platform's DNS step? :meth:`dns_plan` (systemd-resolved, the helper, the
        forwarder's files) plus whether the forwarder unit runs (``systemctl is-active``). ``path`` is ``announced`` when it cannot;
        ``command`` is the one-time setup, or None when systemd-resolved is not the resolver (the setup cannot fix that). An
        announced one is recorded as the DNS report, the same object :meth:`ensure_dns` records."""
        plan = self.dns_plan(env)
        if plan["path"] == "external":
            return plan
        platform = platform_of(env)
        if plan["path"] != "announced":
            rc, _ = self.run(["systemctl", "is-active", "--quiet", FORWARDER_UNIT])
            if rc == 0:
                return plan
            plan = {"path": "announced", "reason": f"the local DNS forwarder {FORWARDER_UNIT} is not running", "command": setup_command(),
                    "forwarder": True}
        report: dict[str, Any] = {"path": "announced", "files": [str(p) for p in dns_files(platform, self.etc).values()], "changed": False,
                                  "reason": plan["reason"], "forwarder": "present" if plan.get("forwarder") else "missing"}
        if plan.get("command"):
            report["command"] = plan["command"]
        self._report["dns"] = report
        return plan
    def ensure_dns(self, env: Mapping[str, str]) -> dict[str, Any]:
        """This platform's two DNS files through the helper (R12, R13); the drop-in only after the forwarder answers."""
        plan = self.dns_plan(env)
        if plan["path"] == "external":  # no forwarder, no drop-in, no helper: nothing is written; apply checks the name resolves
            report = {"path": "external", "files": [], "changed": False, "reason": plan["reason"], "forwarder": "missing"}
            self._report["dns"] = report
            return report
        platform = platform_of(env)
        files = [str(p) for p in dns_files(platform, self.etc).values()]
        report: dict[str, Any] = {"path": plan["path"], "files": files, "changed": False, "reason": plan["reason"],
                                  "forwarder": "present" if plan.get("forwarder") else "missing"}
        warnings = dns_conflicts(platform, self.etc)
        legacy = legacy_dns_file(platform, self.etc)
        if legacy:
            warnings.append({"code": "workstation_dns_legacy_file",
                             "message": (f"{legacy} is this platform's DNS file from an earlier release; the new files replace it. Remove "
                                         f"it once: sudo rm {legacy} && sudo systemctl restart systemd-resolved")[:300]})
        if warnings:
            self._report["warnings"] = [*self._report.get("warnings", []), *warnings]
        if plan["path"] == "announced":
            if plan.get("command"):
                report["command"] = plan["command"]
            self._report["dns"] = report
            return report
        if not plan["current"]:
            name = f"svc10-20-01.{platform.domain}"
            rc, out = self.run(["sudo", "-n", HELPER, "dns-forward", str(platform.index), platform.domain, platform.dns_server])
            answered = False
            for attempt in range(5):
                if rc != 0:
                    break
                if platform.dns_server in self.resolve(wh.FORWARDER, name):
                    answered = True
                    break
                self.sleep(0.5 * (attempt + 1))
            if not answered:
                report.update(path="announced", command=setup_command(),
                              reason=(f"the forwarder does not answer for {name} ({out.strip()[:80] or 'no answer'}); the resolver "
                                      "drop-in was not written, so lookups are unchanged")[:300])
                self._report["dns"] = report
                return report
            rc, out = self.run(["sudo", "-n", HELPER, "dns-resolve", str(platform.index), platform.domain])
            if rc != 0:
                report.update(path="announced", command=setup_command(), reason=f"the helper failed: {out.strip()[:120]}")
                self._report["dns"] = report
                return report
            report["changed"] = True
            self._save(platform, dns={"files": files})
        self._report["dns"] = report
        return report

    # undo and status --------------------------------------------------------------------------------------------------------------
    def undo(self, env: Mapping[str, str]) -> dict[str, Any]:
        """Remove what this module wrote for this platform, by the path it was written with (R16). Never another platform's."""
        platform = platform_of(env)
        state = self._state(platform)
        out: dict[str, Any] = {"platform_index": platform.index, "removed": [], "left": [], "warnings": []}
        route = state.get("route") or {}
        if route.get("path") == "nm":
            value = f"{route['target']} {route['via']}"
            rc, text = self.run(["nmcli", "connection", "modify", route["uuid"], "-ipv4.routes", value])
            if rc == 0:
                self.run(["nmcli", "device", "reapply", route["device"]])
                out["removed"].append(f"route {value} from the NetworkManager profile {route['uuid']}")
            else:
                out["warnings"].append(f"the profile route {value} could not be removed: {text.strip()[:120]}")
        if route.get("path") == "helper" or route.get("live_helper"):
            args = [str(platform.index), route["via"]] + ([route["target"].split(".")[2]] if route["target"].endswith("/24") else [])
            rc, text = (self.run(["sudo", "-n", HELPER, "route-del", *args]) if helper_state(self.run, self.helper_source)["state"] == "ok"
                        else (1, "the helper is not available"))
            if rc == 0:
                out["removed"].append(f"route {route['target']} via {route['via']}")
            else:
                out["left"].append(f"route {route['target']} via {route['via']} ({text.strip()[:80]}): run "
                                   f"`sudo ip route del {route['target']} via {route['via']}`")
        if not route:
            out["left"].append(f"any route to {platform.block} this module did not record (remove it yourself if you added one)")
        if state.get("dns") or any(p.exists() for p in dns_files(platform, self.etc).values()):
            if helper_state(self.run, self.helper_source)["state"] == "ok":
                rc, text = self.run(["sudo", "-n", HELPER, "dns-remove", str(platform.index)])
                if rc == 0:
                    out["removed"].append(f"this platform's DNS files thepudding-{platform.index}.conf")
                else:
                    out["warnings"].append(f"dns-remove failed: {text.strip()[:120]}")
            else:
                files = " ".join(str(p) for p in dns_files(platform, self.etc).values())
                out["left"].append(f"this platform's DNS files: run `sudo rm -f {files} && sudo systemctl restart thepudding-dns systemd-resolved`")
        if remove_pin(self.home, platform):
            out["removed"].append(f"the SSH identity pin Host 10.{platform.index}.* in ~/.ssh/config")
        try:
            self.state_path(platform).unlink()
        except FileNotFoundError:
            pass
        return out

    def status(self, env: Mapping[str, str], route_probe: Callable[[Mapping[str, str], int], tuple[bool, str]] | None = None) -> dict[str, Any]:
        """This platform's workstation state, read-only (R19)."""
        platform = platform_of(env)
        probe = route_probe or (lambda e, v: route_check.check(v, platform.host, platform.index))
        reaches, message = probe(env, 20)
        lines = (self.home / ".ssh" / "config").read_text(encoding="utf-8").splitlines() if (self.home / ".ssh" / "config").exists() else []
        plan = self.route_plan(env, 20, overlap=False)
        dns = self.dns_plan(env)
        answers = self.resolve(wh.FORWARDER, f"svc10-20-01.{platform.domain}") if dns["path"] == "helper" else []
        return {"platform_index": platform.index, "route": {"reaches": reaches, "message": message, "path": plan["path"],
                                                             "persistent": plan["persistent"]},
                "ssh_pin": {"present": _managed_range(lines, platform) is not None},
                "dns": {"path": dns["path"], "files_current": bool(dns.get("current")), "resolves": platform.dns_server in answers},
                "helper": helper_state(self.run, self.helper_source)["state"], "recorded": self._state(platform)}


# --- CLI -------------------------------------------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, *, workstation: Workstation | None = None, out=None) -> int:
    parser = argparse.ArgumentParser(description="This platform's workstation route, SSH pin and DNS: apply, status, undo (no prompt).")
    parser.add_argument("action", choices=["apply", "status", "undo"])
    parser.add_argument("--cluster-env", required=True)
    parser.add_argument("--vlan", type=int, action="append", default=[], help="apply: also a project VLAN (default only VLAN 20).")
    parser.add_argument("--no-dns", action="store_true", help="apply: leave DNS (the platform has no SVC-10 yet).")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)
    out = out or sys.stdout
    ws = workstation or Workstation()
    try:
        env = cluster_env.load_env_file(args.cluster_env)
        if args.action == "status":
            doc = ws.status(env)
        elif args.action == "undo":
            doc = ws.undo(env)
        else:
            ws.ensure_pin(env)
            for vlan in [20, *args.vlan]:
                ok, message = route_check.check(vlan, platform_of(env).host, platform_of(env).index)
                if not ok:
                    ws.ensure_route(env, vlan, overlap="overlaps" in message)
            if not args.no_dns:
                ws.ensure_dns(env)
            doc = ws.report() or {}
    except (cluster_env.EnvFileNotFoundError, cluster_env.ValidationError, ValueError) as exc:
        doc = {"error": {"code": "cluster_env_invalid", "message": str(exc)[:300]}}
        print(json.dumps(doc) if args.format == "json" else f"workstation_network: {exc}", file=out)
        return 2
    print(json.dumps(doc, indent=2) if args.format == "json" else "\n".join(f"{k}: {v}" for k, v in doc.items()), file=out)
    announced = any((doc.get(k) or {}).get("path") == "announced" for k in ("route", "dns"))
    return 1 if announced and args.action == "apply" else 0


if __name__ == "__main__":
    sys.exit(main())
