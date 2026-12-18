"""Filters of the sdn_gateway role.

``sdn_project_vlan_cidrs(prefix, first, last)``: the fewest CIDRs that cover exactly ``<prefix>.<first>.0`` to ``<prefix>.<last>.255``, the address space
of the project VLANs (NET-00 §3), for the standing cross-project forward DROP (tasks/isolation.yml). It refuses a range that would include the
management VLAN (10) or the shared-services VLAN (20). ``scripts/installer/platform_isolation.py`` computes the same list for ``plan``; a test keeps them
equal (tests/installer/test_sdn_gateway_project_isolation_range.py).
"""
from __future__ import annotations
import ipaddress

_PROTECTED = (10, 20)


def sdn_project_vlan_cidrs(prefix, first, last):
    first, last = int(first), int(last)
    if not (0 < first <= last <= 254) or any(first <= v <= last for v in _PROTECTED):
        raise ValueError(f"project VLAN range {first}-{last} must lie in 1-254 and exclude VLANs 10 and 20")
    start = ipaddress.ip_address(f"{prefix}.{first}.0")
    end = ipaddress.ip_address(f"{prefix}.{last}.255")
    return [str(n) for n in ipaddress.summarize_address_range(start, end)]


class FilterModule:
    def filters(self):
        return {"sdn_project_vlan_cidrs": sdn_project_vlan_cidrs}
