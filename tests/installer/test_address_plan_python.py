"""The platform index on the Python side of the address plan (platform-address-plan, phase 1b: R1 to R4, R6, AC-1 to AC-4).

Every platform address is ``10.<N>.<vlan_id>.<host>``; N is ``PLATFORM_INDEX`` in the cluster env file (0 to 255, absent = 0). With N = 0 every output
equals the golden taken from ``main`` before the change. With N = 1 every address is inside ``10.1.0.0/16`` and nothing else moves (VLANs, host
indexes, VMIDs). Offline.
"""
from __future__ import annotations
import ast
import io
import ipaddress
import json
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "infra" / "platform-foundation" / "scripts"))

import address_plan_snapshot as snap  # noqa: E402
import cluster_env  # noqa: E402
import consumer_derivation as cd  # noqa: E402
import consumer_handoff_facts as chf  # noqa: E402
import route_check as rc  # noqa: E402
import zitadel_app_user as zau  # noqa: E402
from netfoundation import derivation as d  # noqa: E402

GOLDEN = json.loads((HERE / "fixtures" / "address-plan" / "python-n0.json").read_text(encoding="utf-8"))


# --- N = 0 is byte-identical (R3, AC-1) ----------------------------------------------------------------------------------------------------------------


def test_n0_outputs_equal_the_golden_from_main():
    assert json.loads(json.dumps(snap.snapshot(), sort_keys=True)) == GOLDEN


# --- the parameter (R1, AC-3) ---------------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text,value", [("", 0), ("PLATFORM_INDEX=0\n", 0), ("PLATFORM_INDEX=1\n", 1), ("PLATFORM_INDEX=255\n", 255),
                                        ('PLATFORM_INDEX="7"\n', 7), ("PLATFORM_INDEX= 3 \n", 3)])
def test_the_platform_index_is_read_from_the_env_file(text, value):
    assert cluster_env.resolve_platform_index(cluster_env.parse_env(text)) == value


@pytest.mark.parametrize("raw", ["-1", "256", "x", "1.5", "01x", "1e2"])
def test_an_invalid_platform_index_is_refused_naming_the_key_only(raw):
    with pytest.raises(cluster_env.ValidationError) as exc:
        cluster_env.resolve_platform_index({"PLATFORM_INDEX": raw})
    assert "PLATFORM_INDEX" in str(exc.value) and "0 to 255" in str(exc.value) and raw not in str(exc.value).replace("PLATFORM_INDEX", "")


def test_the_platform_index_is_not_a_schema_row():  # the TF_VAR mapping of an existing env file stays unchanged (golden above)
    assert "PLATFORM_INDEX" not in {spec.proxmox_alias for spec in cluster_env.SCHEMA}


def test_the_cli_prints_the_platform_index(tmp_path, capsys):
    env = tmp_path / "cluster.env"
    env.write_text("PLATFORM_INDEX=4\n", encoding="utf-8")
    assert cluster_env.main(["--env-file", str(env), "--platform-index"]) == 0
    assert capsys.readouterr().out.strip() == "4"
    env.write_text("PLATFORM_INDEX=300\n", encoding="utf-8")
    assert cluster_env.main(["--env-file", str(env), "--platform-index"]) != 0


def test_the_example_env_file_documents_the_key():
    text = (REPO / "cluster.env.example").read_text(encoding="utf-8")
    assert "#PLATFORM_INDEX=" in text and "10.<N>." in text


# --- the formula (R2, AC-2) -----------------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("n", [1, 7, 255])
def test_every_address_is_in_the_platform_block_and_the_third_octet_is_the_vlan(n):
    block = ipaddress.ip_network(d.platform_block(n))
    assert str(block) == f"10.{n}.0.0/16"
    for vlan in snap.VLANS:
        subnet = ipaddress.ip_network(d.subnet_cidr(vlan, platform_index=n))
        assert subnet.subnet_of(block) and subnet.network_address.packed[2] == vlan
        assert d.gateway_ip(vlan, platform_index=n) == f"10.{n}.{vlan}.1"
        for i in snap.INDEXES:
            host = d.host_ip(vlan, i, platform_index=n)
            assert ipaddress.ip_address(host) in subnet and host.endswith(f".{vlan}.{10 + i}")


def test_vmids_do_not_depend_on_the_index():
    assert d.proxmox_vmid(140, 1) == 140001  # no platform_index parameter at all: the VMID is the VLAN and the host index only


@pytest.mark.parametrize("bad", [-1, 256, "1", True, 1.0])
def test_the_formula_refuses_an_index_outside_0_to_255(bad):
    with pytest.raises((ValueError, TypeError)):
        d.subnet_cidr(20, platform_index=bad)


