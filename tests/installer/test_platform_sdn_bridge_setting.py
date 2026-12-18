"""PLATFORM_SDN_BRIDGE and PLATFORM_EGRESS_INTERFACE: the host bridges per platform, next to PLATFORM_INDEX.

A host whose provider-facing bridge is vmbr0 and whose internal, port-less bridge is vmbr1 (a bare-metal host behind a firewall VM)
needs the platform's SDN VLAN zone and gateway on vmbr1, so tagged platform traffic never reaches the provider network. Until now the
zone bridge (Terraform `sdn_zone_bridge`), the gateway bridge (`sdn_gateway_bridge`) and the masquerade interface
(`sdn_gateway_egress_interface`) were vmbr0 with no installer setting. Absent keys keep that behaviour exactly.
"""
from __future__ import annotations
import sys
from pathlib import Path
import pytest
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_ansible_snapshot as snap  # noqa: E402
import cluster_env  # noqa: E402
REPO = Path(__file__).resolve().parents[2]
BASE = ("PROXMOX_ENDPOINT=https://192.0.2.1:8006\nPROXMOX_API_TOKEN=terraform@pve!installer=SENTINEL\nPROXMOX_NODE_NAME=pve1\n"
        "PROXMOX_LXC_TEMPLATE=local:vztmpl/debian.tar.zst\n")


def resolved(extra: str = "") -> dict:
    return cluster_env.validate(cluster_env.parse_env(BASE + extra))


# --- the cluster env keys -----------------------------------------------------------------------------------------------------------------------


def test_absent_keys_are_not_emitted_so_every_default_stays_vmbr0():
    out = resolved()
    assert "TF_VAR_sdn_zone_bridge" not in out and "TF_VAR_sdn_gateway_egress_interface" not in out


def test_the_keys_map_to_the_terraform_and_gateway_names():
    out = resolved("PLATFORM_SDN_BRIDGE=vmbr1\nPLATFORM_EGRESS_INTERFACE=vmbr0\n")
    assert out["TF_VAR_sdn_zone_bridge"] == "vmbr1" and out["TF_VAR_sdn_gateway_egress_interface"] == "vmbr0"


@pytest.mark.parametrize("value", ["vmbr 1", "1vmbr", "vmbr1;reboot", "a" * 16, "vmbr1/2", "$(id)"])
def test_a_value_that_is_not_an_interface_name_is_refused_naming_the_key_never_the_value(value):
    with pytest.raises(cluster_env.ValidationError) as exc:
        resolved(f"PLATFORM_SDN_BRIDGE={value}\n")
    assert "PLATFORM_SDN_BRIDGE" in str(exc.value) and value not in str(exc.value)


@pytest.mark.parametrize("value", ["vmbr1", "vmbr0", "bond0.100", "enp1s0f0", "ovs_br-int"])
def test_interface_names_are_accepted(value):
    assert resolved(f"PLATFORM_EGRESS_INTERFACE={value}\n")["TF_VAR_sdn_gateway_egress_interface"] == value


def test_cluster_env_example_documents_both_keys_with_their_defaults():
    text = (REPO / "cluster.env.example").read_text(encoding="utf-8")
    assert "PLATFORM_SDN_BRIDGE" in text and "PLATFORM_EGRESS_INTERFACE" in text and "vmbr0" in text


# --- where the values go ------------------------------------------------------------------------------------------------------------------------


def _yaml(rel: str):
    return yaml.safe_load((REPO / rel).read_text(encoding="utf-8"))


def test_the_foundation_root_takes_the_zone_bridge_from_the_terraform_env():
    env = _yaml("ansible/roles/platform_api/defaults/main.yml")["platform_api_tf_env"]
    assert env["TF_VAR_sdn_zone_bridge"] == "{{ platform_sdn_bridge | default('vmbr0', true) }}"
    sdn = (REPO / "infra/platform-foundation/sdn.tf").read_text(encoding="utf-8")
    assert 'variable "sdn_zone_bridge"' in sdn and "bridge = var.sdn_zone_bridge" in " ".join(sdn.split())


def test_the_preflight_binds_both_facts_with_the_defaults():
    tasks = _yaml("ansible/roles/platform_preflight/tasks/main.yml")
    facts = next(t["ansible.builtin.set_fact"] for t in tasks if "platform_sdn_bridge" in (t.get("ansible.builtin.set_fact") or {}))
    assert facts["platform_sdn_bridge"] == "{{ platform_env['TF_VAR_sdn_zone_bridge'] | default('vmbr0', true) }}"
    assert "TF_VAR_sdn_gateway_egress_interface" in facts["platform_egress_interface"]


def _child_argv(rel: str, name_prefix: str) -> list[str]:
    task = next(t for t in _yaml(rel) if str(t.get("name", "")).startswith(name_prefix))
    return [str(a) for a in task["ansible.builtin.command"]["argv"]]


@pytest.mark.parametrize("rel,prefix", [
    ("ansible/roles/platform_gateway/tasks/main.yml", "Gateway | Task 6.2"),
    ("ansible/roles/platform_clean_slate/tasks/main.yml", "Clean-Slate | Tear down the host L3 gateway"),
])
def test_both_gateway_child_runs_pass_the_bridge_and_the_egress_interface(rel, prefix):
    argv = " ".join(_child_argv(rel, prefix))
    assert "sdn_gateway_bridge=" in argv and "sdn_gateway_egress_interface=" in argv, rel


def test_the_project_path_passes_the_values_into_the_gateway_role():
    tasks = _yaml("ansible/roles/consumer_provision/tasks/main.yml")
    include = next(t for t in tasks if t.get("name", "").startswith("Provisioning (gateway) | Converge the host L3 gateway"))
    assert "TF_VAR_sdn_zone_bridge" in include["vars"]["platform_sdn_bridge"]
    assert "TF_VAR_sdn_gateway_egress_interface" in include["vars"]["platform_egress_interface"]


# --- the gateway the host gets (the sdn_gateway role, rendered) ---------------------------------------------------------------------------------


def _masquerades(extra_vars: dict | None) -> list[str]:
    play = {"platform_index": 0, "platform_net_prefix": "10.0"}  # as a play that imported platform_address renders it
    rendered = snap.dumps(snap.render_role("sdn_gateway", {**play, **(extra_vars or {})}))
    return [line for line in rendered.splitlines() if "MASQUERADE" in line and "{{" not in line]  # rendered commands only


def test_a_vmbr1_platform_masquerades_out_of_its_egress_interface_and_never_vmbr0():
    lines = _masquerades({"sdn_gateway_bridge": "vmbr1", "sdn_gateway_egress_interface": "vmbr1"})
    assert lines and all("-o vmbr1" in line for line in lines) and not any("vmbr0" in line for line in lines)


def test_a_separate_egress_interface_is_the_masquerade_interface():
    lines = _masquerades({"sdn_gateway_bridge": "vmbr1", "sdn_gateway_egress_interface": "vmbr0"})
    assert any("-o vmbr0" in line for line in lines) and not any("-o vmbr1" in line for line in lines)


def test_without_the_keys_the_gateway_renders_as_before():
    assert all("vmbr1" not in line for line in _masquerades(None)) and any("-o vmbr0" in line for line in _masquerades(None))
