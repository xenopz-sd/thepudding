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
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Sequence

__all__ = ["DiscoverError", "Ssh", "choose_node", "choose_datastore", "choose_template_storage", "choose_template", "newest_default",
           "admin_source_cidr", "choose_ssh_key", "merge_env_text", "discover", "DEFAULT_PACKAGE"]
DEFAULT_PACKAGE = "debian-12-standard"
ENV_MODE = 0o600
Runner = Callable[[Sequence[str], Mapping[str, str] | None], tuple[int, str]]


class DiscoverError(Exception):
    """The wizard cannot continue. ``command`` is what the user can run instead, when there is one."""

    def __init__(self, message: str, command: str = ""):
        super().__init__(message)
        self.command = command


def subprocess_runner(argv: Sequence[str], env: Mapping[str, str] | None = None) -> tuple[int, str]:
    proc = subprocess.run(list(argv), capture_output=True, text=True, check=False, env=None if env is None else dict(env),  # noqa: S603
                          stdin=subprocess.DEVNULL, timeout=900)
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
             ask_password: Callable[[str], str] | None = None, ssh_dir: Path | None = None, out=None) -> dict[str, str]:
    """Discover, write ``env_file`` (0600) and return the values written. Raises :class:`DiscoverError`."""
    import getpass

    import cluster_env

    out = out or sys.stdout
    ask_password = ask_password or getpass.getpass
    cluster_env.resolve_platform_domain({"PLATFORM_DOMAIN": domain})  # fail early on a bad domain
    key = choose_ssh_key(ssh_key, ssh_dir or Path.home() / ".ssh")
    ssh = Ssh(host, key, ssh_options, runner)
    if not ssh.works():
        print(f"The host does not accept the key {key} yet. It is installed once with the root password (not stored).", file=out)
        if not ssh.copy_id(ask_password(f"root password of {host}: ")) or not ssh.works():
            raise DiscoverError("The SSH key could not be installed.", command=f"ssh-copy-id -i {key} root@{host}")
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
    cidr = admin_source_cidr(json.loads(route or "[]") if rc == 0 else [])
    values = {"PROXMOX_ENDPOINT": f"https://{host}:8006", "PROXMOX_HOST_LAN_IP": host, "PROXMOX_NODE_NAME": node,
              "PROXMOX_DATASTORE_ID": datastore, "PROXMOX_TEMPLATE_STORAGE": template_storage, "PROXMOX_LXC_TEMPLATE": template,
              "PROXMOX_SSH_PUBLIC_KEY_FILE": key, "ADMIN_SOURCE_CIDR": cidr, "PLATFORM_DOMAIN": domain,
              "PLATFORM_ENVIRONMENT": environment, "REGISTRATION_MODE": mode}
    cluster_env.resolve_platform_environment(values)
    cluster_env.resolve_registration_mode(values)
    existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    _write(env_file, merge_env_text(existing, values))
    for k, v in values.items():
        print(f"  {k}={v}", file=out)
    print(f"Wrote {env_file} (mode 0600). No API token yet: the first `apply --install-missing` creates it.", file=out)
    return values
