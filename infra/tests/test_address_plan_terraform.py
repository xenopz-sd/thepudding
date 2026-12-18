"""The platform index in Terraform (spec: platform-address-plan, phase 2; R2, R3, R4, R6; AC-1, AC-2).

* AC-1: the offline plans of every address-building root, with ``platform_index``
  absent and with ``0``, equal the N = 0 golden taken from ``main`` before the
  change (``fixtures/address-plan/terraform-n0.json``).
* AC-2: with ``platform_index = 1`` every plan equals the golden with each
  ``10.0.<vlan>`` replaced by ``10.1.<vlan>``: every address moves into
  ``10.1.0.0/16``, the third octet stays the VLAN id, and nothing else (VMIDs,
  VNet names, hostnames, tags) changes. The Terraform module equals the Python
  derivation for a sample of indexes, VLANs and host indexes (parity).
* R4: every root declares ``platform_index`` (integer 0 to 255, default 0) and
  passes it to every ``proxmox-compute`` / ``svc-01`` module call.
* R6, Terraform part: no ``.tf`` file names a ``10.0.`` address outside comments.

Run:  ~/venv/devinfra/bin/pytest infra/tests/test_address_plan_terraform.py -v
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from conftest import requires_terraform

sys.path.insert(0, str(Path(__file__).resolve().parent))
import address_plan_tf_snapshot as snap  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "infra" / "platform-foundation" / "scripts"))
from netfoundation import derivation  # noqa: E402

INFRA = REPO / "infra"
_ADDRESS = re.compile(r"(?<![\d.])10\.0\.(?:\d{1,3}|<|\{|\$|['\"])")
_TEN_ZERO = re.compile(r"(?<![\d.])10\.0\.(\d{1,3})")


def _golden() -> dict:
    return json.loads(snap.GOLDEN.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def plans_absent():
    return snap.plan_all(None)


@pytest.fixture(scope="module")
def plans_zero():
    return snap.plan_all(0)


@pytest.fixture(scope="module")
def plans_one():
    return snap.plan_all(1)


# --- AC-1 ---------------------------------------------------------------------------------------------------------------------------------------------

def test_the_golden_covers_every_address_building_root():
    golden = _golden()
    assert sorted(golden) == sorted(snap.ROOTS)
    for name, rel_extra in snap.ROOTS.items():
        assert (INFRA / rel_extra[0]).is_dir(), name


@requires_terraform
def test_without_the_variable_every_plan_equals_the_n0_golden(plans_absent):
    assert snap.dumps(plans_absent) == snap.GOLDEN.read_text(encoding="utf-8")


@requires_terraform
def test_with_index_0_every_plan_equals_the_n0_golden(plans_zero):
    assert snap.dumps(plans_zero) == snap.GOLDEN.read_text(encoding="utf-8")


# --- AC-2 ---------------------------------------------------------------------------------------------------------------------------------------------

@requires_terraform
def test_with_index_1_only_the_second_octet_moves(plans_one):
    # The address's second octet and the platform tag (thepudding-n<N>, the teardown's empty-platform check) move.
    expected = _TEN_ZERO.sub(lambda m: f"10.1.{m.group(1)}", snap.GOLDEN.read_text(encoding="utf-8"))
    expected = expected.replace('"thepudding-n0"', '"thepudding-n1"')
    assert snap.dumps(plans_one) == expected


@requires_terraform
def test_with_index_1_no_plan_names_a_10_0_address(plans_one):
    text = snap.dumps(plans_one)
    assert not _ADDRESS.search(text), _ADDRESS.search(text).group(0)
    addresses = set(re.findall(r"(?<![\d.])10\.(\d{1,3})\.\d{1,3}\.\d{1,3}", text))
    assert addresses == {"1"}


@requires_terraform
@pytest.mark.parametrize("value", ["-1", "256", "1.5"])
def test_an_index_outside_0_to_255_is_refused_at_plan(value):
    for name in ("foundation", "svc-10", "project-template"):
        with pytest.raises(snap.PlanError) as err:
            snap.plan_root(name, value)  # type: ignore[arg-type]
        assert "platform_index must be an integer from 0 to 255" in " ".join(str(err.value).split()), name


_PARITY_ROOT = """
terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.111.1"
    }
  }
}

locals {
  samples = {
    for s in setproduct([0, 1, 7, 255], [20, 100, 254], [0, 5, 244]) :
    "${s[0]}-${s[1]}-${s[2]}" => { n = s[0], vlan = s[1], host = s[2] }
  }
}