def test_the_consumer_db_address_keeps_its_signature_and_delegates():  # MT-10 (additive-only) pins the wrapper's signature; N goes through derivation
    assert cd.consumer_db_host_ip(100, 0, platform_index=0) == d.host_ip(100, 0, platform_index=0) == "10.0.100.10"
    assert d.host_ip(100, 0, platform_index=1) == "10.1.100.10"


# --- the installer scripts (R4) ------------------------------------------------------------------------------------------------------------------------


def test_the_route_check_probes_the_platform_s_own_gateway_and_names_its_block():
    assert rc.gateway_address(20, platform_index=1) == "10.1.20.1"
    ok, message = rc.evaluate([{"gateway": "192.0.2.99", "dev": "eth0"}], 20, "192.0.2.7", platform_index=1)
    assert not ok and "10.1.20.1" in message and "10.1.0.0/16" in message and "10.1.20.0/24 via 192.0.2.7" in message
    assert "10.0." not in message


def test_the_route_check_cli_uses_the_env_file_s_index(tmp_path, monkeypatch, capsys):
    env = tmp_path / "cluster.env"
    env.write_text("PROXMOX_HOST_LAN_IP=192.0.2.7\nPLATFORM_INDEX=1\n", encoding="utf-8")
    asked = []
    monkeypatch.setattr(rc, "route_get", lambda addr: asked.append(addr) or [{"gateway": "192.0.2.7", "dev": "eth0"}])
    monkeypatch.setattr(rc, "route_match", lambda addr: [])  # never the test machine's own routing table
    assert rc._main(["--env-file", str(env), "--vlan", "20", "--vlan", "140"]) == 0
    assert asked == ["10.1.20.1", "10.1.140.1"]


def test_the_install_remedies_use_the_platform_s_block():
    import consumer_install as ci
    assert ci.route_remedy(20, "192.0.2.1", overlap=False, platform_index=1) == "sudo ip route add 10.1.0.0/16 via 192.0.2.1"
    assert ci.route_remedy(140, "192.0.2.1", overlap=True, platform_index=1) == "sudo ip route add 10.1.140.0/24 via 192.0.2.1"
    assert ci.route_remedy(20, "192.0.2.1", overlap=False, platform_index=0) == "sudo ip route add 10.0.0.0/16 via 192.0.2.1"
    assert ci.platform_range(1) == "10.1.0.0/16" and ci.platform_range(0) == "10.0.0.0/16" and not hasattr(ci, "PLATFORM_RANGE")


def test_the_default_route_probe_uses_the_env_file_s_index(monkeypatch):
    import consumer_install as ci
    asked = []
    monkeypatch.setattr(ci.route_check, "route_get", lambda addr: asked.append(addr) or [{"gateway": "192.0.2.7", "dev": "eth0"}])
    monkeypatch.setattr(ci.route_check, "route_match", lambda addr: [])  # never the test machine's own routing table
    assert ci.default_route_probe({"PROXMOX_HOST_LAN_IP": "192.0.2.7", "PLATFORM_INDEX": "1"}, 140)[0] is True
    assert asked == ["10.1.140.1"]


def test_an_invalid_index_stops_apply_and_plan_before_anything_runs(tmp_path, monkeypatch):
    import consumer_apply as ca
    import test_local_mode_install as t
    import test_local_mode_registration as reg
    monkeypatch.chdir(tmp_path)
    root = snap._repo(tmp_path)
    env = root / "cluster.dev.env"
    env.write_text(env.read_text(encoding="utf-8") + "PLATFORM_INDEX=999\n", encoding="utf-8")
    cluster = reg.FakeCluster()
    installer = t.FakeInstaller(root, cluster)
    code, doc, _ = t.apply(root, t.manifest_with(root), cluster, installer, sudo=False)
    assert code == 2 and doc["errors"][0]["code"] == "cluster_env_invalid" and installer.calls == []
    out = io.StringIO()
    code = ca.run_read("plan", t.manifest_with(root), "cluster.dev.env", "json", False, 2, out=out, state_dir=root / ".apply-state", repo_root=root,
                       proxmox=cluster, today=reg.TODAY)
    assert code == 2 and json.loads(out.getvalue())["errors"][0]["code"] == "cluster_env_invalid"


