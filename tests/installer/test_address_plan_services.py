"""The platform index in the service roles and DNS (spec: platform-address-plan, phase 4; R3, R6, R10, R11; AC-1, AC-2, AC-4).

* AC-1: the 57 roles and 10 playbooks that named a 10.0 address render, with the index absent and with 0, exactly as the
  N = 0 golden taken from ``main`` before the change (``fixtures/address-plan/ansible-services-n0.json``).
* AC-2: with N = 1 every rendered address moves to ``10.1`` and nothing else changes. ``10.0.0.0/8`` (the PowerDNS
  recursor's allow-from, all of 10/8) covers every platform and stays.
* R10, R11: TLS IP SANs, ``pg_hba``, the PowerDNS bind address and API allow-list, the resolver ``10.<N>.20.25``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_ansible_snapshot as snap  # noqa: E402

GOLDEN = snap.golden_path("services")
#: Every 10.0 address of the plan; the /8 is all of 10/8 and does not depend on the index.
_TEN_ZERO = re.compile(r"(?<![\d.])10\.0\.(?!0\.0/8)(\d{1,3}|\*|<)")
_ADDRESS = re.compile(r"(?<![\d.])10\.0\.(?!0\.0/8)(?:\d{1,3}|<|\{|\$|\*)")


#: Playbooks of the golden into which this phase adds the platform_address import (one task, top level of ``tasks``).
ADDED_IMPORTS = ("svc-08-bootstrap.yml", "svc10-health.yml")
_LABEL = re.compile(r"^tasks/(\d+):")


def _without_added_imports(data: dict) -> dict:
    """The snapshot without the platform_address import this phase adds, later task labels renumbered as before it."""
    for name in ADDED_IMPORTS:
        for play in data["playbooks"][name]["plays"]:
            tasks = play["tasks"]
            added = [i for i, t in enumerate(tasks)
                     if t["args"].get("ansible.builtin.import_role", {}).get("name") == "platform_address"]
            assert len(added) == 1, (name, added)
            removed = int(_LABEL.match(tasks[added[0]]["task"]).group(1))
            del tasks[added[0]]
            for t in tasks:
                n = int(_LABEL.match(t["task"]).group(1))
                if n > removed:
                    t["task"] = _LABEL.sub(f"tasks/{n - 1}:", t["task"], count=1)
    return data


_INDEX_ARG = re.compile(r"^platform_index=\d+$")


def _strip_index_args(data):
    """Remove every ``-e platform_index=N`` / ``--extra-vars platform_index=N`` pair from argv lists.

    This phase hands the index to more child playbooks; which launches carry it is pinned exactly by
    ``test_every_child_playbook_that_needs_the_index_receives_it``. Applied to the golden and the render alike.
    """
    if isinstance(data, dict):
        return {k: _strip_index_args(v) for k, v in data.items()}
    if isinstance(data, list):
        out, i = [], 0
        while i < len(data):
            if (data[i] in ("-e", "--extra-vars") and i + 1 < len(data) and isinstance(data[i + 1], str)
                    and _INDEX_ARG.match(data[i + 1])):
                i += 2
                continue
            out.append(_strip_index_args(data[i]))
            i += 1
        return out
    if isinstance(data, str):
        # A command printed for the operator carries the index when it is not 0 (phase 5; pinned in test_address_plan_workstation.py).
        return re.sub(r" -e platform_index=\d+", "", data)
    return data


def _golden() -> str:
    return snap.dumps(_strip_index_args(json.loads(GOLDEN.read_text(encoding="utf-8"))))


def _services(extra: dict | None = None) -> dict:
    return _strip_index_args(_without_added_imports(snap.services_snapshot(extra)))


@pytest.fixture(scope="module")
def n1():
    return _services({"platform_index": 1, "platform_net_prefix": "10.1"})


def test_the_golden_covers_the_known_roles_and_playbooks():
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert sorted(golden["roles"]) == snap.PHASE4_ROLES and sorted(golden["playbooks"]) == snap.PHASE4_PLAYBOOKS


def _rendered(data):
    """Only what the snapshot could render: every ``unrendered`` raw text (template comments included) dropped."""
    if isinstance(data, dict):
        return {} if set(data) == {"unrendered"} else {k: _rendered(v) for k, v in data.items()}
    return [_rendered(v) for v in data] if isinstance(data, list) else data


def test_without_the_index_no_service_falls_back_to_n0():  # fail closed (AC-11): no default('10.0') renders the other platform's addresses
    text = snap.dumps(_rendered(_services()))
    hit = _ADDRESS.search(text)
    assert hit is None, text[max(0, hit.start() - 120):hit.end() + 60]


def test_the_fallback_removal_changed_the_raw_text_only_by_the_fallback():
    """The 7 Terraform env mappings the snapshot cannot render are kept as raw text. Byte for byte against main 25acb54's golden:
    the only change is `platform_index | default(0)` -> `platform_index` (fix MR !264; nothing is ignored), and the
    token-not-on-argv MR moved `TF_VAR_proxmox_api_token` out of each dict, unchanged, into the role default
    `<prefix>_tf_proxmox_api_token` (it reaches terraform on stdin)."""
    fx = json.loads((GOLDEN.parent / "fallback-removal-raw-n0.json").read_text(encoding="utf-8"))
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert len(fx["entries"]) == 7
    for entry in fx["entries"]:
        node = golden
        for key in entry["path"]:
            node = node[key]
        old_entry = json.loads(json.dumps(entry["old"]))
        token = old_entry["unrendered"].pop("TF_VAR_proxmox_api_token")
        role, dict_name = entry["path"][1], entry["path"][-1]
        defaults = yaml.safe_load((Path(__file__).resolve().parents[2] / "ansible" / "roles" / role / "defaults"
                                   / "main.yml").read_text(encoding="utf-8"))
        assert defaults[dict_name[: -len("_tf_env")] + "_tf_proxmox_api_token"] == token, entry["path"]
        old = json.dumps(old_entry, sort_keys=True)
        assert old.count("{{ platform_index | default(0) }}") == 1, entry["path"]
        assert json.dumps(node, sort_keys=True) == old.replace("{{ platform_index | default(0) }}", "{{ platform_index }}"), entry["path"]

def test_with_index_0_every_service_renders_as_the_n0_golden():
    got = _services({"platform_index": 0, "platform_net_prefix": "10.0"})
    assert snap.dumps(got) == _golden()


_MARKER = "# {mark} ANSIBLE MANAGED BLOCK \\u2014 platform_devmachine SDN ssh identity pin"


def _expected_n1(text: str) -> str:
    """The golden with every platform address in 10.1, the index itself (passed to children and Terraform) 1, and what a platform with
    another index gets on the workstation (phase 5, R12; pinned in test_address_plan_workstation.py): its own SSH block marker and its own
    route files. Index 0 keeps today's marker and file names."""
    text = _TEN_ZERO.sub(lambda m: f"10.1.{m.group(1)}", text)
    text = text.replace('"platform_index=0"', '"platform_index=1"').replace('"TF_VAR_platform_index": 0', '"TF_VAR_platform_index": 1')
    text = text.replace('"platform_index": 0,', '"platform_index": 1,')  # the handoff run record (AC-11)
    text = re.sub(r'("--platform-index",\n\s*)0,', r'\g<1>1,', text)  # the SVC-10 workstation DNS step (AC-11)
    text = text.replace("known_hosts.d/thepudding-0", "known_hosts.d/thepudding-1")  # the platform's known_hosts file (fix MR !264)
    text = text.replace(f'"marker": "{_MARKER}"', f'"marker": "{_MARKER} (10.1.0.0/16 via 192.168.0.50)"')
    return text.replace("/etc/network/interfaces.d/sdn-route-", "/etc/network/interfaces.d/sdn-route-1-")


