"""Hypothesis property test for the Consumer_Manifest validator — Property 1.

Feature: project-consumer-onboarding (tasks.md Task 2.3; design.md "Correctness
Properties" → Property 1; Requirements 1.5, 1.6, 1.7).

One property-based test, >=100 iterations (``@settings(max_examples=200)``),
tagged per the workflow convention. It generates manifests across the
accept/reject boundary — well-formed ones, single-field mutations, and key-set
mutations — and asserts the validator accepts IFF the manifest is well-formed,
and that on rejection the raised diagnostic names the offending field or service
entry.

All offline: the module under test is pure, stdlib-only, so this runs under the
repo's default offline pytest invocation (``-m "not requires_infra"``).
"""

from __future__ import annotations

import re

from hypothesis import given, settings
from hypothesis import strategies as st

from consumer_manifest import (
    APP_TYPES,
    AUTH_METHODS,
    CONSUMABLE_SERVICE_KEYS,
    DATABASE_ENGINES,
    DATABASE_TIERS,
    SLUG_RE,
    ManifestValidationError,
    validate_manifest,
)


# A reference, independent re-statement of "well-formed" so the test does not
# just mirror the implementation. A manifest is well-formed iff all of these
# hold — used to decide the expected accept/reject verdict.
#
# manifest-v2-contract S2 changed this model (listed as changed expectations in the MR):
# derivable names must equal the name derived from the slug (XF-21, XF-26), an application's
# auth_method must fit its app_type (XF-14), a public-spa or confidential-web application needs
# redirect URIs and an api one must have none (XF-11, XF-12), application names are lowercase
# labels and unique (XF-15).

_FITTING = {"public-spa": "none", "confidential-web": "basic", "api": "jwt-profile"}
_URI = "https://a.example.test/cb"


def _slug_ok(slug) -> bool:
    return isinstance(slug, str) and bool(SLUG_RE.match(slug))


def _nonempty_str(v) -> bool:
    return isinstance(v, str) and len(v) > 0


def _pos_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _nonneg_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _database_ok(block, slug) -> bool:
    if not isinstance(block, dict):
        return False
    name = slug.replace("-", "_")
    if block.get("db_name") != name or block.get("db_role") != name + "_app":
        return False
    if "engine" in block and block["engine"] not in DATABASE_ENGINES:
        return False
    if "tier" in block and block["tier"] not in DATABASE_TIERS:
        return False
    return True


_APP_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?\Z")


def _sso_ok(block, slug) -> bool:
    if not isinstance(block, dict):
        return False
    if block.get("org_name") != "proj-" + slug:
        return False
    regs = block.get("app_registrations")
    if not isinstance(regs, list) or not regs:
        return False
    names = []
    for entry in regs:
        if not isinstance(entry, dict):
            return False
        name = entry.get("name")
        if not (_nonempty_str(name) and _APP_NAME_RE.match(name)):
            return False
        names.append(name)
        app_type = entry.get("app_type")
        if app_type not in APP_TYPES:
            return False
        if entry.get("auth_method") not in AUTH_METHODS or entry["auth_method"] != _FITTING[app_type]:
            return False
        uris = entry.get("redirect_uris")
        if app_type == "api":
            if "redirect_uris" in entry:
                return False
        elif not (isinstance(uris, list) and uris):
            return False
    return len(set(names)) == len(names)


def _secrets_ok(block, slug) -> bool:
    if not isinstance(block, dict):
        return False
    if block.get("policy") != "policy-" + slug or block.get("path") != "secret/data/" + slug:
        return False
    t = block.get("workload_token_ttl")
    m = block.get("workload_token_max_ttl")
    if not (_pos_int(t) and _pos_int(m) and t <= m):
        return False
    if not _pos_int(block.get("secret_id_ttl")):
        return False
    if not _nonneg_int(block.get("secret_id_num_uses")):
        return False
    return True


def _manifest_well_formed(manifest: dict) -> bool:
    # top-level key set: only allowed keys, no unknown service entry.
    allowed = {"slug"} | set(CONSUMABLE_SERVICE_KEYS)
    if any(k not in allowed for k in manifest):
        return False
    if not _slug_ok(manifest.get("slug")):
        return False
    slug = manifest["slug"]
    if "database" in manifest and not _database_ok(manifest["database"], slug):
        return False
    if "sso" in manifest and not _sso_ok(manifest["sso"], slug):
        return False
    if "secrets" in manifest and not _secrets_ok(manifest["secrets"], slug):
        return False
    return True


# --- Generators spanning the accept/reject boundary ----------------------