def test_the_handoff_platform_endpoints_follow_the_index():
    seen = []

    class Conn:
        def close(self):
            pass
    probes = chf.probe_platform("dev", True, connect=lambda target, timeout: seen.append(target[0]) or Conn(), platform_index=1)
    assert chf.probe_platform("dev", True, connect=lambda t, timeout: Conn(), endpoints=chf.endpoints(1), platform_index=0) == probes  # the CLI's and apply's path
    view = chf.platform_view("lab.example.test", "dev", probes, True, platform_index=1)
    assert seen == ["10.1.20.12", "10.1.20.25", "10.1.20.18", "10.1.20.21"]
    hosts = [view["reverse_proxy"]["data"]["ingress"]["host"], view["dns"]["data"]["resolver"]["host"],
             view["observability"]["data"]["prometheus"]["host"], view["observability"]["data"]["loki"]["host"], view["mail"]["data"]["smtp"]["host"]]
    assert hosts == ["10.1.20.12", "10.1.20.25", "10.1.20.18", "10.1.20.20", "10.1.20.21"]


def test_the_handoff_record_carries_the_index_to_the_platform_section():
    import test_consumer_handoff_facts as thf
    record = thf.record_for("workload-expose")
    assert "platform_index" not in record or record["platform_index"] == 0
    assert chf.endpoints(platform_index=1)["dns"]["resolver"]["host"] == "10.1.20.25"
    assert chf.endpoints(platform_index=0)["dns"]["resolver"]["host"] == "10.0.20.25"


def test_the_endpoint_data_holds_no_address():
    text = (REPO / "scripts" / "installer" / "consumer-platform-endpoints.yaml").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"\b10\.\d+\.\d+\.\d+\b", code)


def test_the_openbao_primary_follows_the_env_file(tmp_path, monkeypatch):
    env = tmp_path / "cluster.env"
    env.write_text("OPENBAO_ADMIN_TOKEN=SENTINEL-not-shown\nPLATFORM_INDEX=1\n", encoding="utf-8")
    calls = []

    class Done:
        returncode, stdout, stderr = 0, "v\n", ""
    monkeypatch.setattr(zau.subprocess, "run", lambda argv, **kw: calls.append(list(argv)) or Done())
    zau.bao_field(env, "secret/x", "f")
    zau.create_user("notes", env, "demo", "SENTINEL-pw", "lab.example.test", repo=tmp_path)
    assert "root@10.1.20.10" in calls[0] and "zup_openbao_addr=10.1.20.10" in calls[1]
    assert zau.openbao_primary(env) == "10.1.20.10" and not hasattr(zau, "OPENBAO_PRIMARY")
    assert not any("SENTINEL" in a for call in calls for a in call)


def test_the_isolation_view_uses_the_platform_s_prefix():
    import consumer_apply as ca

    class Reader:
        def firewall_rules(self):
            return []
    view = ca._platform_view({"PROXMOX_API_TOKEN": "t", "PLATFORM_INDEX": "1"}, lambda env: Reader())
    assert view["isolation"]["desired"][0].startswith("10.1.")


def test_the_deploy_hint_names_the_platform_s_block():
    import consumer_deploy as dep
    assert dep.platform_block_of({"PLATFORM_INDEX": "1"}) == "10.1.0.0/16"  # from the cluster env file, never from the handoff or a default
    assert dep.platform_block_of({}) == "10.0.0.0/16"  # absent PLATFORM_INDEX = 0: an env file of an earlier release (legacy)


# --- the guard (R6, AC-4) ------------------------------------------------------------------------------------------------------------------------------

_ADDRESS = re.compile(r"(?<![\d.])10\.0\.(?:\d{1,3}|<|\{|\$|['\"])")
#: Python production code that may still name a 10.0 address: help-text examples and the NET-00 default. Path -> reason.
PY_ALLOWLIST = {
    "scripts/installer/zitadel_login_probe.py": "argparse help text example",
}
PYTHON_SCOPE = ("scripts", "infra/platform-foundation/scripts", "ansible/inventory")


def _python_hits(path: Path) -> list[int]:
    """Line numbers of a 10.0 address literal in code, outside comments and docstrings."""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    doc_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(getattr(first, "value", None), ast.Constant) and isinstance(first.value.value, str):
                doc_lines.update(range(first.lineno, first.end_lineno + 1))
    hits = []
    for number, line in enumerate(source.splitlines(), start=1):
        if number in doc_lines or line.lstrip().startswith("#"):
            continue
        if _ADDRESS.search(line.split(" #", 1)[0]):
            hits.append(number)
    return hits


