"""The known_hosts file of a platform guest (fix MR !264: a teardown left the guests' host keys in ~/.ssh/known_hosts).

A guest at ``10.<N>.x.y`` keeps its SSH host keys in its platform's own file ``~/.ssh/known_hosts.d/thepudding-<N>``: the
``known_hosts_refresh`` role writes them there, the managed ``Host 10.<N>.*`` block of ``~/.ssh/config`` and the inventories'
``ansible_ssh_common_args`` (``ansible/inventory/group_vars/all.yml``) name it, and the platform's teardown removes it. Every ssh call the
launcher makes to a guest names it too, so it works without the ``~/.ssh/config`` block. Any other address keeps ssh's default.
"""
from __future__ import annotations

import re

__all__ = ["known_hosts_file", "known_hosts_options"]
_GUEST = re.compile(r"^(?:[^@]+@)?10\.(\d{1,3})\.\d{1,3}\.\d{1,3}$")


def known_hosts_file(address: str) -> str | None:
    """``~/.ssh/known_hosts.d/thepudding-<N>`` for a guest address (``user@`` allowed), else ``None``. ssh expands the tilde."""
    m = _GUEST.match(address.strip())
    return f"~/.ssh/known_hosts.d/thepudding-{int(m.group(1))}" if m else None


def known_hosts_options(address: str) -> list[str]:
    """The ssh options that name the guest's known_hosts file, or ``[]`` for another address."""
    path = known_hosts_file(address)
    return ["-o", f"UserKnownHostsFile={path}"] if path else []
