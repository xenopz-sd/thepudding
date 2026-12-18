"""WS-C3 bug-condition + preservation tests — consumer clean-slate must destroy
the per-project workload guest.

Feature: fix-consumer-clean-slate-workload-guest-destroy (WS-C3; PLANNING.md Part
D / §D.1). Offline, PyYAML-structural — the sibling of
``test_consumer_swap_gate.py`` and ``test_svc07_clean_slate_route_removal.py``.

=== WHAT THIS TEST IS (AND WHY IT IS OFFLINE) ===
The bug: ``consumer_clean_slate`` composes the DB's own ``svc-01-bootstrap.yml``
clean-slate (ADR-0011) and reverses the OpenBao/ZITADEL onboarding objects, but
it NEVER destroys the Terraform-provisioned workload guest
(``workload-<vlan>-01``) that ``consumer_provision`` applies from the workload
root ``infra/projects/<slug>/workload`` (state ``<slug>-workload``). So bring-up
provisions a guest that teardown never reverses — a teardown-parity gap.

The fix composes the existing ``terraform_clean_slate`` mechanism (through
``ansible/playbooks/clean-slate.yml``) for the workload target, exactly as
``svc01_clean_slate`` does for its own guest. These tests parse the role YAML on
disk — nothing starts a container, contacts a cluster, or runs ansible — and are
collected under the default offline gate (``tests/installer`` root, its own
``conftest.py``).

Run:  ~/venv/devinfra/bin/pytest tests/installer/test_consumer_clean_slate_workload.py -v
"""

from pathlib import Path

import pytest
import ansible_bin  # noqa: E402  finds ansible-playbook (env, next to python, PATH, venv)

yaml = pytest.importorskip("yaml")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ROLES_DIR = _REPO_ROOT / "ansible" / "roles"
_CS_TASKS = _ROLES_DIR / "consumer_clean_slate" / "tasks" / "main.yml"
_CS_DEFAULTS = _ROLES_DIR / "consumer_clean_slate" / "defaults" / "main.yml"


def _text(path: Path) -> str:
    assert path.is_file(), f"expected {path} to exist"
    return path.read_text(encoding="utf-8")


def _non_comment_text(path: Path) -> str:
    """Role task text with full-line YAML comments stripped, so a forbidden
    pattern mentioned only in an explanatory ``# ...`` comment does not trip the
    'no raw inlined call' assertions (mirrors test_consumer_swap_gate.py)."""
    lines = [
        raw for raw in path.read_text(encoding="utf-8").splitlines()
        if not raw.lstrip().startswith("#")
    ]
    return "\n".join(lines)


# =========================================================================== #
# BUG-CONDITION (FR-1 / AC-1) — FAILS on the committed role, PASSES after fix.
# =========================================================================== #
def test_consumer_clean_slate_composes_workload_teardown():
    """consumer_clean_slate MUST compose a teardown of the per-project workload
    guest — the workload Terraform root routed through the owned
    ``clean-slate.yml`` / ``terraform_clean_slate`` mechanism (never raw surgery).

    On the committed role this is ABSENT -> this test FAILS (the WS-C3 bug).
    After the fix it is present -> PASSES.
    """
    cs = _non_comment_text(_CS_TASKS)
    cs_defaults = _text(_CS_DEFAULTS)

    # (a) The teardown is composed via the owned clean-slate playbook mechanism
    #     (the same seam svc01_clean_slate uses), not a bespoke path.
    assert "clean-slate.yml" in cs, (
        "consumer_clean_slate must compose the workload teardown via "
        "ansible/playbooks/clean-slate.yml (the owned terraform_clean_slate "
        "mechanism) — WS-C3: the workload guest is currently never destroyed."
    )
    # (b) It targets the WORKLOAD Terraform root specifically (distinct from the
    #     DB root), by referencing the workload root path or its defaults var.
    targets_workload_root = (
        "consumer_workload_tf_root" in cs
        or "consumer_workload_tf_root" in cs_defaults
        or "workload" in cs and "clean_slate_targets" in cs
    )
    assert targets_workload_root, (
        "consumer_clean_slate must assemble a clean_slate_targets entry whose "
        "terraform_root is the workload root (infra/projects/<slug>/workload) — "
        "WS-C3."
    )
    # (c) A workload clean_slate_targets entry naming the workload guest.
    assert "clean_slate_targets" in cs and "workload" in cs, (
        "consumer_clean_slate must name a workload clean_slate_targets entry "
        "(workload-<vlan>-01) for the terraform_clean_slate child run — WS-C3."
    )


