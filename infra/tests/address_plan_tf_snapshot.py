"""Offline Terraform plan snapshots for the address plan (spec: platform-address-plan, phase 2).

Plans every Terraform root that builds a platform address, offline, in a
sandbox copy of ``infra/`` with a transient local backend and dummy,
non-contacting Proxmox credentials, and reduces each plan to the parts that
carry the outputs of the address formula:

* ``planned_values`` (every planned resource and output value),
* ``resource_changes`` (address, actions, ``after`` and ``after_unknown``),
* ``output_changes``.

The ``variables`` and ``configuration`` sections are left out on purpose: they
describe the inputs, and phase 2 adds one input (``platform_index``) to every
root. The golden pins that this added input changes no planned value.

Sandbox paths are replaced by ``<SANDBOX>`` so a snapshot is stable across runs.

Run as a script to (re)generate the N = 0 golden from the current tree::

    ~/venv/devinfra/bin/python infra/tests/address_plan_tf_snapshot.py --write

The golden for phase 2 was generated from ``main`` before any Terraform
change (R3, AC-1).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INFRA = REPO / "infra"
GOLDEN = REPO / "infra" / "tests" / "fixtures" / "address-plan" / "terraform-n0.json"

DUMMY_ENDPOINT = "https://dummy.invalid:8006/"
DUMMY_TOKEN = "terraform@pve!ci=00000000-0000-0000-0000-000000000000"
DUMMY_TEMPLATE = "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
NODE = "pve-test"

_OVERRIDE = (
    "# Transient offline override written ONLY into a sandbox copy by\n"
    "# address_plan_tf_snapshot.py. Never committed.\n"
    'terraform {\n  backend "local" {}\n}\n'
)

_NODE = ("proxmox_node_name", NODE)

#: root name -> (path relative to infra/, extra -var pairs)
ROOTS: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "foundation": ("platform-foundation", ()),
    "project-template": ("projects/_TEMPLATE", (("project_slug", "dronefleet"),)),
    "project-template-db": (
        "projects/_TEMPLATE/db",
        (("project_slug", "dronefleet"), _NODE, ("svc01_template_file_id", DUMMY_TEMPLATE)),
    ),
    "project-template-workload": (
        "projects/_TEMPLATE/workload",
        (
            ("project_slug", "dronefleet"), _NODE, ("workload_enabled", "true"),
            ("workload_vmid", "100011"), ("workload_template_file_id", DUMMY_TEMPLATE),
        ),
    ),
    "svc-01": (
        "projects/svc-01-sql-database",
        (("project_slug", "dronefleet"), ("vlan_id", "100"), _NODE,
         ("svc01_template_file_id", DUMMY_TEMPLATE)),
    ),
    # The opt-in guest firewall rule carries the app-subnet scope (the `pg` scope).
    "svc-01-firewall": (
        "projects/svc-01-sql-database",
        (("project_slug", "dronefleet"), ("vlan_id", "100"), _NODE,
         ("svc01_template_file_id", DUMMY_TEMPLATE), ("enable_firewall_rules", "true")),
    ),
    "svc-03": ("projects/svc-03-object-storage", (_NODE, ("garage_template_file_id", DUMMY_TEMPLATE))),
    "svc-06": ("projects/svc-06-identity-provider", (_NODE, ("zitadel_template_file_id", DUMMY_TEMPLATE))),
    "svc-07": ("projects/svc-07-secrets-manager", (_NODE, ("openbao_template_file_id", DUMMY_TEMPLATE))),
    "svc-09": ("projects/svc-09-reverse-proxy", (_NODE, ("traefik_template_file_id", DUMMY_TEMPLATE))),
    "svc-10": ("projects/svc-10-internal-dns", (_NODE, ("svc10_template_file_id", DUMMY_TEMPLATE))),
    "svc-17-18": (
        "projects/svc-17-18-observability",
        (
            _NODE, ("prometheus_template_file_id", DUMMY_TEMPLATE),
            ("grafana_template_file_id", DUMMY_TEMPLATE), ("loki_template_file_id", DUMMY_TEMPLATE),
            ("platform_domain", "example.test"),
        ),
    ),
    "mailcatcher": ("projects/mailcatcher", (_NODE, ("mailcatcher_template_file_id", DUMMY_TEMPLATE))),
}
# The three committed per-project copies of _TEMPLATE, each with its own slug.
# VLAN 104 (e2e-ledger) has no workload ledger row, so its workload guest is
# planned disabled (the root still has to accept platform_index).
for _slug, _vmid, _enabled in (("dronefleet", "100011", "true"), ("e2e-notes", "103011", "true"),
                               ("e2e-ledger", "104011", "false")):
    ROOTS[f"{_slug}"] = (f"projects/{_slug}", (("project_slug", _slug),))
    ROOTS[f"{_slug}-db"] = (
        f"projects/{_slug}/db",
        (("project_slug", _slug), _NODE, ("svc01_template_file_id", DUMMY_TEMPLATE)),
    )
    ROOTS[f"{_slug}-workload"] = (
        f"projects/{_slug}/workload",
        (
            ("project_slug", _slug), _NODE, ("workload_enabled", _enabled),
            ("workload_vmid", _vmid), ("workload_template_file_id", DUMMY_TEMPLATE),
        ),
    )


class PlanError(RuntimeError):
    """A root could not be planned (init or plan failed)."""


def _binary() -> str:
    found = shutil.which("terraform") or shutil.which("tofu")
    if not found:
        raise PlanError("no terraform/tofu binary on PATH")
    return found


def _ignore(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n in (".terraform", "terraform.tfstate", "terraform.tfstate.backup",
                                      "__pycache__", "tests")}


def _scrub(value, sandbox: str):
    if isinstance(value, str):
        return value.replace(sandbox, "<SANDBOX>")
    if isinstance(value, list):
        return [_scrub(v, sandbox) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v, sandbox) for k, v in value.items()}
    return value


def reduce_plan(plan: dict, sandbox: str) -> dict:
    """The address-relevant part of a ``terraform show -json`` plan."""
    changes = []
    for rc in plan.get("resource_changes", []) or []:
        ch = rc.get("change", {})
        changes.append({
            "address": rc.get("address"),
            "actions": ch.get("actions"),
            "after": ch.get("after"),
            "after_unknown": ch.get("after_unknown"),
        })
    changes.sort(key=lambda c: c["address"])
    reduced = {
        "planned_values": plan.get("planned_values", {}),
        "resource_changes": changes,
        "output_changes": plan.get("output_changes", {}),
    }
    return _scrub(reduced, sandbox)


def _prepare(name: str) -> Path:
    """Copy ``infra/`` into a new sandbox and ``terraform init`` the root; return the sandbox.

    Inits run one at a time: ``terraform init`` against a shared plugin cache is
    not safe to run concurrently (a parallel init can rewrite a cached provider
    another sandbox has already linked).
    """
    rel, _ = ROOTS[name]
    binary = _binary()
    sandbox = Path(tempfile.mkdtemp(prefix="address_plan_tf_"))
    try:
        shutil.copytree(INFRA, sandbox / "infra", ignore=_ignore)
        root = sandbox / "infra" / rel
        (root / "zz_address_plan_backend_override.tf").write_text(_OVERRIDE, encoding="utf-8")
        init = subprocess.run([binary, "init", "-reconfigure", "-input=false", "-no-color"],
                              cwd=root, capture_output=True, text=True)
        if init.returncode != 0:
            raise PlanError(f"{name}: terraform init failed:\n{init.stdout[-1500:]}{init.stderr[-1500:]}")
    except BaseException:
        shutil.rmtree(sandbox, ignore_errors=True)
        raise
    return sandbox


def plan_root(name: str, platform_index: int | None = None, sandbox: Path | None = None) -> dict:
    """Plan one root offline and return its reduced plan.

    ``platform_index`` None plans without the variable (the default); an
    integer passes ``-var platform_index=<N>``. ``sandbox`` is a prepared,
    initialised sandbox (from :func:`_prepare`); it is removed afterwards.
    """
    rel, extra = ROOTS[name]
    binary = _binary()
    if sandbox is None:
        _ensure_plugin_cache()
        sandbox = _prepare(name)
    try:
        root = sandbox / "infra" / rel
        args = [binary, "plan", "-input=false", "-no-color", "-refresh=false",
                "-var", f"proxmox_endpoint={DUMMY_ENDPOINT}",
                "-var", f"proxmox_api_token={DUMMY_TOKEN}"]
        for key, value in extra:
            args += ["-var", f"{key}={value}"]
        if platform_index is not None:
            args += ["-var", f"platform_index={platform_index}"]
        args.append("-out=address.tfplan")
        plan = subprocess.run(args, cwd=root, capture_output=True, text=True)
        if plan.returncode != 0:
            raise PlanError(f"{name}: terraform plan failed:\n{plan.stdout[-2500:]}{plan.stderr[-2500:]}")
        show = subprocess.run([binary, "show", "-json", "address.tfplan"],
                              cwd=root, capture_output=True, text=True)
        if show.returncode != 0:
            raise PlanError(f"{name}: terraform show failed:\n{show.stderr[-1500:]}")
        return reduce_plan(json.loads(show.stdout), str(sandbox))
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def _ensure_plugin_cache() -> None:
    """Share one provider download across the sandboxes.

    A developer machine usually has a plugin cache (``~/.terraformrc``); a CI
    image does not. Without one, every sandbox downloads the provider again.
    """
    import os

    if os.environ.get("TF_PLUGIN_CACHE_DIR") or (Path.home() / ".terraformrc").is_file():
        return
    cache = Path(tempfile.gettempdir()) / "address-plan-tf-plugin-cache"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ["TF_PLUGIN_CACHE_DIR"] = str(cache)


def plan_all(platform_index: int | None = None, names: list[str] | None = None) -> dict[str, dict]:
    names = names or sorted(ROOTS)
    _ensure_plugin_cache()
    sandboxes: dict[str, Path] = {}
    try:
        for name in names:  # serial: see _prepare
            sandboxes[name] = _prepare(name)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda n: plan_root(n, platform_index, sandboxes.pop(n)), names))
    finally:
        for leftover in sandboxes.values():
            shutil.rmtree(leftover, ignore_errors=True)
    return dict(zip(names, results))


def dumps(snapshot: dict) -> str:
    return json.dumps(snapshot, indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="write the N = 0 golden")
    parser.add_argument("--root", action="append", help="plan only this root (repeatable)")
    parser.add_argument("--platform-index", type=int, default=None)
    ns = parser.parse_args(argv)
    snap = plan_all(ns.platform_index, ns.root)
    text = dumps(snap)
    if ns.write:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(text, encoding="utf-8")
        print(f"wrote {GOLDEN.relative_to(REPO)} ({len(snap)} roots)")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
