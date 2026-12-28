"""PLATFORM_HOST_FORWARDING: who enables net.ipv4.ip_forward on the Proxmox host, `managed` (default) or `external`.

An edge host whose own unit enables forwarding only after it loaded an nftables forward-deny table must not get a sysctl file that
sets ip_forward=1 (it would bypass that table). With `external` the sdn_gateway role writes no net.ipv4.ip_forward, still reads
/proc/sys/net/ipv4/ip_forward, and stops with a clear message when forwarding is off. Absent keeps today's behaviour exactly.
"""
from __future__ import annotations
import base64
import re
import sys
from pathlib import Path
import jinja2
import pytest
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cluster_env  # noqa: E402
REPO = Path(__file__).resolve().parents[2]
BASE = ("PROXMOX_ENDPOINT=https://192.0.2.1:8006\nPROXMOX_API_TOKEN=terraform@pve!installer=SENTINEL\nPROXMOX_NODE_NAME=pve1\n"
        "PROXMOX_LXC_TEMPLATE=local:vztmpl/debian.tar.zst\n")
EXTERNAL_MESSAGE = ("forwarding is managed outside thepudding (PLATFORM_HOST_FORWARDING=external) and is off on this host; "
                    "enable it there first")
SYSCTL_TASK = "Enable IPv4 forwarding (persistent) so the host routes between LAN and served VLANs"
ASSERT_TASK = "Assert net.ipv4.ip_forward == 1 (Req 1.2)"


def resolved(extra: str = "") -> dict:
    return cluster_env.validate(cluster_env.parse_env(BASE + extra))


def _yaml(rel: str):
    return yaml.safe_load((REPO / rel).read_text(encoding="utf-8"))


def _task(name: str) -> dict:
    return next(t for t in _yaml("ansible/roles/sdn_gateway/tasks/main.yml") if t.get("name") == name)


def _env() -> jinja2.Environment:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["b64decode"] = lambda v: base64.b64decode(v).decode()
    return env


def _vars(mode: str | None, proc: str = "0") -> dict:
    out = {"sdn_gateway_ip_forward_proc": {"content": base64.b64encode(proc.encode()).decode()}, "inventory_hostname": "pve1"}
    if mode is not None:
        out["sdn_gateway_host_forwarding"] = mode
    return out


def _sysctl_runs(mode: str | None) -> bool:
    return bool(_env().compile_expression(_task(SYSCTL_TASK)["when"])(**_vars(mode)))


def _fail_msg(mode: str | None, proc: str = "0") -> str:
    return " ".join(_env().from_string(_task(ASSERT_TASK)["ansible.builtin.assert"]["fail_msg"]).render(**_vars(mode, proc)).split())


# --- the cluster env key --------------------------------------------------------------------------------------------------------------------
def test_absent_key_is_not_emitted():
    assert "TF_VAR_sdn_gateway_host_forwarding" not in resolved()


@pytest.mark.parametrize("value", ["managed", "external"])
def test_both_values_map_to_the_gateway_name(value):
    assert resolved(f"PLATFORM_HOST_FORWARDING={value}\n")["TF_VAR_sdn_gateway_host_forwarding"] == value


@pytest.mark.parametrize("value", ["External", "yes", "1", "managed;reboot", "$(id)"])
def test_any_other_value_is_refused_naming_the_key_never_the_value(value):
    with pytest.raises(cluster_env.ValidationError) as exc:
        resolved(f"PLATFORM_HOST_FORWARDING={value}\n")
    assert "PLATFORM_HOST_FORWARDING" in str(exc.value) and value not in str(exc.value)


def test_cluster_env_example_documents_the_key_and_its_default():
    text = (REPO / "cluster.env.example").read_text(encoding="utf-8")
    assert '#PLATFORM_HOST_FORWARDING="managed"' in text and "external" in text


# --- the sdn_gateway role -------------------------------------------------------------------------------------------------------------------
def test_the_role_default_is_managed():
    assert _yaml("ansible/roles/sdn_gateway/defaults/main.yml")["sdn_gateway_host_forwarding"] == "managed"


@pytest.mark.parametrize("mode,runs", [("managed", True), (None, True), ("external", False)])
def test_the_sysctl_task_runs_for_managed_and_is_skipped_for_external(mode, runs):
    task = _task(SYSCTL_TASK)
    assert "ansible.posix.sysctl" in task and task["ansible.posix.sysctl"]["name"] == "net.ipv4.ip_forward"
    assert _sysctl_runs(mode) is runs