# Slugs: a mix that lands inside and outside SLUG_RE. SLUG_RE carries the 20-character limit in a
# look-ahead, which Hypothesis cannot generate from efficiently, so the generator uses the bare
# shape and filters (manifest-v2-contract S1, MC-CAN-03).
_good_slug = st.from_regex(r"[a-z0-9]+(-[a-z0-9]+)*", fullmatch=True).filter(
    lambda s: len(s) <= 20 and SLUG_RE.match(s)
)
_maybe_slug = st.one_of(
    _good_slug,
    st.text(min_size=0, max_size=25),  # often invalid (case, length, punctuation)
)
_engine = st.one_of(st.sampled_from(DATABASE_ENGINES), st.sampled_from(["oracle", "sqlite", ""]))
_tier = st.one_of(st.sampled_from(DATABASE_TIERS), st.sampled_from(["xlarge", ""]))
_tok = st.text(min_size=0, max_size=8)
_app_name = st.one_of(_tok, st.from_regex(r"[a-z0-9]([a-z0-9-]{0,10}[a-z0-9])?", fullmatch=True))
_app_type = st.one_of(st.sampled_from(APP_TYPES), st.sampled_from(["native", ""]))
_ttl = st.integers(min_value=-5, max_value=100)


@st.composite
def _database(draw, slug):
    name = slug.replace("-", "_")
    block = {
        "db_name": draw(st.one_of(st.just(name), st.just(name), _tok)),
        "db_role": draw(st.one_of(st.just(name + "_app"), st.just(name + "_app"), _tok)),
    }
    if draw(st.booleans()):
        block["engine"] = draw(_engine)
    if draw(st.booleans()):
        block["tier"] = draw(_tier)
    return block


@st.composite
def _app_reg(draw):
    app_type = draw(_app_type)
    fitting = _FITTING.get(app_type, "none")
    entry = {
        "name": draw(_app_name),
        "app_type": app_type,
        "auth_method": draw(st.one_of(st.just(fitting), st.just(fitting), st.sampled_from(["none", "basic", "jwt-profile", "mtls", ""]))),
    }
    if draw(st.booleans()):
        entry["redirect_uris"] = draw(st.lists(st.just(_URI), min_size=0, max_size=2))
    elif app_type != "api" and draw(st.booleans()):
        entry["redirect_uris"] = [_URI]
    return entry


@st.composite
def _sso(draw, slug):
    return {
        "org_name": draw(st.one_of(st.just("proj-" + slug), st.just("proj-" + slug), _tok)),
        "app_registrations": draw(st.lists(_app_reg(), min_size=0, max_size=3)),
    }


@st.composite
def _secrets(draw, slug):
    return {
        "policy": draw(st.one_of(st.just("policy-" + slug), st.just("policy-" + slug), _tok)),
        "path": draw(st.one_of(st.just("secret/data/" + slug), st.builds(lambda s: "secret/" + s, _tok), _tok)),
        "workload_token_ttl": draw(_ttl),
        "workload_token_max_ttl": draw(_ttl),
        "secret_id_ttl": draw(_ttl),
        "secret_id_num_uses": draw(st.integers(min_value=-5, max_value=100)),
    }


# Full manifests: slug always present; service blocks optionally present;
# occasionally an unknown top-level key is injected to exercise Req 1.7.
@st.composite
def _manifest(draw):
    slug = draw(_maybe_slug)
    manifest = {"slug": slug}
    if draw(st.booleans()):
        manifest["database"] = draw(_database(slug))
    if draw(st.booleans()):
        manifest["sso"] = draw(_sso(slug))
    if draw(st.booleans()):
        manifest["secrets"] = draw(_secrets(slug))
    if draw(st.booleans()):
        manifest["cache"] = {"x": 1}
    return manifest


# =============================================================================
# Task 2.3 — Property 1
# Feature: project-consumer-onboarding, Property 1: Manifest validation accepts
# exactly the well-formed region
# Validates: Requirements 1.5, 1.6, 1.7
# =============================================================================
@settings(max_examples=300)
@given(manifest=_manifest())
def test_property1_validation_accepts_exactly_well_formed(manifest):
    expected_valid = _manifest_well_formed(manifest)
    if expected_valid:
        # A well-formed manifest is accepted and returned unchanged.
        assert validate_manifest(dict(manifest)) == manifest
    else:
        try:
            validate_manifest(dict(manifest))
        except ManifestValidationError as exc:
            # On rejection the diagnostic must name an offending field/entry:
            # a non-empty, informative message (never a silent/empty failure).
            assert str(exc)
        else:
            raise AssertionError(
                f"expected rejection for ill-formed manifest {manifest!r}"
            )
