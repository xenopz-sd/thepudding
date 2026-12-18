#!/usr/bin/env python3
"""The one-time workstation setup (spec workstation-networking R6; owner decision 2026-12-14): the one announced stop per workstation.

    sudo python3 scripts/installer/workstation_setup.py install     # once per workstation (and again after an upgrade of the helper)
    sudo python3 scripts/installer/workstation_setup.py remove      # the undo

``install`` (as root, for the user who ran sudo):

1. creates ``/usr/local/libexec/thepudding`` (root:root 0755) and installs this clone's ``workstation_helper.py`` there as
   ``workstation-helper`` (root:root 0755);
2. writes one sudoers rule for exactly that path, ``<user> ALL=(root) NOPASSWD: /usr/local/libexec/thepudding/workstation-helper``,
   checks it with ``visudo -cf`` and installs it as ``/etc/sudoers.d/thepudding-workstation`` (0440);
3. the local DNS forwarder (R11, R14; owner decision 2026-12-14): a dnsmasq of its own, never the distribution's service. It
   installs the dnsmasq binary when it is missing (apt: ``dnsmasq-base``, which has no service and starts nothing; dnf: ``dnsmasq``,
   whose unit Fedora ships disabled), creates ``/etc/thepudding/dnsmasq.d``, writes the unit ``thepudding-dns.service``
   (``--conf-file=/dev/null --listen-address=127.0.0.153 --bind-interfaces --no-resolv --conf-dir=/etc/thepudding/dnsmasq.d``), and
   enables and restarts that unit. ``dnsmasq.service`` is never enabled, started or restarted (a distribution instance binds the
   wildcard on port 53 and collides with systemd-resolved's stub).

``migrate-legacy-dns`` (as root; AC-12 precondition finding, owner decision 2026-12-15) moves an earlier release's global resolved
drop-ins (``DNS=<server>`` with ``Domains=~<domain>``, for example ``citadel-lab-dns.conf``) to ``/root/thepudding-dns-backup/`` and
restarts systemd-resolved, but only when that is safe: for every domain the legacy server still answers (an SOA), the forwarder on
127.0.0.153 must answer for it too and the platform's ``thepudding-<N>.conf`` files must exist (the helper's ``dns-forward`` and
``dns-resolve``). Otherwise it stops and moves nothing. A domain the legacy server no longer answers needs no forwarder. If resolved
does not restart, or the forwarder stops answering after the move, the files are put back.
After that, ``workstation_network.py`` (and apply) add and remove the platform routes through the helper without a password. The
trade-off: any process of that user can, without a password, do what the helper allows (the validated platform routes via a directly
connected next hop, and the two ``thepudding-<N>.conf`` DNS files), and nothing else. ``remove`` (refused while a platform's DNS files
remain: undo the platforms first) stops and removes ``thepudding-dns.service`` and its directory, the helper and the rule; the
package stays.

Standard library only; it runs as root once, at the user's explicit request.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Sequence

HERE = Path(__file__).resolve().parent
HELPER_SOURCE = HERE / "workstation_helper.py"
HELPER_DIR = "usr/local/libexec/thepudding"
HELPER_NAME = "workstation-helper"
SUDOERS = "etc/sudoers.d/thepudding-workstation"
FORWARDER_DIR = "etc/thepudding/dnsmasq.d"
RESOLVED_DIR = "etc/systemd/resolved.conf.d"
BACKUP_DIR = "root/thepudding-dns-backup"
FORWARDER_ADDRESS = "127.0.0.153"
UNIT_NAME = "thepudding-dns.service"
UNIT = f"etc/systemd/system/{UNIT_NAME}"
DISTRIBUTION_UNIT = "dnsmasq.service"
RESOLVED_UNIT = "systemd-resolved.service"


def unit_text(binary: str) -> str:
    """The forwarder's own unit: only 127.0.0.153, no upstream, no /etc/dnsmasq.conf, only the platforms' files."""
    flags = ["--keep-in-foreground", "--conf-file=/dev/null", "--pid-file=/run/thepudding-dns.pid", "--listen-address=127.0.0.153",
             "--bind-interfaces", "--no-resolv", "--no-hosts", "--domain-needed", "--bogus-priv", f"--conf-dir=/{FORWARDER_DIR},*.conf"]
    return ("# thepudding local DNS forwarder (workstation_setup.py; shared by every platform on this workstation).\n"
            "# Each platform's /etc/thepudding/dnsmasq.d/thepudding-<N>.conf holds server=/<domain>/10.<N>.20.25 (the helper).\n"
            "[Unit]\nDescription=thepudding local DNS forwarder on 127.0.0.153\nAfter=network.target\nBefore=nss-lookup.target\n"
            "Wants=nss-lookup.target\n\n[Service]\n"
            f"ExecStart={binary} {' '.join(flags)}\nRestart=on-failure\n\n[Install]\nWantedBy=multi-user.target\n")
_USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")

Run = Callable[[Sequence[str]], "tuple[int, str]"]


class SetupError(Exception):
    pass


def _run(argv: Sequence[str]) -> tuple[int, str]:
    out = subprocess.run(list(argv), capture_output=True, text=True, check=False, timeout=600)  # noqa: S603
    return out.returncode, (out.stdout or "") + (out.stderr or "")


def rule(user: str) -> str:
    return ("# thepudding workstation helper: the platform routes (and DNS files) without a password, nothing else.\n"
            "# Written by scripts/installer/workstation_setup.py install; removed by its `remove`.\n"
            f"{user} ALL=(root) NOPASSWD: /{HELPER_DIR}/{HELPER_NAME}\n")


def _user(environ: dict[str, str]) -> str:
    user = environ.get("SUDO_USER") or ""
    if not _USER.fullmatch(user) or user == "root":
        raise SetupError("run it with sudo from your own account (SUDO_USER names the user the rule is for, and it is not root)")
    return user


def _write(path: Path, data: bytes, mode: int, chown: Callable[[Path], None]) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.chmod(tmp, mode)
    chown(Path(tmp))
    os.replace(tmp, path)


def _forwarder(root: Path, run: Run, which: Callable[[str], str | None], chown: Callable[[Path], None], done: list[str],
               out) -> None:
    binary = which("dnsmasq")
    if not binary:
        if which("apt-get"):  # dnsmasq-base: the binary only, no service, no postinst start
            command = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "--no-install-recommends", "dnsmasq-base"]
        elif which("dnf"):  # Fedora's dnsmasq ships dnsmasq.service disabled; it is never enabled here
            command = ["dnf", "install", "-y", "dnsmasq"]
        else:
            raise SetupError("install the dnsmasq binary (Debian/Ubuntu: dnsmasq-base) with your package manager, then run the setup "
                             "again")
        rc, text = run(command)
        if rc != 0:
            raise SetupError(f"installing the dnsmasq binary failed (exit {rc}): {text.strip()[-300:]}")
        done.append(f"installed {command[-1]} (the binary; no distribution service is enabled)")
        binary = which("dnsmasq")
        if not binary:
            raise SetupError("the package was installed but no dnsmasq binary is on PATH")
    directory = root / FORWARDER_DIR
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o755)
    chown(directory)
    unit = root / UNIT
    unit.parent.mkdir(parents=True, exist_ok=True)
    _write(unit, unit_text(binary).encode(), 0o644, chown)
    done.append(f"wrote the forwarder's own unit /{UNIT} (127.0.0.153 only, files from /{FORWARDER_DIR})")
    for command in (["systemctl", "daemon-reload"], ["systemctl", "enable", UNIT_NAME], ["systemctl", "restart", UNIT_NAME]):
        rc, text = run(command)
        if rc != 0:
            raise SetupError(f"`{' '.join(command)}` failed (exit {rc}): {text.strip()[-300:]}")
    done.append(f"enabled and started {UNIT_NAME}")
    if run(["systemctl", "is-active", DISTRIBUTION_UNIT])[1].strip() == "active":
        print(f"warning: the distribution's {DISTRIBUTION_UNIT} is running too; it is not this setup's and stays as it is. If it binds "
              "every address on port 53, the platforms' forwarder cannot start: stop it yourself.", file=out)


def install(*, root: Path = Path("/"), environ: dict[str, str] | None = None, run: Run = _run,
            chown: Callable[[Path], None] = lambda p: os.chown(p, 0, 0), which: Callable[[str], str | None] = shutil.which,
            out=None) -> list[str]:
    """Install the helper, its rule and the forwarder. Returns what was done (lines); raises :class:`SetupError`.

    First, before anything is written or installed, it checks that systemd-resolved is active: the forwarder is a resolver drop-in
    for it (``resolved.conf.d``), and without it the setup would install dnsmasq and then fail on its restart."""
    out = out or sys.stdout
    user = _user(dict(os.environ if environ is None else environ))
    rc, text = run(["systemctl", "is-active", RESOLVED_UNIT])
    if rc != 0:
        raise SetupError(f"{RESOLVED_UNIT} is not active on this workstation (systemctl is-active: {text.strip()[:60] or rc}). The "
                         "platform DNS needs systemd-resolved as the resolver. Nothing was installed.")
    done = []
    directory = root / HELPER_DIR
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o755)
    chown(directory)
    _write(directory / HELPER_NAME, HELPER_SOURCE.read_bytes(), 0o755, chown)
    done.append(f"installed the helper /{HELPER_DIR}/{HELPER_NAME} (root, 0755)")
    sudoers = root / SUDOERS
    sudoers.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".thepudding-workstation.", dir=sudoers.parent)  # a name with a dot: sudo ignores it
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(rule(user))
    os.chmod(tmp, 0o440)
    chown(Path(tmp))
    rc, text = run(["visudo", "-cf", tmp])
    if rc != 0:
        os.unlink(tmp)
        raise SetupError(f"visudo refused the rule, nothing was installed for sudo: {text.strip()[:200]}")
    os.replace(tmp, sudoers)
    done.append(f"installed the sudoers rule /{SUDOERS} for {user} (0440): only /{HELPER_DIR}/{HELPER_NAME}")
    _forwarder(root, run, which, chown, done, out)
    for line in done:
        print(line, file=out)
    print("Undo: sudo python3 scripts/installer/workstation_setup.py remove", file=out)
    return done


def remove(*, root: Path = Path("/"), run: Run = _run, out=None) -> list[str]:
    out = out or sys.stdout
    left = sorted(p.name for p in (root / FORWARDER_DIR).glob("thepudding-[0-9]*.conf")) + \
        sorted(p.name for p in (root / "etc/systemd/resolved.conf.d").glob("thepudding-[0-9]*.conf"))
    if left:
        raise SetupError(f"platform DNS files remain ({', '.join(left)}): run `workstation_network.py undo --cluster-env <file>` for "
                         "each platform first (it needs the helper), then remove the setup")
    done = []
    if (root / UNIT).exists():
        run(["systemctl", "disable", "--now", UNIT_NAME])
        (root / UNIT).unlink()
        run(["systemctl", "daemon-reload"])
        done.append(f"stopped and removed {UNIT_NAME} (the dnsmasq package stays)")
    for rel in (SUDOERS, f"{HELPER_DIR}/{HELPER_NAME}"):
        try:
            (root / rel).unlink()
            done.append(f"removed /{rel}")
        except FileNotFoundError:
            pass
    for rel in (HELPER_DIR, FORWARDER_DIR, "etc/thepudding"):
        try:
            (root / rel).rmdir()
        except OSError:
            pass
    for line in done or ["nothing to remove"]:
        print(line, file=out)
    return done


def _resolve_entries(path: Path) -> dict[str, list[str]]:
    """``DNS`` and ``Domains`` of a drop-in's ``[Resolve]`` section (comments dropped, values split on white space)."""
    out: dict[str, list[str]] = {"DNS": [], "Domains": []}
    section = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith("["):
            section = line
        elif section == "[Resolve]" and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            if key in out:
                out[key] += value.split()
    return out
