"""The documentation of the platform index (spec: platform-address-plan, phase 6; R16, R17, AC-10)."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return " ".join((REPO / rel).read_text(encoding="utf-8").split())


def _section(text: str, start: str, end: str) -> str:
    return text[text.index(start):text.index(end, text.index(start))]


def test_net_00_states_the_formula_with_the_index_and_what_it_means():  # R16
    net = _read("requirements/NET-00-vlan-ip-addressing-plan.md")
    assert "`10.<N>.<vlan_id>.0/24`" in net and "`10.<N>.0.0/16`" in net
    assert "`PLATFORM_INDEX`" in net and "an integer from 0 to 255; absent means 0" in net
    assert "different `PLATFORM_DOMAIN`s" in net, "two platforms on one workstation need two domains"
    assert "`platform_index_mismatch`" in net and "Changing the index is a reinstall" in net
    assert "`address_plan_collision`" in net


def test_net_00_and_the_quick_start_state_the_trunk_precondition():  # R17
    net = _read("requirements/NET-00-vlan-ip-addressing-plan.md")
    assert "Physical-trunk precondition" in net and "one layer-2 segment" in net and "does not pass either host's firewall" in net
    assert "detects only the same-index case" in net
    quick = _section(_read("README.md"), "## Quick start", "## Use the platform from your project")
    assert "passes those VLAN tags" in quick and "access port" in quick
    assert "`10.<N>.0.0/16`" in quick and "`--platform-index N`" in quick and "its own domain" in quick


def test_the_readmes_use_the_formula_and_keep_n_0_examples():  # R16
    readme, docs = _read("README.md"), _read("docs/README.md")
    for text in (readme, docs):
        assert "`10.<N>.<vlan_id>.0/24`" in text
        assert "`10.0.100.0/24`" in text, "the examples keep N = 0"
    assert not re.search(r"third octet \*\*is\*\* its VLAN ID \(`10\.0\.<vlan_id>", readme + docs)


def test_testing_md_walks_through_the_live_acceptance():  # AC-11 walkthrough
    section = _section(_read("docs/TESTING.md"), "## Two platforms on one LAN: the address-plan acceptance (AC-11)",
                       "## What actually needs GitLab/CI")
    for needle in ("<throwaway-host>", "throwaway.example.test", "throwaway_guard.py", "AGENT_LIVE_AUTHORIZED=1", "--json",
                   "10.1.0.0/16 via <throwaway-host>", "duplicate_gateway: none", "10.0.20.12", "10.1.20.12", "@10.1.20.25",
                   "clean_slate=true", "sudo ip route del 10.1.0.0/16"):
        assert needle in section, needle
    assert "never in `throwaway-clusters.yml`" in section, "the other platform is not a throwaway cluster"


def test_the_apply_reference_describes_the_checks():
    ref = _read("docs/CONSUMER-APPLY-REFERENCE.md")
    for needle in ("`platform.address_plan`", "`address_plan_collision`", "not `-D`", "`platform_index_mismatch`", "`platform_index_unverified`"):
        assert needle in ref, needle


def test_the_public_walkthrough_names_no_lan_address_of_the_maintainer():
    section = _section(_read("docs/TESTING.md"), "## Two platforms on one LAN", "## What actually needs GitLab/CI")
    assert not re.search(r"192\.168\.\d+\.\d+", section)


def test_the_walkthrough_s_guard_command_carries_the_authorization():
    text = (REPO / "docs/TESTING.md").read_text(encoding="utf-8")
    section = text[text.index("## Two platforms on one LAN"):text.index("## What actually needs GitLab/CI")]
    guard = [line for line in section.splitlines() if "throwaway_guard.py" in line and "--service" in line]
    assert guard and all(line.startswith("AGENT_LIVE_AUTHORIZED=1 ") for line in guard)
