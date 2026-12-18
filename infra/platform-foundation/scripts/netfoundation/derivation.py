"""Pure derivation layer for VLAN allocation and IP addressing.

Every function here is deterministic and side-effect-free: given identical
inputs it returns identical outputs, reads no files, touches no network, and
mutates no shared state (Requirement 8.2, Property 8 — Determinism).

The formulas implement the binding scheme in
``NET-00-vlan-ip-addressing-plan.md`` and the feature design's Data Models /
Correctness Properties sections:

- VLAN-ID allocation: ``max(existing, default=99) + 1``; per-project range is
  100-254 inclusive (Requirements 1.4, 1.5, 1.6, 9.1).
- Subnet CIDR: ``10.0.<vlan_id>.0/24`` (Requirement 2.1).
- Gateway: ``10.0.<vlan_id>.1`` (Requirement 2.1).
- Host IP: ``cidrhost("10.0.<vlan_id>.0/24", 10 + index)`` (Requirement 2.3),
  where the ``.2``-``.9`` addresses are deliberately left unallocated
  (Requirement 2.2) by starting host offsets at ``10``.

Exhaustion is always surfaced as a distinct, catchable exception rather than a
wrapped, reused, or out-of-range value (Requirements 2.6, 9.2 —
Properties 9 and 10). The custom exception classes let the property tests in
tasks 5.11 / 5.12 assert on the specific failure mode.

The ``ipaddress`` stdlib module is used for host-IP computation because its
``ip_network(...)[n]`` indexing mirrors Terraform's ``cidrhost()`` semantics
directly (see the constitution's derivation-layer language decision).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

# --- Scheme constants (NET-00 §2-§3) -------------------------------------

#: Lowest per-project VLAN ID. IDs below this are management (10), shared (20),
#: or reserved (30-99) tiers and are never handed out by ``next_vlan_id``.
MIN_PROJECT_VLAN_ID = 100

#: Highest VLAN ID expressible under the single-octet ``10.0.<vlan_id>.0/24``
#: formula. The third octet cannot exceed 254 (255 is the broadcast-ish edge of
#: the second-octet range this scheme reserves), so this is also the ceiling
#: the exhaustion guard enforces (Requirement 9.1).
MAX_PROJECT_VLAN_ID = 254

#: Sentinel used so that an empty registry allocates the first project VLAN:
#: ``max([], default=99) + 1 == 100``.
_VLAN_ALLOCATION_FLOOR = 99

#: First host offset within a subnet. Offsets ``2``-``9`` (i.e. ``.2``-``.9``)
#: are left unallocated to guests in every subnet (Requirement 2.2), so host
#: addressing starts at offset ``10`` -> ``.10``.
FIRST_HOST_OFFSET = 10

#: Largest usable last octet for a host address under the ``/24`` formula.
MAX_HOST_OCTET = 254

#: Proxmox VMID legal band (proxmox-compute-deterministic-vmid, ADR-0022). The
#: Proxmox API accepts VM/LXC IDs in ``100``-``999999999``; the computed scheme
#: (``vlan_id * 1000 + host_index``) always lands well inside this — min 20000
#: (VLAN 20, index 0), max 254244 (VLAN 254, index 244).
MIN_PROXMOX_VMID = 100
MAX_PROXMOX_VMID = 999_999_999

#: One 1000-wide VMID band per VLAN. Because ``host_index`` is bounded 0..244
#: (``< 1000``), each ``vlan_id`` owns a distinct block, so distinct
#: ``(vlan_id, host_index)`` pairs map to distinct VMIDs (collision-free) and the
#: value is reversible by ``// 1000`` / ``% 1000``.
_VMID_VLAN_MULTIPLIER = 1000


class VlanExhaustionError(Exception):
    """Raised when the per-project VLAN-ID space (100-254) is exhausted.

    Surfaced by :func:`next_vlan_id` when the highest recorded ID is already
    at :data:`MAX_PROJECT_VLAN_ID`, so the next sequential ID would fall
    outside the range. The scheme never wraps or reuses an ID
    (Requirement 9.2, Property 9).
    """


class HostAddressExhaustionError(Exception):
    """Raised when a host index would push the address past ``.254``.

    Surfaced by :func:`host_ip` when ``FIRST_HOST_OFFSET + index`` exceeds
    :data:`MAX_HOST_OCTET`. The scheme never wraps, duplicates, or emits an
    out-of-range address (Requirement 2.6, Property 10).
    """


class VmidOutOfBandError(Exception):
    """Raised when a computed/parsed VMID falls outside the legal Proxmox band.

    Surfaced by :func:`proxmox_vmid` when ``host_index`` is outside ``0``-``999``
    (which would make the ``% 1000`` inverse ambiguous) or the result leaves
    ``[100, 999999999]``, and by :func:`parse_vmid` when given a VMID outside
    that band. The VMID scheme never wraps, aliases, or emits an out-of-band ID
    (proxmox-compute-deterministic-vmid Requirements 1.1, 1.2; Properties 1, 2).
    """


def next_vlan_id(existing_ids: Iterable[int]) -> int:
    """Return the next sequential, never-reused VLAN ID.

    The next ID is ``max(existing, default=99) + 1``: strictly greater than
    every recorded ID, at least :data:`MIN_PROJECT_VLAN_ID`, and never equal to
    any recorded ID (Requirements 1.5, 1.6, 9.1; Property 1).

    Args:
        existing_ids: All VLAN IDs ever recorded in the registry, including
            non-contiguous and decommissioned entries. Order does not matter.

    Returns:
        The next VLAN ID to assign, in the range 100-254 inclusive.

    Raises:
        VlanExhaustionError: If the highest recorded ID is already 254, so no
            larger in-range ID exists (Requirement 9.2).
    """
    highest = max(existing_ids, default=_VLAN_ALLOCATION_FLOOR)
    candidate = highest + 1
    if candidate > MAX_PROJECT_VLAN_ID:
        raise VlanExhaustionError(
            "VLAN-ID space exhausted: highest recorded ID is "
            f"{highest}; the next sequential ID {candidate} exceeds the "
            f"maximum {MAX_PROJECT_VLAN_ID}. IDs are never reused or wrapped."
        )
    return candidate


#: The highest platform index: the second octet of 10.<N>.<vlan_id>.<host> (platform-address-plan R1).
MAX_PLATFORM_INDEX = 255


def platform_prefix(platform_index: int) -> str:
    """Return ``10.<N>``, the first two octets of every address of the platform with index ``N`` (platform-address-plan R2).

    N must be an integer from 0 to 255 (not a bool, not a string); 0 is the plan of earlier releases.
    """
    if isinstance(platform_index, bool) or not isinstance(platform_index, int):
        raise TypeError(f"platform_index must be an integer, got {type(platform_index).__name__}")
    if not 0 <= platform_index <= MAX_PLATFORM_INDEX:
        raise ValueError(f"platform_index must be from 0 to {MAX_PLATFORM_INDEX}, got {platform_index}")
    return f"10.{platform_index}"


def platform_block(platform_index: int) -> str:
    """Return ``10.<N>.0.0/16``, the address block of the platform with index ``N``."""
    return f"{platform_prefix(platform_index)}.0.0/16"


def subnet_cidr(vlan_id: int, platform_index: int) -> str:
    """Return the subnet CIDR ``10.<N>.<vlan_id>.0/24`` for a VLAN (Req 2.1; N = 0 by default).

    The third octet recovers the VLAN ID by inspection (Property 2).
    """
    return f"{platform_prefix(platform_index)}.{vlan_id}.0/24"


def gateway_ip(vlan_id: int, platform_index: int) -> str:
    """Return the gateway address ``10.<N>.<vlan_id>.1`` for a VLAN (Req 2.1; N = 0 by default)."""
    return f"{platform_prefix(platform_index)}.{vlan_id}.1"


def host_ip(vlan_id: int, index: int, platform_index: int) -> str:
    """Return the static host IP for the zero-based ``index`` within a VLAN.

    Equivalent to ``cidrhost("10.0.<vlan_id>.0/24", 10 + index)`` — the same
    semantics the Terraform ``proxmox-compute`` module uses at apply time.
    Offset ``10`` maps index ``0`` to ``.10``, leaving ``.2``-``.9``
    unallocated (Requirements 2.2, 2.3; Property 2).

    Args:
        vlan_id: The project's assigned VLAN ID.
        index: Zero-based position of the host within its VLAN's host set.

    Returns:
        The dotted-quad IPv4 address string, e.g. ``"10.0.102.10"``.

    Raises:
        HostAddressExhaustionError: If ``10 + index`` exceeds 254, so the
            address would wrap out of the ``/24`` (Requirement 2.6).
    """
    offset = FIRST_HOST_OFFSET + index
    if offset > MAX_HOST_OCTET:
        raise HostAddressExhaustionError(
            f"Host-address space exhausted for VLAN {vlan_id}: host index "
            f"{index} maps to last octet {offset}, which exceeds the maximum "
            f"{MAX_HOST_OCTET}. Addresses are never wrapped or duplicated."
        )
    network = ipaddress.ip_network(subnet_cidr(vlan_id, platform_index))
    return str(network[offset])


def proxmox_vmid(vlan_id: int, host_index: int) -> int:
    """Return the deterministic Proxmox VMID for a guest (ADR-0022).

    The VMID-side analogue of :func:`host_ip`: it derives the VMID from the SAME
    two stable inputs as the host IP (``vlan_id`` + ``host_index``) via

        ``vmid = vlan_id * 1000 + host_index``

    This is the pure Python mirror of the identical HCL computation in the
    shared ``proxmox-compute`` module's ``locals.tf``; the golden
    ``terraform plan`` cross-check diffs the two so they can never drift
    (proxmox-compute-deterministic-vmid, ADR-0022).

    COLLISION-FREE: ``host_index`` is bounded ``0``-``999`` here (and ``0``-``244``
    in practice, by the module's host-IP-exhaustion guard), so each ``vlan_id``
    owns a distinct 1000-wide band and distinct ``(vlan_id, host_index)`` pairs
    map to distinct VMIDs. REVERSIBLE: :func:`parse_vmid` recovers the inputs.

    Args:
        vlan_id: The guest's VLAN ID (20 for shared, 100-254 for a project).
        host_index: Zero-based position of the guest within its VLAN
            (0-999; the real ceiling is 244 via the host-IP formula).

    Returns:
        The computed VMID, in the legal Proxmox band ``[100, 999999999]``.

    Raises:
        VmidOutOfBandError: If ``host_index`` is outside ``0``-``999`` (the
            ``% 1000`` inverse would be ambiguous) or the computed VMID leaves
            the legal Proxmox band.
    """
    if not isinstance(vlan_id, int) or isinstance(vlan_id, bool) or vlan_id < 0:
        raise ValueError(f"vlan_id must be a non-negative int, got {vlan_id!r}")
    if (
        not isinstance(host_index, int)
        or isinstance(host_index, bool)
        or not (0 <= host_index < _VMID_VLAN_MULTIPLIER)
    ):
        raise VmidOutOfBandError(
            f"host_index {host_index!r} must be an int in 0..{_VMID_VLAN_MULTIPLIER - 1} "
            "so the VMID formula vlan_id*1000 + host_index stays collision-free and "
            "reversible by %/// 1000 (ADR-0022)."
        )
    vmid = vlan_id * _VMID_VLAN_MULTIPLIER + host_index
    if not (MIN_PROXMOX_VMID <= vmid <= MAX_PROXMOX_VMID):
        raise VmidOutOfBandError(
            f"Computed VMID {vmid} (= vlan_id {vlan_id} * {_VMID_VLAN_MULTIPLIER} + "
            f"host_index {host_index}) is outside the legal Proxmox band "
            f"{MIN_PROXMOX_VMID}..{MAX_PROXMOX_VMID} (ADR-0022)."
        )
    return vmid


def parse_vmid(vmid: int) -> dict[str, int]:
    """Recover ``(vlan_id, host_index)`` from a VMID built by :func:`proxmox_vmid`.

    Round-trip inverse of :func:`proxmox_vmid` (ADR-0022, Property 2). The
    decomposition is unambiguous because ``host_index < 1000``:
    ``vlan_id = vmid // 1000`` and ``host_index = vmid % 1000`` — so an operator
    reading ``100001`` recovers VLAN 100, host_index 1 (the direct analogue of
    reading ``10.0.100.11``).

    Args:
        vmid: A VMID produced by :func:`proxmox_vmid`.

    Returns:
        A dict with integer keys ``vlan_id`` and ``host_index``.

    Raises:
        VmidOutOfBandError: If ``vmid`` is outside the legal Proxmox band.
    """
    if not isinstance(vmid, int) or isinstance(vmid, bool):
        raise VmidOutOfBandError(f"vmid must be an int, got {vmid!r}")
    if not (MIN_PROXMOX_VMID <= vmid <= MAX_PROXMOX_VMID):
        raise VmidOutOfBandError(
            f"vmid {vmid} is outside the legal Proxmox band "
            f"{MIN_PROXMOX_VMID}..{MAX_PROXMOX_VMID}; it was not produced by the "
            "proxmox_vmid scheme (ADR-0022)."
        )
    return {
        "vlan_id": vmid // _VMID_VLAN_MULTIPLIER,
        "host_index": vmid % _VMID_VLAN_MULTIPLIER,
    }

# --- Hostname / tag construction and input guards (task 5.2) -------------
#
# These extend the pure derivation layer with the hostname and Proxmox-tag
# conventions (NET-00 §4, PF §4) and the three input guards enumerated in the
# design's Error Handling table. Like everything above, they are deterministic
# and side-effect-free: they validate and transform their arguments and touch
# no files, network, or shared state.
#
# The hostname convention (`<svc-code>[-<component>]-<vlan_id>-<instance>`) and
# the tag convention (`proj-<slug>-<service>`) are DELIBERATELY DISTINCT and
# not derivable from one another (Requirement 3.4, Property 4): the hostname is
# machine-facing and VLAN-correlated, keyed to the stable catalog slot number;
# the tag is human-facing and slug-correlated. A technology swap within a
# service slot changes neither.

import re

#: The management VLAN (NET-00 §2). No guest VM/LXC may be placed on it; a
#: request to do so is rejected before any resource is created (Requirement 1.7,
#: Property 5).
MANAGEMENT_VLAN_ID = 10

#: Lowest and highest ``<instance>`` replica counter values. The counter is a
#: zero-padded two-digit number in ``01``-``99`` (Requirement 3.1).
MIN_INSTANCE = 1
MAX_INSTANCE = 99

#: A catalog service code: the stable ``SVC-NN`` slot rendered lowercase with
#: no hyphen, e.g. ``svc01``, ``svc14`` (Requirement 3.1, 3.5).
_SVC_CODE_RE = re.compile(r"^svc\d{2,}$")

#: A NON-CATALOG role code (ADR-0021): a lowercase role name starting with a
#: letter (e.g. ``workload``) that is NOT itself a catalog ``svcNN`` form. This
#: mirrors the ``proxmox-compute`` module's ``role_code`` validation exactly
#: (``variables.tf``: ``^[a-z][a-z0-9]*$`` AND not ``^svc[0-9]{2}$``) so the
#: Python derivation and the HCL contract agree on what a valid role code is.
_ROLE_CODE_RE = re.compile(r"^[a-z][a-z0-9]*$")

#: A hostname component / service / slug token: lowercase alphanumeric with
#: internal hyphens permitted, but no leading/trailing hyphen and no other
#: punctuation. Used for the optional ``<component>`` field and for the tag's
#: ``<slug>`` / ``<service>`` fields.
_TOKEN_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: A dotted-quad IPv4 literal, used only to detect and reject operator-supplied
#: addresses (Requirement 2.4). Kept intentionally permissive on octet ranges —
#: any string that *looks like* an IPv4 literal is rejected, whether or not it
#: is strictly valid, so a near-miss like ``10.0.999.1`` is still refused.
_IPV4_LITERAL_RE = re.compile(r"^\s*\d{1,3}(?:\.\d{1,3}){3}\s*$")


class ManagementVlanPlacementError(Exception):
    """Raised when a guest is requested on the Management_VLAN (VLAN 10).

    Surfaced by :func:`reject_management_vlan` (and, at apply time, the
    ``proxmox-compute`` module precondition). No interface is created
    (Requirement 1.7, Property 5).
    """


class OperatorIpLiteralError(Exception):
    """Raised when an operator supplies an IPv4 literal as a host address.

    Host addresses are derived solely from the ``cidrhost`` formula
    (:func:`host_ip`); an operator-supplied literal is rejected rather than
    honored (Requirement 2.4, Property 6).
    """


class HostnameCollisionError(Exception):
    """Raised when two hosts within a single VLAN resolve to the same hostname.

    Surfaced by :func:`assert_unique_hostnames`. A colliding set is rejected
    rather than silently producing a duplicate (Requirement 3.6, Property 3).
    """


class HostIndexCollisionError(Exception):
    """Raised when two guests within a single VLAN share the same host index.

    Surfaced by :func:`assert_unique_host_indices`. On a Shared_VLAN (one
    populated by more than one independent Terraform root — VLAN 20 today, any
    project VLAN running >1 service root), two guests computing the same
    ``host_index`` resolve via ``cidrhost("10.0.<vlan_id>.0/24", 10 + index)``
    to the *same* host IP — a Collision. A colliding set is rejected rather
    than silently provisioning two guests on one IP
    (fix-vlan-host-index-collision Requirements 1.1, 1.2; Property 1).
    """


def _validate_instance(instance: int) -> str:
    """Validate and zero-pad a replica counter to two digits (Req 3.1, 3.3)."""
    if not isinstance(instance, int) or isinstance(instance, bool):
        raise ValueError(f"instance must be an int, got {instance!r}")
    if not (MIN_INSTANCE <= instance <= MAX_INSTANCE):
        raise ValueError(
            f"instance {instance} out of range; must be "
            f"{MIN_INSTANCE}-{MAX_INSTANCE} inclusive (rendered as 2 digits)."
        )
    return f"{instance:02d}"


def hostname(
    svc_code: str,
    vlan_id: int,
    instance: int = 1,
    component: str | None = None,
) -> str:
    """Construct a machine-facing hostname (NET-00 §4, Requirements 3.1-3.3).

    Produces ``<svc-code>-<vlan_id>-<instance>``, or
    ``<svc-code>-<component>-<vlan_id>-<instance>`` when ``component`` is given
    (Requirement 3.2). ``<instance>`` is a zero-padded two-digit counter that a
    singleton sets to ``01`` (Requirement 3.3).

    The result is the round-trip inverse of :func:`parse_hostname`.

    Args:
        svc_code: Catalog slot rendered lowercase with no hyphen, e.g.
            ``svc01`` (Requirements 3.1, 3.5).
        vlan_id: The host's numeric VLAN ID.
        instance: Replica counter in 1-99; defaults to 1 -> ``01``.
        component: Optional lowercase component name for a catalog line item
            that deploys more than one distinct service (Requirement 3.2).

    Returns:
        The constructed hostname string.

    Raises:
        ValueError: If ``svc_code``, ``component``, ``vlan_id``, or ``instance``
            is malformed / out of range.
    """
    if not isinstance(svc_code, str) or not _SVC_CODE_RE.match(svc_code):
        raise ValueError(
            f"svc_code {svc_code!r} must match 'svc' + digits (e.g. 'svc01'), "
            "lowercase with no hyphen (Requirement 3.1/3.5)."
        )
    if not isinstance(vlan_id, int) or isinstance(vlan_id, bool) or vlan_id < 0:
        raise ValueError(f"vlan_id must be a non-negative int, got {vlan_id!r}")
    instance_str = _validate_instance(instance)
    if component is not None:
        if not isinstance(component, str) or not _TOKEN_RE.match(component):
            raise ValueError(
                f"component {component!r} must be lowercase alphanumeric with "
                "internal hyphens only (no leading/trailing hyphen)."
            )
        return f"{svc_code}-{component}-{vlan_id}-{instance_str}"
    return f"{svc_code}-{vlan_id}-{instance_str}"


def role_hostname(
    role_code: str,
    vlan_id: int,
    instance: int = 1,
    component: str | None = None,
) -> str:
    """Construct a NON-CATALOG role-code hostname (ADR-0021, NET-00 §4 analogue).

    A per-project consumer workload guest (and any other non-catalog, role-named
    guest) occupies no catalog ``SVC-NN`` slot, so its machine-facing hostname is
    keyed on a stable **role code** (e.g. ``workload``) rather than an
    ``svc_code``. The produced name follows the SAME positional convention as
    :func:`hostname` — ``<role_code>-<vlan_id>-<instance>`` (or
    ``<role_code>-<component>-<vlan_id>-<instance>``) — so it slots into the
    ``<identity>[-<component>]-<vlan_id>-<instance>`` form the ``proxmox-compute``
    module builds in ``locals.tf`` and Guard 3 accepts.

    This is a deliberate EXTENSION of the stable hostname abstraction for the
    role-code identity (ADR-0021), not a fork of the formula: it reuses the exact
    instance-padding / component rules of :func:`hostname`, differing only in
    that the leading segment is a validated ``role_code`` (``^[a-z][a-z0-9]*$``,
    and never a catalog ``svcNN`` — that belongs in :func:`hostname`). The role
    code is swap-stable (keyed on the role, never a technology), exactly as
    ``svc_code`` is keyed on the stable catalog slot.

    Args:
        role_code: A lowercase role name, e.g. ``workload`` (ADR-0021). Must not
            be a catalog ``svcNN`` form (use :func:`hostname` for those).
        vlan_id: The host's numeric VLAN ID.
        instance: Replica counter in 1-99; defaults to 1 -> ``01``.
        component: Optional lowercase component name, same semantics as
            :func:`hostname`.

    Returns:
        The constructed role-code hostname, e.g. ``workload-100-01``.

    Raises:
        ValueError: If ``role_code``, ``component``, ``vlan_id``, or ``instance``
            is malformed / out of range, or if ``role_code`` is a catalog
            ``svcNN`` form (which must use :func:`hostname`).
    """
    if not isinstance(role_code, str) or not _ROLE_CODE_RE.match(role_code):
        raise ValueError(
            f"role_code {role_code!r} must be a lowercase role name matching "
            "'^[a-z][a-z0-9]*$' (e.g. 'workload'), per ADR-0021."
        )
    if _SVC_CODE_RE.match(role_code):
        raise ValueError(
            f"role_code {role_code!r} is a catalog 'svcNN' form; a catalog slot "
            "belongs in svc_code via hostname(), not role_hostname() (ADR-0021)."
        )
    if not isinstance(vlan_id, int) or isinstance(vlan_id, bool) or vlan_id < 0:
        raise ValueError(f"vlan_id must be a non-negative int, got {vlan_id!r}")
    instance_str = _validate_instance(instance)
    if component is not None:
        if not isinstance(component, str) or not _TOKEN_RE.match(component):
            raise ValueError(
                f"component {component!r} must be lowercase alphanumeric with "
                "internal hyphens only (no leading/trailing hyphen)."
            )
        return f"{role_code}-{component}-{vlan_id}-{instance_str}"
    return f"{role_code}-{vlan_id}-{instance_str}"


def parse_hostname(name: str) -> dict[str, object]:
    """Recover the components of a hostname built by :func:`hostname`.

    Round-trip inverse of :func:`hostname` (Requirement 3.1, Property 3).
    Parsing is unambiguous because the fields are read from the right: the last
    dash-separated field is the two-digit ``instance``, the next is the numeric
    ``vlan_id``, the first is ``svc_code``, and anything in between (rejoined
    with hyphens) is the optional ``component``. ``svc_code`` never contains a
    hyphen (Requirement 3.1), so this decomposition is well-defined.

    Args:
        name: A hostname produced by :func:`hostname`.

    Returns:
        A dict with keys ``svc_code`` (str), ``component`` (str or ``None``),
        ``vlan_id`` (int), and ``instance`` (int).

    Raises:
        ValueError: If ``name`` does not match the hostname convention.
    """
    if not isinstance(name, str):
        raise ValueError(f"hostname must be a str, got {name!r}")
    parts = name.split("-")
    if len(parts) < 3:
        raise ValueError(
            f"hostname {name!r} does not match "
            "'<svc-code>[-<component>]-<vlan_id>-<instance>'."
        )
    svc_code, *middle, vlan_str, instance_str = parts
    if not _SVC_CODE_RE.match(svc_code):
        raise ValueError(f"hostname {name!r}: leading field {svc_code!r} is not a svc-code.")
    if not (vlan_str.isdigit() and instance_str.isdigit()):
        raise ValueError(
            f"hostname {name!r}: vlan_id / instance fields must be numeric."
        )
    if len(instance_str) != 2:
        raise ValueError(
            f"hostname {name!r}: instance field {instance_str!r} must be two digits."
        )
    component = "-".join(middle) if middle else None
    if component is not None and not _TOKEN_RE.match(component):
        raise ValueError(f"hostname {name!r}: component {component!r} is malformed.")
    vlan_id = int(vlan_str)
    instance = int(instance_str)
    if not (MIN_INSTANCE <= instance <= MAX_INSTANCE):
        raise ValueError(
            f"hostname {name!r}: instance {instance} out of range 1-99."
        )
    return {
        "svc_code": svc_code,
        "component": component,
        "vlan_id": vlan_id,
        "instance": instance,
    }


def platform_tag(platform_index: int) -> str:
    """The platform tag every guest carries, ``thepudding-n<N>`` (the platform teardown counts the guests with it)."""
    if not isinstance(platform_index, int) or isinstance(platform_index, bool) or not 0 <= platform_index <= 255:
        raise ValueError(f"platform_index must be an int 0..255, got {platform_index!r}")
    return f"thepudding-n{platform_index}"


def proxmox_tag(slug: str, service: str) -> str:
    """Construct the human-facing Proxmox ``tags`` value ``proj-<slug>-<service>``.

    This is a DISTINCT convention from :func:`hostname` and is neither equal to
    nor derived from a hostname (Requirement 3.4, Property 4): it is keyed on
    the project slug and service name, whereas the hostname is keyed on the
    stable catalog slot number and VLAN ID.

    Args:
        slug: The project slug (lowercase-hyphenated, PF §4).
        service: The service name.

    Returns:
        The tag string ``proj-<slug>-<service>``.

    Raises:
        ValueError: If ``slug`` or ``service`` is malformed.
    """
    if not isinstance(slug, str) or not _TOKEN_RE.match(slug):
        raise ValueError(
            f"slug {slug!r} must be lowercase alphanumeric with internal "
            "hyphens only (no leading/trailing hyphen)."
        )
    if not isinstance(service, str) or not _TOKEN_RE.match(service):
        raise ValueError(
            f"service {service!r} must be lowercase alphanumeric with internal "
            "hyphens only (no leading/trailing hyphen)."
        )
    return f"proj-{slug}-{service}"


def reject_management_vlan(vlan_id: int) -> int:
    """Reject a guest placement on the Management_VLAN (Requirement 1.7).

    A management-VLAN placement is refused *before* any resource is created,
    with a distinct exception the property tests can assert on (Property 5).
    Any other VLAN ID is accepted and returned unchanged.

    Args:
        vlan_id: The target VLAN ID for a guest interface.

    Returns:
        ``vlan_id`` unchanged, when it is not the management VLAN.

    Raises:
        ManagementVlanPlacementError: If ``vlan_id`` is the management VLAN (10).
    """
    if vlan_id == MANAGEMENT_VLAN_ID:
        raise ManagementVlanPlacementError(
            f"Management-VLAN placement violation: VLAN {MANAGEMENT_VLAN_ID} "
            "carries Proxmox host/corosync/API traffic only; no guest VM or "
            "LXC interface may be attached to it (NET-00 §2, Requirement 1.7)."
        )
    return vlan_id


def reject_ip_literal(value: object) -> None:
    """Reject an operator-supplied IPv4 literal offered as a host address.

    Host addresses are derived solely from :func:`host_ip` / the ``cidrhost``
    formula; an operator-supplied literal is refused (Requirement 2.4,
    Property 6). Non-IP-literal values pass through without error (this guard
    only rejects address literals, not every free-form string).

    Args:
        value: A candidate host-address value from operator input.

    Raises:
        OperatorIpLiteralError: If ``value`` is an IPv4 dotted-quad literal.
    """
    if isinstance(value, str) and _IPV4_LITERAL_RE.match(value):
        raise OperatorIpLiteralError(
            f"Operator-supplied IP literal {value.strip()!r} is rejected; host "
            "addresses are computed from the cidrhost formula only "
            "(NET-00 §3, Requirement 2.4)."
        )


def assert_unique_hostnames(hostnames: Iterable[str]) -> None:
    """Assert that a set of hosts within a VLAN have distinct hostnames.

    A colliding set is rejected rather than allowed to produce a duplicate
    (Requirement 3.6, Property 3). Intended to be called with all hostnames
    scheduled within a single VLAN.

    Args:
        hostnames: The hostnames to check for within-VLAN uniqueness.

    Raises:
        HostnameCollisionError: If any hostname appears more than once.
    """
    seen: set[str] = set()
    duplicates: set[str] = set()
    for name in hostnames:
        if name in seen:
            duplicates.add(name)
        seen.add(name)
    if duplicates:
        collided = ", ".join(sorted(duplicates))
        raise HostnameCollisionError(
            f"Hostname collision within a VLAN: {collided} appears more than "
            "once. Each host must have a unique hostname within its VLAN "
            "(Requirement 3.6)."
        )


def assert_unique_host_indices(vlan_id: int, indices: Iterable[int]) -> None:
    """Assert that the guests on a single VLAN have distinct host indices.

    On a Shared_VLAN each independent Terraform root picks its own
    ``host_index`` with no shared counter, so two roots can both land on the
    same index and thus the same host IP
    (``cidrhost("10.0.<vlan_id>.0/24", 10 + index)``). A colliding set is
    rejected rather than allowed to silently provision two guests on one IP
    (fix-vlan-host-index-collision Requirements 1.1, 1.2; Property 1). Intended
    to be called with all host indices allocated within a single VLAN, drawn
    from the per-VLAN Host_Index_Authority ledger.

    The guard depends only on the set's contents, not on iteration order or
    call count: it reaches the same accept/reject verdict (and reports the same
    colliding index) for any permutation of ``indices`` (Property 3).

    Args:
        vlan_id: The VLAN whose host indices are being checked (named in the
            error message so the collision is attributable before any apply).
        indices: The host indices allocated within that VLAN.

    Raises:
        HostIndexCollisionError: If any host index appears more than once,
            naming the VLAN and the repeated index.
    """
    seen: set[int] = set()
    duplicates: set[int] = set()
    for index in indices:
        if index in seen:
            duplicates.add(index)
        seen.add(index)
    if duplicates:
        collided = ", ".join(str(i) for i in sorted(duplicates))
        raise HostIndexCollisionError(
            f"Host-index collision on VLAN {vlan_id}: index {collided} is "
            "assigned to more than one guest. Each guest on a VLAN must have a "
            "unique host index, since two guests sharing an index resolve to "
            "the same host IP (fix-vlan-host-index-collision Requirement 1.2)."
        )


def assigned_host_index(
    ledger: dict[int, Iterable[dict[str, object]]],
    vlan_id: int,
    guest_key: object,
) -> int:
    """Return a guest's own ``host_index`` on a VLAN, from the parsed ledger.

    The per-root *assigned-index* read view (design §Data Models two-view
    discipline): a root asks "what is *my* host_index on VLAN N?" and gets the
    value it threads into ``proxmox-compute``'s ``host_index`` input.

    Pure and side-effect-free: it reads only the already-parsed ``ledger``
    structure passed in and touches no file, network, or shared state — the
    file read itself lives in the thin reader layer, exactly as ``projects.yaml``
    parsing does.

    Args:
        ledger: The parsed Host_Index_Authority, a dict keyed by ``vlan_id``;
            each value is a list of entries, each carrying a stable guest key
            under ``"guest_key"`` and an integer ``host_index`` under
            ``"host_index"``.
        vlan_id: The VLAN to look the guest up on.
        guest_key: The stable machine-facing key identifying the guest.

    Returns:
        The guest's ``host_index`` on that VLAN.

    Raises:
        KeyError: If the VLAN is absent from the ledger, or no entry on that
            VLAN matches ``guest_key`` (fail closed rather than default to a
            colliding 0).
    """
    if vlan_id not in ledger:
        raise KeyError(
            f"VLAN {vlan_id} is absent from the host-index ledger; no "
            f"host_index can be derived for guest {guest_key!r}."
        )
    for entry in ledger[vlan_id]:
        if entry["guest_key"] == guest_key:
            return int(entry["host_index"])  # type: ignore[call-overload]
    raise KeyError(
        f"Guest {guest_key!r} has no host-index entry on VLAN {vlan_id} in the "
        "host-index ledger."
    )


def peer_host_indices(
    ledger: dict[int, Iterable[dict[str, object]]],
    vlan_id: int,
    guest_key: object,
) -> list[int]:
    """Return the sorted host indices of all OTHER guests on a VLAN.

    The per-VLAN *peer-set* read view (design §Data Models two-view
    discipline): a root asks "what are *all* host indices on VLAN N other than
    mine?" and gets the set it threads into ``proxmox-compute``'s
    ``peer_host_indices`` input, where the ``!contains(peer, self)``
    precondition fails closed on a cross-guest collision.

    The result equals the set of all host indices allocated on that VLAN minus
    the named guest's own index, so a guest is never its own peer (Property 2).
    Pure and side-effect-free: reads only the passed-in ``ledger`` structure.

    Args:
        ledger: The parsed Host_Index_Authority, keyed by ``vlan_id`` (see
            :func:`assigned_host_index`).
        vlan_id: The VLAN whose peer set is being derived.
        guest_key: The stable key of the guest whose own index is excluded.

    Returns:
        The sorted list of every other guest's ``host_index`` on that VLAN.
        An empty list when the guest is the VLAN's sole occupant.

    Raises:
        KeyError: If the VLAN is absent from the ledger, or no entry on that
            VLAN matches ``guest_key``.
    """
    if vlan_id not in ledger:
        raise KeyError(
            f"VLAN {vlan_id} is absent from the host-index ledger; no peer set "
            f"can be derived for guest {guest_key!r}."
        )
    entries = list(ledger[vlan_id])
    if not any(entry["guest_key"] == guest_key for entry in entries):
        raise KeyError(
            f"Guest {guest_key!r} has no host-index entry on VLAN {vlan_id} in "
            "the host-index ledger."
        )
    return sorted(
        int(entry["host_index"])  # type: ignore[call-overload]
        for entry in entries
        if entry["guest_key"] != guest_key
    )