module "m" {
  source         = "../modules/proxmox-compute"
  for_each       = local.samples
  platform_index = each.value.n
  vlan_id        = each.value.vlan
  host_index     = each.value.host
  project_slug   = "shared"
  service_name   = "parity"
  svc_code       = "svc99"
}

output "addresses" {
  value = {
    for k, m in module.m : k => { ip = m.ipv4_address, gateway = m.gateway, subnet = m.subnet_cidr, cidr = m.ip_config.ipv4.address }
  }
}
"""


@requires_terraform
def test_the_terraform_module_equals_the_python_derivation():
    binary = shutil.which("terraform") or shutil.which("tofu")
    snap._ensure_plugin_cache()
    sandbox = Path(tempfile.mkdtemp(prefix="address_plan_parity_"))
    try:
        shutil.copytree(INFRA / "modules", sandbox / "infra" / "modules", ignore=snap._ignore)
        root = sandbox / "infra" / "parity"
        root.mkdir()
        (root / "main.tf").write_text(_PARITY_ROOT, encoding="utf-8")
        init = subprocess.run([binary, "init", "-input=false", "-no-color"], cwd=root, capture_output=True, text=True)
        assert init.returncode == 0, init.stdout + init.stderr
        plan = subprocess.run([binary, "plan", "-input=false", "-no-color", "-refresh=false", "-out=p.tfplan"],
                              cwd=root, capture_output=True, text=True)
        assert plan.returncode == 0, plan.stdout[-3000:] + plan.stderr[-3000:]
        show = subprocess.run([binary, "show", "-json", "p.tfplan"], cwd=root, capture_output=True, text=True)
        outputs = json.loads(show.stdout)["planned_values"]["outputs"]["addresses"]["value"]
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)
    assert len(outputs) == 36
    for key, got in outputs.items():
        n, vlan, host = (int(p) for p in key.split("-"))
        assert got == {
            "ip": derivation.host_ip(vlan, host, n),
            "gateway": derivation.gateway_ip(vlan, n),
            "subnet": derivation.subnet_cidr(vlan, n),
            "cidr": f"{derivation.host_ip(vlan, host, n)}/24",
        }, key


# --- R4: every root declares and passes the index ------------------------------------------------------------------------------------------------------

def _roots() -> list[Path]:
    roots = set()
    for tf in INFRA.rglob("*.tf"):
        if ".terraform" in tf.parts or "tests" in tf.parts:
            continue
        if re.search(r'^\s*backend\s+"', tf.read_text(encoding="utf-8"), re.M):
            roots.add(tf.parent)
    return sorted(roots)


def _blocks(text: str, kind: str):
    """Yield (label, body) for each top-level ``kind "label" {`` block."""
    for m in re.finditer(rf'^{kind}\s+"([^"]+)"\s*\{{', text, re.M):
        i, depth = m.end(), 1
        while depth and i < len(text):
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        yield m.group(1), text[m.end():i]


def _variable_block(directory: Path) -> str | None:
    for tf in sorted(directory.glob("*.tf")):
        for label, body in _blocks(tf.read_text(encoding="utf-8"), "variable"):
            if label == "platform_index":
                return body
    return None


def _assert_index_variable(directory: Path) -> None:
    body = _variable_block(directory)
    rel = directory.relative_to(REPO)
    assert body is not None, f"{rel} does not declare variable platform_index"
    assert re.search(r"^\s*type\s*=\s*number\s*$", body, re.M), rel
    assert re.search(r"^\s*default\s*=\s*0\s*$", body, re.M), rel
    assert "var.platform_index >= 0" in body and "var.platform_index <= 255" in body, rel
    assert "floor(var.platform_index) == var.platform_index" in body, rel


def test_the_roots_found_are_the_known_set():
    names = {r.relative_to(INFRA).as_posix() for r in _roots()}
    planned = {rel for rel, _ in snap.ROOTS.values()}
    # Every root that builds an address is planned by the golden; svc-08 has no root yet.
    assert names == planned, sorted(names ^ planned)


@pytest.mark.parametrize("root", _roots(), ids=lambda p: p.relative_to(INFRA).as_posix())
def test_every_root_declares_the_platform_index(root):
    _assert_index_variable(root)


def test_the_compute_module_declares_the_platform_index():
    _assert_index_variable(INFRA / "modules" / "proxmox-compute")


_MODULE_SOURCES = ("modules/proxmox-compute", "svc-01-sql-database")


@pytest.mark.parametrize("root", _roots(), ids=lambda p: p.relative_to(INFRA).as_posix())
def test_every_module_call_passes_the_platform_index(root):
    for tf in sorted(root.glob("*.tf")):
        for label, body in _blocks(tf.read_text(encoding="utf-8"), "module"):
            source = re.search(r'^\s*source\s*=\s*"([^"]+)"', body, re.M).group(1)
            if source.rstrip("/").endswith(_MODULE_SOURCES):
                assert re.search(r"^\s*platform_index\s*=\s*var\.platform_index\s*(#.*)?$", body, re.M), \
                    f"{tf.relative_to(REPO)}: module {label} does not pass platform_index"


# --- R6, Terraform part --------------------------------------------------------------------------------------------------------------------------------

def _code_part(line: str, state: dict) -> str:
    """The part of an HCL line outside comments (``#``, ``//``, ``/* */``); strings are kept."""
    out, i, in_str = [], 0, False
    while i < len(line):
        c = line[i]
        if state["block"]:
            if line.startswith("*/", i):
                state["block"] = False
                i += 2
            else:
                i += 1
            continue
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < len(line):
                out.append(line[i + 1])
                i += 2
                continue
            in_str = c != '"'
            i += 1
            continue
        if c == '"':
            in_str = True
        elif c == "#" or line.startswith("//", i):
            break
        elif line.startswith("/*", i):
            state["block"] = True
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _tf_hits(path: Path) -> list[int]:
    state = {"block": False}
    return [n for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
            if _ADDRESS.search(_code_part(line, state))]


def test_no_terraform_file_names_a_10_0_address_outside_comments():
    found = []
    for tf in sorted(INFRA.rglob("*.tf")):
        if ".terraform" in tf.parts or "tests" in tf.parts:
            continue
        found += [f"{tf.relative_to(REPO)}:{n}" for n in _tf_hits(tf)]
    assert not found, found


def test_the_terraform_guard_catches_a_seeded_literal(tmp_path):
    seeded = tmp_path / "x.tf"
    seeded.write_text(
        '# comment 10.0.20.10 is fine\n'
        'locals {\n'
        '  a = "x" # trailing 10.0.20.10 is fine\n'
        '  /* block 10.0.20.10\n'
        '     still a comment 10.0.20.10 */\n'
        '  b = "10.0.20.10"\n'
        '  c = "10.0.${var.vlan_id}.0/24"\n'
        '  d = "has # inside 10.0.1.1"\n'
        '}\n',
        encoding="utf-8",
    )
    assert _tf_hits(seeded) == [6, 7, 8]


# --- R4: the roles that run terraform pass the index ---------------------------------------------------------------------------------------------------

_TF_ENV_VALUE = "{{ platform_index }}"  # no fallback: platform_address sets it (fail closed, AC-11)


def _tf_env_maps(defaults_text: str) -> dict[str, dict]:
    """The ``*_tf_env`` maps of a role's defaults that go with the Proxmox token (the env of a terraform init/plan/apply).
    The token itself is the sibling default ``<prefix>_tf_proxmox_api_token``, read into TF_VAR_proxmox_api_token from
    stdin (token-not-on-argv), so a map belongs to terraform when that sibling is defined next to it."""
    import yaml

    data = yaml.safe_load(defaults_text) or {}
    return {k: v for k, v in data.items()
            if k.endswith("_tf_env") and isinstance(v, dict) and (k[: -len("_tf_env")] + "_tf_proxmox_api_token") in data}


def _tf_env_roles() -> list[Path]:
    return sorted(p for p in (REPO / "ansible" / "roles").glob("*/defaults/main.yml")
                  if _tf_env_maps(p.read_text(encoding="utf-8")))


def test_the_roles_with_a_terraform_env_are_the_known_set():
    assert [p.parts[-3] for p in _tf_env_roles()] == sorted([
        "consumer_provision", "mailcatcher_provision", "obs_provision", "platform_api", "platform_clean_slate",
        "svc01_provision", "svc03_provision", "svc06_provision", "svc07_provision", "svc09_provision", "svc10_provision",
    ])


@pytest.mark.parametrize("defaults", _tf_env_roles(), ids=lambda p: p.parts[-3])
def test_every_terraform_env_passes_the_platform_index(defaults):
    for name, env in _tf_env_maps(defaults.read_text(encoding="utf-8")).items():
        assert env.get("TF_VAR_platform_index") == _TF_ENV_VALUE, f"{defaults.relative_to(REPO)}: {name}"