# =========================================================================== #
# PRESERVATION (FR-6 / AC-2) — hold BEFORE and AFTER the fix.
# =========================================================================== #
def test_db_compose_and_no_touch_invariants_preserved():
    """The fix must not disturb the DB ADR-0011 compose or the Req-7.7 no-touch
    invariants, and must not inline raw cross-boundary surgery."""
    cs = _non_comment_text(_CS_TASKS)
    cs_full = _text(_CS_TASKS)

    # DB teardown still composed via its own bootstrap clean-slate (ADR-0011).
    assert "svc-01-bootstrap.yml" in cs and "clean_slate=true" in cs, (
        "consumer_clean_slate must still compose the DB's own "
        "svc-01-bootstrap.yml clean-slate (ADR-0011, Req 9.5)."
    )

    # Registry + <slug>-infra slice preserved (Req 7.7).
    assert (
        "Req 7.7" in cs_full
        or "infra network slice" in cs_full
        or "<slug>-infra" in cs_full
    ), "consumer_clean_slate must preserve the Registry entry + <slug>-infra slice (Req 7.7)."


def test_no_raw_cross_boundary_surgery_inlined():
    """No raw destructive call is inlined in consumer_clean_slate. The workload
    teardown goes THROUGH clean-slate.yml (terraform_clean_slate), so these raw
    strings must still not appear as direct tasks in this role — the
    composed-vs-inlined carve-out WS-C3 relies on.
    """
    cs = _non_comment_text(_CS_TASKS)
    for forbidden in ("pct destroy", "terraform state rm", "docker volume rm"):
        assert forbidden not in cs, (
            f"consumer_clean_slate must not inline a raw '{forbidden}' — the "
            "workload teardown is composed via clean-slate.yml, not inlined "
            "(Req 9.6)."
        )


# --- manifest-apply-entrypoint S9 (AT-T03): clean-slate removes what apply adds ----------------------------------------
# The real tasks run with ansible-playbook against a fake `docker`. New functions only; the tests above are unchanged.


def _apply_artefact_tasks() -> list:
    tasks = yaml.safe_load((_ROLES_DIR / "consumer_clean_slate" / "tasks" / "main.yml").read_text(encoding="utf-8"))
    start = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith("Clean-Slate | Assert project_slug is a plain slug"))
    end = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith("Clean-Slate | Remove the route fragment"))
    return tasks[start : end + 1]


def _run_apply_artefact_removal(tmp_path: Path, fake, slug: str, creds: Path):
    import base64
    import json
    import os
    import subprocess

    ansible = ansible_bin.path()
    if ansible_bin.find() is None and not ansible_bin.REQUIRED:
        pytest.skip("ansible-playbook not found (THEPUDDING_ANSIBLE_PLAYBOOK, next to python, PATH, ~/venv/devinfra/bin)")
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ansible.cfg").write_text("[defaults]\nlocalhost_warning=False\n", encoding="utf-8")
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [{"ansible.builtin.import_role": {"name": "platform_address"}}, *_apply_artefact_tasks()]}]  # the index first, as every real play
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play), encoding="utf-8")
    extra = {
        # teardown_scope's decision (an installed platform): every step of this slice runs
        "consumer_cs_scope": {k: {"action": "run", "reason": "installed"} for k in ("openbao", "route", "usermgr", "org", "object_storage",
                                                                                  "db", "workload")},
        "project_slug": slug, "consumer_cs_creds_dir": str(creds), "consumer_repo_root": str(tmp_path / "repo"), "openbao_addr": "10.0.20.10",
        "consumer_openbao_admin_token": "SENTINEL-admin-token-7c1d", "consumer_cs_openbao_primary_host": "localhost",
        "consumer_cs_bridge_connection": "local", "consumer_cs_bridge_container": "openbao-openbao-1",
        "consumer_cs_tls_optin_regex": "NEVER", "consumer_cs_traefik_guest_host": "localhost", "consumer_cs_traefik_connection": "local",
        "traefik_dynamic_config_dir": str(tmp_path / "traefik-dynamic"), "consumer_cs_env_slurp": {"content": base64.b64encode(b"X=1\n").decode()},
    }
    env = {**fake.env, "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_ROLES_PATH": str(_ROLES_DIR)}
    return subprocess.run([str(ansible), "-i", "localhost,", str(tmp_path / "play.yml"), "-e", json.dumps(extra)],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)


