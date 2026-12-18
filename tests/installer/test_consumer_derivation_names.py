"""Derived-name functions (manifest-v2-contract S2): MT-10, MT-11.

Each derivation is a pure function in ``consumer_derivation.py``. The module's pre-existing public
functions keep their signatures (its shared-symbol rule), so the change is additive. Offline.
"""
from __future__ import annotations

import inspect

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import consumer_derivation as cd

SLUGS = ["example-spa", "example-api", "example-site", "a", "a-b-c", "dronefleet"]


@pytest.mark.parametrize("slug", SLUGS)
def test_derivation_table(slug):  # MT-10
    sl = slug.replace("-", "_")
    assert cd.derive_policy_name(slug) == f"policy-{slug}"
    assert cd.derive_kv_path(slug) == f"secret/data/{slug}"
    assert cd.derive_org_name(slug) == f"proj-{slug}"
    assert cd.derive_db_name(slug) == sl
    assert cd.derive_db_role(slug) == f"{sl}_app"
    assert cd.derive_expose_host(slug) == slug
    assert cd.derive_bucket_name(slug, "data") == f"proj-{slug}-data"


def test_hyphen_slug_maps_to_underscore_names():
    assert cd.derive_db_name("a-b") == "a_b"
    assert cd.derive_db_role("a-b") == "a_b_app"


@pytest.mark.parametrize("app_type,method", [("public-spa", "none"), ("confidential-web", "basic"), ("api", "jwt-profile")])
def test_auth_method_is_determined_by_app_type(app_type, method):  # MT-10
    assert cd.derive_auth_method(app_type) == method
    with pytest.raises(ValueError):
        cd.derive_auth_method("native")


@pytest.mark.parametrize("func", [cd.derive_policy_name, cd.derive_kv_path, cd.derive_org_name, cd.derive_db_name,
                                  cd.derive_db_role, cd.derive_expose_host])
@pytest.mark.parametrize("bad", ["Bad", "a--b", "-a", "a-", "", "a" * 21])
def test_every_derivation_refuses_a_bad_slug(func, bad):
    with pytest.raises(ValueError):
        func(bad)


def test_existing_public_signatures_are_unchanged():  # MT-10: additive-only rule
    # One deliberate exception (platform-address-plan AC-11): the host IP takes the platform index, with no default, so no caller
    # can get the N = 0 address of another platform. It has no caller outside the tests.
    assert str(inspect.signature(cd.consumer_db_host_ip)) == "(vlan_id: 'int', host_index: 'int', platform_index: 'int') -> 'str'"
    assert str(inspect.signature(cd.consumer_db_state_name)) == "(slug: 'str') -> 'str'"
    assert str(inspect.signature(cd.network_slice_state_name)) == "(slug: 'str') -> 'str'"
    assert cd.consumer_db_state_name("p") == "p-db" and cd.network_slice_state_name("p") == "p-infra"


def test_registry_is_what_the_schema_points_at():
    import consumer_manifest as cm

    names = {name for _tokens, name in cm._DERIVED_LOCATIONS}
    assert names == set(cd.DERIVED)


_slug = st.from_regex(r"[a-z0-9]+(-[a-z0-9]+)*", fullmatch=True).filter(lambda s: len(s) <= 20)


@settings(max_examples=300)
@given(a=_slug, b=_slug, purpose=st.from_regex(r"[a-z0-9]{1,8}", fullmatch=True))
def test_derived_names_are_injective(a, b, purpose):  # MT-11
    if a == b:
        return
    for func in (cd.derive_policy_name, cd.derive_kv_path, cd.derive_org_name, cd.derive_db_name, cd.derive_db_role):
        assert func(a) != func(b)
    # Two projects never share a bucket name: purposes carry no hyphen (XF-29).
    assert cd.derive_bucket_name(a, purpose) != cd.derive_bucket_name(b, purpose)
