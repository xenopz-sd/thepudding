#!/usr/bin/env python3
"""The cross-project isolation rule: what it must cover, and how a live rule set compares (platform-address-plan, security fix).

Per-project VLANs are 100 to 254 and address as ``10.0.<vlan_id>.0/24`` (NET-00 §3). The standing forward DROP written by the ``sdn_gateway`` role
(``tasks/isolation.yml``) must cover every project VLAN and never the management VLAN (10) or the shared-services VLAN (20), which is the sanctioned
meeting point. The role computes the same list with its filter ``sdn_project_vlan_cidrs``; a test keeps the two equal.

Pure functions; no network. ``isolation_state`` reads the rule list that ``GET /cluster/firewall/rules`` returns.
"""
from __future__ import annotations
import ipaddress
from typing import Any, Iterable, Mapping

__all__ = ["FIRST_PROJECT_VLAN", "LAST_PROJECT_VLAN", "XPROJ_COMMENT", "project_vlan_cidrs", "isolation_state"]

FIRST_PROJECT_VLAN, LAST_PROJECT_VLAN = 100, 254
#: The managed comment of the rule (must equal ``sdn_gateway_iso_deny_xproj_comment`` in ``tasks/isolation.yml``).
XPROJ_COMMENT = "sdn_gateway: DENY cross-project VLAN -> VLAN (managed)"
_PROTECTED = (10, 20)


def project_vlan_cidrs(prefix: str, first: int = FIRST_PROJECT_VLAN, last: int = LAST_PROJECT_VLAN) -> list[str]:
    """The fewest CIDRs that cover exactly ``<prefix>.<first>.0`` to ``<prefix>.<last>.255``. Refuses a range that would include VLAN 10 or 20."""
    first, last = int(first), int(last)
    if not (0 < first <= last <= 254) or any(first <= v <= last for v in _PROTECTED):
        raise ValueError(f"project VLAN range {first}-{last} must lie in 1-254 and exclude VLANs 10 and 20")
    start = ipaddress.ip_address(f"{prefix}.{first}.0")
    end = ipaddress.ip_address(f"{prefix}.{last}.255")
    return [str(n) for n in ipaddress.summarize_address_range(start, end)]


def _cidrs(value: Any) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def isolation_state(rules: Iterable[Mapping[str, Any]] | None, prefix: str) -> dict[str, Any]:
    """``update`` (the managed rule covers something else), ``none`` (it covers exactly the desired set), ``absent`` (no managed rule) or ``unknown``.

    Order inside the source and destination lists is not drift."""
    desired = project_vlan_cidrs(prefix)
    if rules is None:
        return {"state": "unknown", "current": None, "desired": desired}
    rule = next((r for r in rules if isinstance(r, Mapping) and r.get("comment") == XPROJ_COMMENT), None)
    if rule is None:
        return {"state": "absent", "current": None, "desired": desired}
    source, dest = _cidrs(rule.get("source")), _cidrs(rule.get("dest"))
    same = set(source) == set(desired) and set(dest) == set(desired) and str(rule.get("action", "")).upper() == "DROP"
    current = source if source == dest or set(source) == set(dest) else sorted(set(source) | set(dest))
    return {"state": "none" if same else "update", "current": current, "desired": desired}