def _python_files():
    for scope in PYTHON_SCOPE:
        for path in sorted((REPO / scope).rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if "/tests/" in rel or "__pycache__" in rel or rel.startswith("scripts/release/"):
                continue
            yield rel, path


def test_no_python_production_code_hard_codes_a_10_0_address():
    found = {rel: hits for rel, path in _python_files() if rel not in PY_ALLOWLIST and (hits := _python_hits(path))}
    assert not found, found


def test_the_guard_catches_a_seeded_literal(tmp_path):
    seeded = tmp_path / "x.py"
    seeded.write_text('"""Docstring 10.0.20.10 is fine."""\n# comment 10.0.20.10 is fine\nPRIMARY = "10.0.20.10"\n', encoding="utf-8")
    assert _python_hits(seeded) == [3]


#: The listed exceptions (R6): the default of the prefix variable (a role run without platform_address, index 0) and the
#: PowerDNS recursor's allow-from 10.0.0.0/8, which is all of 10/8 and so covers every platform whatever its index.
_ALLOWED = re.compile(r"platform_net_prefix \| default\('10\.0'\)|(?<![\d.])10\.0\.0\.0/8\b")
_ANY_ADDRESS = re.compile(r"(?<![\d.])10\.0\.(?:\d{1,3}|<|\{|\$|\*|['\"])")
GUARD_SCOPES = ("ansible/roles", "ansible/playbooks", "ansible/inventory", "infra/modules", "infra/platform-foundation", "infra/projects")


def _strip_comments(text: str, suffix: str) -> list[str]:
    """The code part of each line: YAML/HCL ``#`` comments (whole-line and trailing), ``//`` and ``/* */`` in HCL, and
    ``{# ... #}`` Jinja comments (also across lines) are blanked; string contents are kept."""
    out: list[str] = []
    in_jinja_comment = False
    in_block = False
    for line in text.splitlines():
        code, i, quote = [], 0, None
        while i < len(line):
            c = line[i]
            if in_jinja_comment:
                if line.startswith("#}", i):
                    in_jinja_comment = False
                    i += 2
                else:
                    i += 1
                continue
            if in_block:
                if line.startswith("*/", i):
                    in_block = False
                    i += 2
                else:
                    i += 1
                continue
            if line.startswith("{#", i):
                in_jinja_comment = True
                i += 2
                continue
            if quote:
                code.append(c)
                if c == "\\" and suffix == ".tf" and i + 1 < len(line):
                    code.append(line[i + 1])
                    i += 2
                    continue
                if c == quote:
                    quote = None
                i += 1
                continue
            if suffix == ".tf":
                if c == '"':
                    quote = c
                elif c == "#" or line.startswith("//", i):
                    break
                elif line.startswith("/*", i):
                    in_block = True
                    i += 2
                    continue
            elif c == "#" and (i == 0 or line[i - 1] in " \t") and suffix != ".j2":
                break  # a YAML comment: at the start or after whitespace
            elif c == "#" and suffix == ".j2" and line[:i].strip() == "":
                break  # a comment line of the rendered file keeps its example (not a value)
            code.append(c)
            i += 1
        out.append("".join(code))
    return out


def _guard_hits(path: Path) -> list[int]:
    lines = _strip_comments(path.read_text(encoding="utf-8"), path.suffix)
    return [n for n, code in enumerate(lines, start=1) if _ANY_ADDRESS.search(_ALLOWED.sub("", code))]


def test_no_production_code_at_all_hard_codes_a_10_0_address():
    found = []
    for scope in GUARD_SCOPES:
        for path in sorted((REPO / scope).rglob("*")):
            if path.suffix not in (".yml", ".yaml", ".j2", ".tf", ".hcl") or "/tests/" in path.as_posix() or ".terraform" in path.as_posix():
                continue
            found += [f"{path.relative_to(REPO)}:{n}" for n in _guard_hits(path)]
    assert not found, found[:30]


def test_the_whole_repository_guard_catches_seeded_literals(tmp_path):
    yml = tmp_path / "x.yml"
    yml.write_text(
        "# 10.0.20.10 in a comment\n"
        "a: \"{{ platform_net_prefix | default('10.0') }}.20.10\"  # trailing 10.0.20.10\n"
        "b: \"10.0.20.10\"\n"
        "c: \"{{ x | default('10.0.20.12') }}\"\n"
        "d:\n  - 10.0.0.0/8\n  - 10.0.0.0/16\n"
        "e: \"{{ '10.0.' ~ item }}\"\n",
        encoding="utf-8",
    )
    assert _guard_hits(yml) == [3, 4, 7, 8]
    j2 = tmp_path / "x.j2"
    j2.write_text("{#\n  10.0.20.10 in a Jinja comment\n#}\n# 10.0.20.10 a comment line of the file\nhost 10.0.{{ v }}.0/24\nHost 10.0.*\n",
                  encoding="utf-8")
    assert _guard_hits(j2) == [5, 6]
    tf = tmp_path / "x.tf"
    tf.write_text('# 10.0.20.10\nlocals {\n  a = "x" # 10.0.20.10\n  b = "10.0.${var.v}.0/24"\n}\n', encoding="utf-8")
    assert _guard_hits(tf) == [4]


# The gate and the N = 1 apply tests live in test_address_plan_installed.py: owner decision, the gate opens to 0-255 only together
# with platform_index_mismatch (R7).