def test_the_proc_read_is_kept_and_never_conditional():
    read = _task("Read /proc/sys/net/ipv4/ip_forward to verify the live value (check-safe)")
    assert "when" not in read and read["ansible.builtin.slurp"]["src"] == "{{ sdn_gateway_ip_forward_proc_path }}"
    assert "when" not in _task(ASSERT_TASK)


def test_external_assert_message_is_the_documented_text():
    assert _fail_msg("external", "0") == EXTERNAL_MESSAGE


@pytest.mark.parametrize("mode", ["managed", None])
def test_managed_assert_message_is_unchanged(mode):
    msg = _fail_msg(mode, "0")
    assert msg.startswith("net.ipv4.ip_forward is '0' on pve1, expected '1'.") and "PLATFORM_HOST_FORWARDING" not in msg


# --- no other writer of net.ipv4.ip_forward --------------------------------------------------------------------------------------------------
def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_the_gateway_sysctl_task_is_the_only_ip_forward_writer_in_ansible_and_it_is_guarded():
    writers = []
    for path in sorted((REPO / "ansible").rglob("*.y*ml")):
        if "/collections/" in path.as_posix():
            continue
        try:
            docs = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
        except yaml.YAMLError:
            continue
        for task in _walk(docs):
            for module in ("ansible.posix.sysctl", "ansible.builtin.sysctl", "sysctl"):
                if isinstance(task.get(module), dict) and "ip_forward" in str(task[module].get("name", "")):
                    writers.append((path.relative_to(REPO).as_posix(), task))
    assert [w[0] for w in writers] == ["ansible/roles/sdn_gateway/tasks/main.yml"], [w[0] for w in writers]
    assert "external" in writers[0][1]["when"]


_WRITE = re.compile(r"sysctl\s+(-\w+\s+)*-w|(echo|printf|tee)\b[^\n]*ip_forward|ip_forward[^\n]*(>|\|\s*tee)"
                    r"|^\s*net\.ipv4\.ip_forward\s*=", re.MULTILINE)


def test_no_shell_command_or_sysctl_file_writes_ip_forward_anywhere_in_ansible():
    offenders = []
    for path in (REPO / "ansible").rglob("*"):
        if path.is_file() and path.suffix in {".yml", ".yaml", ".j2", ".sh", ".conf"}:
            text = path.read_text(encoding="utf-8", errors="ignore")
            code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
            if "ip_forward" in code and _WRITE.search(code):
                offenders.append(path.relative_to(REPO).as_posix())
    assert offenders == []


def test_the_teardown_writes_no_ip_forward():
    text = (REPO / "ansible/roles/sdn_gateway/tasks/teardown.yml").read_text(encoding="utf-8")
    assert "ip_forward" not in text and "sysctl" not in text


# --- the value reaches the role by the path PLATFORM_EGRESS_INTERFACE takes ----------------------------------------------------------------------
def test_the_preflight_binds_the_fact_with_the_managed_default():
    tasks = _yaml("ansible/roles/platform_preflight/tasks/main.yml")
    facts = next(t["ansible.builtin.set_fact"] for t in tasks if "platform_sdn_bridge" in (t.get("ansible.builtin.set_fact") or {}))
    assert "TF_VAR_sdn_gateway_host_forwarding" in facts["platform_host_forwarding"] and "'managed'" in facts["platform_host_forwarding"]


def test_the_project_path_passes_the_value_into_the_gateway_role():
    tasks = _yaml("ansible/roles/consumer_provision/tasks/main.yml")
    include = next(t for t in tasks if t.get("name", "").startswith("Provisioning (gateway) | Converge the host L3 gateway"))
    assert "TF_VAR_sdn_gateway_host_forwarding" in include["vars"]["platform_host_forwarding"]


def test_the_gateway_role_default_and_both_child_runs_pass_sdn_gateway_host_forwarding():
    assert "platform_host_forwarding" in _yaml("ansible/roles/platform_gateway/defaults/main.yml")["platform_gateway_host_forwarding"]
    for rel in ("ansible/roles/platform_gateway/tasks/main.yml", "ansible/roles/platform_clean_slate/tasks/main.yml"):
        flat = " ".join(str(a) for t in _yaml(rel) for a in _walk([t]) if "sdn_gateway_host_forwarding=" in str(a))
        assert "sdn_gateway_host_forwarding=" in flat, rel


def test_the_changelog_records_the_setting():
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "PLATFORM_HOST_FORWARDING" in text.split("## [0.23.1]", 1)[0]  # added after v0.23.1 (Unreleased or a later version)