def _answers(run: Run, server: str, domain: str) -> bool:
    """Does ``server`` answer an SOA for ``domain``? (A non-empty answer; an empty one means refused, NXDOMAIN or no answer.)"""
    rc, text = run(["dig", "+short", "+time=2", "+tries=1", f"@{server}", domain, "SOA"])
    return rc == 0 and bool(text.strip())
def _forwarder_ready(root: Path, domain: str) -> list[str]:
    """What is missing of the platform's own files for ``domain`` (both ``thepudding-<N>.conf``, for the same N)."""
    def numbers(directory: Path, wanted) -> set[str]:
        found = set()
        for path in directory.glob("thepudding-[0-9]*.conf"):
            try:
                if wanted(path):
                    found.add(path.stem.removeprefix("thepudding-"))
            except OSError:
                continue
        return found
    resolved = numbers(root / RESOLVED_DIR, lambda p: f"~{domain}" in _resolve_entries(p)["Domains"]
                       and FORWARDER_ADDRESS in _resolve_entries(p)["DNS"])
    forward = numbers(root / FORWARDER_DIR, lambda p: f"server=/{domain}/" in p.read_text(encoding="utf-8"))
    missing = []
    if not forward:
        missing.append(f"no thepudding-<N>.conf in /{FORWARDER_DIR} has server=/{domain}/ (run: sudo -n /{HELPER_DIR}/{HELPER_NAME} "
                       f"dns-forward <N> {domain} 10.<N>.20.25)")
    if not resolved:
        missing.append(f"no thepudding-<N>.conf in /{RESOLVED_DIR} routes ~{domain} to {FORWARDER_ADDRESS} (run: sudo -n "
                       f"/{HELPER_DIR}/{HELPER_NAME} dns-resolve <N> {domain}, after the forwarder answers)")
    return missing