def test_with_index_1_only_the_second_octet_moves(n1):
    assert snap.dumps(n1) == _expected_n1(_golden())


def test_with_index_1_no_service_names_a_10_0_address(n1):
    text = snap.dumps(n1)
    hit = _ADDRESS.search(text)
    assert hit is None, text[max(0, hit.start() - 120):hit.end() + 60]


def _values(data, key):
    """Every value stored under ``key`` anywhere in ``data``."""
    if isinstance(data, dict):
        for k, v in data.items():
            if k == key:
                yield v
            yield from _values(v, key)
    elif isinstance(data, list):
        for v in data:
            yield from _values(v, key)


def _defaults(data, role):
    return data["roles"][role]["defaults"]


def test_tls_ip_sans_carry_the_platform_s_address(n1):  # R10
    # The Traefik self-signed SAN names 10.<N>.20.10 as on main (the substitution keeps what each SAN names).
    assert [s for s in _defaults(n1, "traefik_install")["traefik_tls_self_signed_sans"] if s.startswith("IP:")] == \
        ["IP:10.1.20.10", "IP:127.0.0.1"]
    assert [s for s in _defaults(n1, "observability_stack")["obs_tls_self_signed_sans"] if s.startswith("IP:")] == \
        ["IP:10.1.20.19", "IP:127.0.0.1"]
    listeners = _defaults(n1, "svc08_bootstrap")["svc08_openbao_listeners"]
    assert {entry["ip"] for entry in listeners} == {"10.1.20.10", "10.1.20.11"}


def test_pg_hba_scopes_the_project_subnet_of_the_platform(n1):  # R10
    text = json.dumps(n1["roles"]["postgres-server"]["templates"])
    assert "10.1.{{" not in text
    assert re.search(r"10\.1\.\d+\.0/24\s+scram-sha-256", text)


def test_powerdns_binds_and_allows_the_platform_s_addresses(n1):  # R10, R11
    d = _defaults(n1, "pdns_install")
    assert d["pdns_bind_ip"] == "10.1.20.25"
    flat = json.dumps(d)
    assert "10.1.20.12/32" in flat and "10.1.20.18/32" in flat
    assert "10.0.0.0/8" in flat  # the recursor allow-from: all of 10/8, every platform


def test_the_resolver_is_the_platform_s_dns_guest(n1):  # R11
    assert _defaults(n1, "traefik_install")["traefik_internal_dns_resolvers"] == ["10.1.20.25:53"]
    assert _defaults(n1, "pki_ca")["pki_ca_dns_resolver"] == "10.1.20.25:53"
    assert _defaults(n1, "dns_records_sync")["drs_dns_host"] == "10.1.20.25"


def test_the_workstation_route_and_ssh_pattern_follow_the_index(n1):  # R12, address part (the per-host marker is phase 5)
    text = json.dumps(n1["roles"]["platform_devmachine"])
    assert "sudo ip route add 10.1.0.0/16 via 192.168.0.50" in text
    assert "sudo ip route add 10.1.100.0/24 via 192.168.0.50" in text
    assert "Host 10.1.*" in text
