#!/usr/bin/env python3
"""Pure derivation helpers for the project-consumer-onboarding feature.

Feature: project-consumer-onboarding (design.md "Correctness Properties" →
Properties 3 & 4; "Data Models" → SVC01_Consumer_Root inputs; tasks.md Task 4.1;
Requirements 3.4, 3.5, 3.7).

Two pure derivations the SVC01_Consumer_Root and the orchestrator need:

1. **Per-project DB host IP** — ``cidrhost("10.0.<vlan_id>.0/24", 10 + host_index)``.
2. **Per-project DB Terraform state name** — ``<slug>-db``, which MUST be distinct
   from the ``<slug>-infra`` network-slice state and from every shared-service
   state, and injective in the slug (Requirement 3.5, Property 4).

SHARED-SYMBOL REUSE (testing-strategy.md "Verification Scope").
----------------------------------------------------------------
The host-IP arithmetic is the SAME formula already implemented, tested, and
depended on by the NET-00 / fix-vlan-host-index-collision derivation layer at
``infra/platform-foundation/scripts/netfoundation/derivation.py``
(:func:`netfoundation.derivation.host_ip`, used by ``onboard_project`` and the
derivation + host-index property suites). Per the shared-symbol caveat this module
**reuses** that symbol via :func:`consumer_db_host_ip` rather than forking a second
copy of the ``cidrhost`` arithmetic — a repo-wide ``grep`` for ``host_ip`` /
``from netfoundation`` confirmed the existing callers, and this module adds only
NEW symbols (a thin wrapper + the state-name helper), changing no existing
signature, so no existing caller is affected.

Because ``netfoundation`` lives under ``infra/platform-foundation/scripts`` (not on
``scripts/installer``'s path), this module adds that scripts dir to ``sys.path`` on
import using the same robust idiom the cross-tree tests use
(``infra/tests/test_host_indices_obs.py``). The import is therefore a genuine reuse
of the shared package, not a re-implementation.

Nothing here reads the environment, filesystem, or network; every function is
deterministic and side-effect-free.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Callable, NamedTuple

# --- Reuse the shared netfoundation derivation layer ---------------------
#
# netfoundation lives at infra/platform-foundation/scripts/netfoundation. This
# file is scripts/installer/consumer_derivation.py, so the netfoundation parent
# is parents[2] / "infra" / "platform-foundation" / "scripts". Add it to
# sys.path (idempotently) so ``from netfoundation.derivation import host_ip``
# resolves — the same idiom infra/tests/test_host_indices_obs.py uses.
_NETFOUNDATION_SCRIPTS_DIR = (
    Path(__file__).resolve().parents[2]
    / "infra"
    / "platform-foundation"
    / "scripts"
)
if str(_NETFOUNDATION_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_NETFOUNDATION_SCRIPTS_DIR))

from netfoundation.derivation import (  # noqa: E402  (import after sys.path setup)
    HostAddressExhaustionError,
    host_ip,
)

__all__ = [
    "DERIVED",
    "Derived",
    "derive_auth_method",
    "derive_bucket_name",
    "derive_db_name",
    "derive_db_role",
    "derive_expose_host",
    "derive_kv_path",
    "derive_org_name",
    "derive_policy_name",
    "HostAddressExhaustionError",
    "SVC01_STATE_SUFFIX",
    "NETWORK_SLICE_STATE_SUFFIX",
    "SHARED_SERVICE_STATE_NAMES",
    "consumer_db_host_ip",
    "consumer_db_state_name",
    "network_slice_state_name",
]

#: The SVC01_Consumer_Root state-name suffix. The DB root's GitLab-managed state
#: name is ``<slug>-db`` (Requirement 3.5).
SVC01_STATE_SUFFIX = "-db"

#: The network-slice (``<slug>-infra``) state-name suffix the DB state must never
#: collide with (Requirement 3.5).
NETWORK_SLICE_STATE_SUFFIX = "-infra"

#: Representative shared-service state names the per-project ``<slug>-db`` state
#: must remain distinct from (the shared-services VLAN-20 roots, which use
#: service-scoped state names, never a ``<slug>-db`` form). Used by the property
#: test to assert disjointness; a ``<slug>-db`` name can only collide with one of
#: these if a project's slug were literally one of these service names minus the
#: suffix, which the distinctness proof below rules out structurally.
SHARED_SERVICE_STATE_NAMES = (
    "platform-foundation",
    "svc-01-sql-database",
    "svc-06-identity-provider",
    "svc-07-secrets-manager",
    "svc-09-reverse-proxy",
    "svc-13-ci-runners",
    "svc-14-container-registry",
    "svc-17-18-observability",
)

#: A project slug: lowercase alphanumeric with internal single hyphens (no
#: leading, trailing or doubled hyphen), <=20 chars (PF §4, MC-CAN-03). Reused here to
#: guard the state-name derivation against a malformed slug producing a malformed
#: state name. The same rule as ``consumer_manifest.SLUG_RE`` and
#: ``onboard_project._SLUG_PATTERN``; a parity test keeps the three equal.
_SLUG_RE = re.compile(r"^(?=.{1,20}\Z)[a-z0-9]+(?:-[a-z0-9]+)*\Z")


def consumer_db_host_ip(vlan_id: int, host_index: int, platform_index: int) -> str:
    """Return the per-project DB guest's host IP (Requirement 3.4, Property 3).

    Thin REUSE wrapper over :func:`netfoundation.derivation.host_ip`: the IP is
    ``cidrhost("10.0.<vlan_id>.0/24", 10 + host_index)`` — the exact formula the
    Terraform ``proxmox-compute`` module uses at apply time, and the exact shared
    symbol the NET-00 / host-index layers already implement and test. This
    function does not re-derive the arithmetic; it delegates, so the Python
    derivation stays a single source of truth with the HCL cross-check.

    Args:
        vlan_id: The project's VLAN ID (100+ for a consumer DB; this helper does
            not itself enforce the lower bound — the SVC-01 root's ``vlan_id``
            validation and ``proxmox-compute`` Guard 1 do, Requirement 3.2).
        host_index: Zero-based host index sourced from the Host_Index_Authority
            (Requirement 3.8).
        platform_index: The platform index N of ``10.<N>`` (no default: the caller names its platform).

    Returns:
        The dotted-quad IPv4 string, e.g. ``"10.0.100.10"`` for
        ``(vlan_id=100, host_index=0)``.

    Raises:
        HostAddressExhaustionError: If ``10 + host_index`` exceeds ``.254``
            (surfaced from the shared layer, Requirement 2.6 semantics).
    """
    return host_ip(vlan_id, host_index, platform_index)


def _validate_slug(slug: str) -> str:
    if not isinstance(slug, str) or not _SLUG_RE.match(slug):
        raise ValueError(
            f"slug {slug!r} must be lowercase-hyphenated and <=20 characters "
            f"(matching {_SLUG_RE.pattern!r}) to derive a state name."
        )
    return slug


def consumer_db_state_name(slug: str) -> str:
    """Return the SVC01_Consumer_Root Terraform state name ``<slug>-db`` (Req 3.5).

    The derivation is injective in the slug (two distinct slugs never derive the
    same DB state name, since appending a fixed suffix preserves distinctness)
    and is never equal to the same slug's ``<slug>-infra`` network-slice state
    name (the suffixes ``-db`` and ``-infra`` differ), preserving
    one-state-per-service (Property 4).

    Args:
        slug: The project slug (lowercase-hyphenated, <=20 chars).

    Returns:
        The state name ``"<slug>-db"``.

    Raises:
        ValueError: If ``slug`` is malformed.
    """
    return f"{_validate_slug(slug)}{SVC01_STATE_SUFFIX}"


def network_slice_state_name(slug: str) -> str:
    """Return the network-slice Terraform state name ``<slug>-infra``.

    Provided so the state-name distinctness property can assert
    ``consumer_db_state_name(slug) != network_slice_state_name(slug)`` for every
    slug without hard-coding the suffix in the test (Requirement 3.5, Property 4).

    Args:
        slug: The project slug.

    Returns:
        The state name ``"<slug>-infra"``.

    Raises:
        ValueError: If ``slug`` is malformed.
    """
    return f"{_validate_slug(slug)}{NETWORK_SLICE_STATE_SUFFIX}"


# --- Manifest-derived names (manifest-v2-contract MC-DER-01) ---------------
# One pure function per derived value. Each equals the role default it mirrors; a parity test
# (test_consumer_derivation_parity.py) fails when either side changes alone (MC-DER-03).
# `<sl>` below is the slug with every "-" replaced by "_"; a slug cannot contain "_", so that
# mapping is injective.


def derive_policy_name(slug: str) -> str:
    """``policy-<slug>``: the per-project OpenBao policy (``openbao_project_policy_name``)."""
    return f"policy-{_validate_slug(slug)}"


def derive_kv_path(slug: str) -> str:
    """``secret/data/<slug>``: the KV v2 API form of the project's secret path (MC-CAN-01)."""
    return f"secret/data/{_validate_slug(slug)}"