def test_clean_slate_removes_what_apply_adds(tmp_path):  # AT-T03
    from fake_bao import make_fake_docker

    fake = make_fake_docker(tmp_path / "fake")
    fake.seed({
        "secret/x/s3": {"access_key_id": "a", "secret_access_key": "b"},
        "secret/x/oidc/web": {"client_id": "1@x", "client_secret": "c"},
        "secret/x/oidc/admin": {"client_id": "2@x", "client_secret": "d"},
        "secret/x/db": {"database_url": "u"},
        "secret/proj-x/garage": {"access_key_id": "a"},
        "secret/y/s3": {"access_key_id": "other project"},
    })
    creds = tmp_path / "creds" / "x"
    creds.mkdir(parents=True)
    (creds / "x-workload-role-id").write_text("r", encoding="utf-8")
    fragment = tmp_path / "run1" / "traefik-dynamic" / "x-workload-route.yml"
    fragment.parent.mkdir(parents=True)
    fragment.write_text("http: {}\n", encoding="utf-8")
    other = fragment.parent / "y-workload-route.yml"
    other.write_text("http: {}\n", encoding="utf-8")
    handoff = tmp_path / "run1" / "repo" / "infra" / "projects" / "x" / "consumer-handoff.yml"
    handoff.parent.mkdir(parents=True)
    handoff.write_text("schema_version: 1\n", encoding="utf-8")
    manifest = handoff.parent / "consumer-manifest.yml"
    manifest.write_text("schema_version: 2\n", encoding="utf-8")
    proc = _run_apply_artefact_removal(tmp_path / "run1", fake, "x", creds)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not handoff.exists() and manifest.exists(), "the handoff file goes, the manifest stays"
    assert not creds.exists()
    assert not fragment.exists() and other.exists(), "only this project's route fragment is removed"
    store = fake.store
    assert "secret/x/s3" not in store and not [k for k in store if k.startswith("secret/x/oidc/")]
    # Clean per-slug reset: the DB bridge this flow wrote goes too; the object-storage record belongs to its own teardown.
    assert "secret/x/db" not in store, "the bridged db record is removed with the s3 and oidc bridges"
    assert "secret/proj-x/garage" in store and "secret/y/s3" in store, "records of another owner or project stay"
    assert "secret/y/s3" in store, "another project is never touched"
    for value in ("SENTINEL-admin-token-7c1d", "client_secret"):
        assert value not in proc.stdout + proc.stderr
    for call in fake.calls:
        assert call["token_in_env"] is True and all("SENTINEL-admin-token-7c1d" not in a for a in call["argv"])
    again = _run_apply_artefact_removal(tmp_path / "run2", fake, "x", creds)
    assert again.returncode == 0, again.stdout + again.stderr


def test_clean_slate_refuses_a_slug_that_could_escape_the_directory(tmp_path):  # AT-T03
    from fake_bao import make_fake_docker

    fake = make_fake_docker(tmp_path / "fake")
    fake.seed({"secret/x/s3": {"access_key_id": "a", "secret_access_key": "b"}})
    victim = tmp_path / "victim"
    victim.mkdir()
    proc = _run_apply_artefact_removal(tmp_path / "run", fake, "../victim", victim)
    assert proc.returncode != 0
    assert victim.exists() and "secret/x/s3" in fake.store


def test_clean_slate_leaves_the_registry_ledger_and_manifest_alone():  # AT-T03, Req 7.7
    text = _text(_ROLES_DIR / "consumer_clean_slate" / "tasks" / "main.yml")
    block = text.split("manifest-apply-entrypoint AP-CS-03", 1)[1].split("# === Reverse the OpenBao onboarding", 1)[0]
    block = "\n".join(l for l in block.splitlines() if not l.lstrip().startswith("#"))
    for kept in ("consumer-manifest.yml", "registry", "ledger", "host_index"):
        assert kept not in block