def _put_back(moved: list[tuple[Path, Path]], run: Run) -> None:
    for original, backup in moved:
        shutil.move(str(backup), str(original))
    run(["systemctl", "restart", "systemd-resolved"])
def migrate_legacy_dns(*, root: Path = Path("/"), run: Run = _run, which: Callable[[str], str | None] = shutil.which, out=None) -> list[str]:
    """Move an earlier release's global resolved drop-ins out of the way, only when the forwarder already serves their domains.
    Returns what was done (lines); raises :class:`SetupError` and moves nothing when a precondition fails."""
    out = out or sys.stdout
    directory = root / RESOLVED_DIR
    legacy: list[tuple[Path, list[str], list[str]]] = []
    for path in sorted(directory.glob("*.conf")):
        if path.name.startswith("thepudding-"):
            continue
        try:
            entries = _resolve_entries(path)
        except OSError:
            continue
        servers = [s for s in (d.split("#")[0].split("%")[0] for d in entries["DNS"]) if s and s != FORWARDER_ADDRESS]
        domains = [d[1:] for d in entries["Domains"] if d.startswith("~") and d not in ("~", "~.")]
        if servers and domains:
            legacy.append((path, servers, domains))
        elif servers:
            print(f"left alone: {path} adds the global DNS server {' '.join(servers)[:60]} with no routing domain; decide yourself whether "
                  "it should go (this command only moves files that route a domain)", file=out)
    if not legacy:
        print("nothing to migrate: no earlier release's DNS drop-in in /" + RESOLVED_DIR, file=out)
        return []
    if not which("dig"):
        raise SetupError("dig is needed to check the domains before anything moves (Debian/Ubuntu: bind9-dnsutils; Fedora: bind-utils); "
                         "nothing was moved")
    problems, served = [], []
    for path, servers, domains in legacy:
        for domain in domains:
            if not any(_answers(run, server, domain) for server in servers):
                print(f"{domain}: {' '.join(servers)} no longer answers for it ({path.name}); no forwarder needed", file=out)
                continue
            served.append(domain)
            if not _answers(run, FORWARDER_ADDRESS, domain):
                problems.append(f"{domain} ({path.name}): the forwarder on {FORWARDER_ADDRESS} does not answer for it")
            problems += [f"{domain} ({path.name}): {m}" for m in _forwarder_ready(root, domain)]
    if problems:
        raise SetupError("nothing was moved, the forwarder does not serve every domain of the legacy files yet:\n  - "
                         + "\n  - ".join(problems))
    backup = root / BACKUP_DIR
    backup.mkdir(parents=True, exist_ok=True)
    os.chmod(backup, 0o700)
    moved, done = [], []
    for path, _servers, _domains in legacy:
        target, number = backup / path.name, 0
        while target.exists():
            number += 1
            target = backup / f"{path.name}.{number}"
        shutil.move(str(path), str(target))
        moved.append((path, target))
        done.append(f"moved /{path.relative_to(root)} to /{target.relative_to(root)}")
    rc, text = run(["systemctl", "restart", "systemd-resolved"])
    if rc != 0:
        _put_back(moved, run)
        raise SetupError(f"systemd-resolved did not restart (exit {rc}): {text.strip()[-200:]}; the files are restored")
    silent = [d for d in served if not _answers(run, FORWARDER_ADDRESS, d)]
    if silent:
        _put_back(moved, run)
        raise SetupError(f"after the move the forwarder stopped answering for {', '.join(silent)}; the files are restored")
    done.append("restarted systemd-resolved")
    for line in done:
        print(line, file=out)
    print(f"Rollback: sudo sh -c 'mv /{BACKUP_DIR}/*.conf /{RESOLVED_DIR}/ && systemctl restart systemd-resolved'", file=out)
    return done
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The one-time workstation setup: the root-owned helper, its one sudoers rule and the local DNS forwarder; and the "
                                                 "move of an earlier release's DNS drop-ins.")
    parser.add_argument("action", choices=["install", "remove", "migrate-legacy-dns"])
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        print("workstation_setup: run it with sudo: sudo python3 scripts/installer/workstation_setup.py " + args.action, file=sys.stderr)
        return 2
    try:
        if args.action == "install":
            install()
        elif args.action == "remove":
            remove()
        else:
            migrate_legacy_dns()
    except SetupError as exc:
        print(f"workstation_setup: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
