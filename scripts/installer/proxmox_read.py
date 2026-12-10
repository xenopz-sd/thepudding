#!/usr/bin/env python3
"""Read-only Proxmox API reads for the apply launcher in local mode (consumer-local-mode LM-REG-02, LM-VLAN-01, LM-INS-02).

Three GET calls, nothing else: the API version, the SDN VNets, and the guests of the cluster with their tags. The API token is read
from the cluster env file by name, sent in the ``Authorization`` header and never logged, returned or put on an argv. Certificate
verification follows the consumer preflight (``consumer_validate_certs: false``: the Proxmox API uses its own self-signed
certificate on a throwaway cluster).

A guest's VMID is ``vlan_id * 1000 + host_index`` (ADR-0022), so the guests of a project VLAN are the VMIDs ``vlan_id * 1000`` to
``vlan_id * 1000 + 999``. The shapes are recorded in ``tests/fixtures/live-shapes/proxmox-*.json``.
"""
from __future__ import annotations
import json
import ssl
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, NamedTuple

import endpoint

__all__ = ["ProxmoxRead", "ProxmoxReadError", "Guest", "project_vlans", "guests_on_vlan", "foreign_guests"]
Transport = Callable[[str, Mapping[str, str]], tuple[int, Any]]
FIRST_PROJECT_VLAN, LAST_PROJECT_VLAN = 100, 254


class ProxmoxReadError(Exception):
    """The API could not be read (no token, no answer, a refusal). The message never holds the token."""


class Guest(NamedTuple):
    vmid: int
    name: str
    tags: tuple[str, ...]


def urllib_transport(url: str, headers: Mapping[str, str]) -> tuple[int, Any]:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # as consumer_validate_certs: false
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=20, context=context) as response:  # noqa: S310 (the cluster's own endpoint)
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ProxmoxReadError(f"the Proxmox API did not answer ({type(exc).__name__})") from None


class ProxmoxRead:
    def __init__(self, env: Mapping[str, str], transport: Transport = urllib_transport):
        self._base = endpoint.canonical_base(env.get("PROXMOX_ENDPOINT") or "")
        self._token = (env.get("PROXMOX_API_TOKEN") or "").strip()
        self._transport = transport

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    def _get(self, path: str) -> Any:
        if not self._base or not self._token:
            raise ProxmoxReadError("PROXMOX_ENDPOINT or PROXMOX_API_TOKEN is not set in the cluster env file")
        status, body = self._transport(f"{self._base}/api2/json{path}", {"Authorization": f"PVEAPIToken={self._token}"})
        if status != 200 or not isinstance(body, dict):
            raise ProxmoxReadError(f"GET {path} answered {status}")
        return body.get("data")

    def version(self) -> str:
        data = self._get("/version") or {}
        return str(data.get("version", ""))

    def vnets(self) -> list[str]:
        return sorted(str(v.get("vnet")) for v in (self._get("/cluster/sdn/vnets") or []) if isinstance(v, dict) and v.get("vnet"))

    def guests(self) -> list[Guest]:
        out = []
        for item in self._get("/cluster/resources?type=vm") or []:
            if not isinstance(item, dict) or "vmid" not in item:
                continue
            tags = tuple(t for t in str(item.get("tags") or "").replace(",", ";").split(";") if t)
            out.append(Guest(int(item["vmid"]), str(item.get("name") or ""), tags))
        return sorted(out)


def project_vlans(vnets: list[str]) -> list[int]:
    """The project VLAN ids that have a VNet on the cluster (``p100`` to ``p254``)."""
    ids = []
    for name in vnets:
        if name.startswith("p") and name[1:].isdigit() and FIRST_PROJECT_VLAN <= int(name[1:]) <= LAST_PROJECT_VLAN:
            ids.append(int(name[1:]))
    return sorted(ids)


def guests_on_vlan(guests: list[Guest], vlan: int) -> list[Guest]:
    return [g for g in guests if vlan * 1000 <= g.vmid <= vlan * 1000 + 999]


def foreign_guests(guests: list[Guest], slug: str) -> list[Guest]:
    """The guests that do not belong to ``slug``: no tag starts with ``proj-<slug>-`` (a guest without such a tag is foreign).

    The slug is matched as a prefix, never parsed out of the tag: the service part may hold hyphens (``proj-shared-zitadel-postgres``).
    """
    prefix = f"proj-{slug}-"
    return [g for g in guests if not any(t.startswith(prefix) for t in g.tags)]