def derive_org_name(slug: str) -> str:
    """``proj-<slug>``: the ZITADEL organization (``zop_org_name``)."""
    return f"proj-{_validate_slug(slug)}"


def derive_db_name(slug: str) -> str:
    """``<sl>``: the database name (``postgres_db_name``)."""
    return _validate_slug(slug).replace("-", "_")


def derive_db_role(slug: str) -> str:
    """``<sl>_app``: the application database role (``postgres_app_role``)."""
    return derive_db_name(slug) + "_app"


def derive_expose_host(slug: str) -> str:
    """``<slug>``: the default public host label. Unique because slugs are unique in the registry."""
    return _validate_slug(slug)


def derive_bucket_name(slug: str, purpose: str) -> str:
    """``proj-<slug>-<purpose>``: the Garage bucket name (``garage_bp_bucket_prefix``)."""
    return f"proj-{_validate_slug(slug)}-{purpose}"


#: ``app_type`` to ``auth_method`` (``zitadel_provision.VALID_COMBINATIONS``, descriptive forms).
_AUTH_METHOD_BY_APP_TYPE = {"public-spa": "none", "confidential-web": "basic", "api": "jwt-profile"}


def derive_auth_method(app_type: str) -> str:
    """The only valid ``auth_method`` for an ``app_type``."""
    try:
        return _AUTH_METHOD_BY_APP_TYPE[app_type]
    except KeyError:
        raise ValueError(f"unknown app_type {app_type!r}") from None


class Derived(NamedTuple):
    """How the validator derives one field. ``source`` names the input: ``slug`` or a sibling key.

    ``must_equal`` is true when a value written in the manifest has to equal the derived one
    (the field is derivable and not configurable, so a custom value would be silently ignored by
    the roles). ``expose.host`` and ``auth_method`` have their own rules and are not in this class.
    """

    func: Callable[[str], str]
    source: str
    must_equal: bool


#: The registry the schema's ``x-derived`` annotations point into.
DERIVED: dict[str, Derived] = {
    "policy_name": Derived(derive_policy_name, "slug", True),
    "kv_path": Derived(derive_kv_path, "slug", True),
    "org_name": Derived(derive_org_name, "slug", True),
    "db_name": Derived(derive_db_name, "slug", True),
    "db_role": Derived(derive_db_role, "slug", True),
    "expose_host": Derived(derive_expose_host, "slug", False),
    "auth_method": Derived(derive_auth_method, "app_type", False),
}
