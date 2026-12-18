"""The project teardown removes the project's whole KV tree secret/proj-<slug>/ and nothing else (AC-12 run 6).

The notes example's deploy writes ``secret/proj-<slug>/first-user`` (``--generate-password``); the teardown removed only the
records apply writes, so its residue gate failed closed after a deploy. Now every record under ``secret/proj-<slug>/`` is
removed with ``kv metadata delete`` (all versions). Exact tree: ``proj-notes/`` never reaches ``proj-notes2/`` or
``proj-notes-x/``, and the shared trees (``secret/proj-shared-*``) and ``secret/platform/`` are never touched. The role's real
tasks run against a fake ``docker exec`` + ``bao`` that keep a KV v2 tree in a JSON file.
"""
from __future__ import annotations
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ansible_bin  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "ansible" / "roles" / "consumer_clean_slate"
NAMES = (
    "Clean-Slate | Refuse a slug that names a shared platform tree",
    "Clean-Slate | Remove every record under the project's KV tree",
    "Clean-Slate | INFO — the records removed from secret/proj-<slug>/",
    "Clean-Slate | Read back what the slug may have left in OpenBao",
    "Clean-Slate | GATE — no OpenBao residue of the slug",
)
FAKE_BAO = r'''#!/usr/bin/env python3
import json, os, sys
store_path = os.environ["FAKE_KV"]
kv = json.load(open(store_path))
args = [a for a in sys.argv[1:] if a != "-tls-skip-verify"]
if not os.environ.get("BAO_TOKEN"):
    print("Error: permission denied (code: 403)", file=sys.stderr); sys.exit(2)
if os.environ.get("FAKE_KV_FAIL"):
    print("Error: connection refused", file=sys.stderr); sys.exit(2)
def strip(p): return p[len("secret/"):] if p.startswith("secret/") else p
if args[:2] == ["kv", "list"]:
    base = strip(args[2]).rstrip("/") + "/"
    kids = sorted({k[len(base):].split("/")[0] + ("/" if "/" in k[len(base):] else "") for k in kv if k.startswith(base)})
    if not kids:
        print(f"No value found at secret/metadata/{base}", file=sys.stderr); sys.exit(2)
    print("Keys\n----"); print("\n".join(kids)); sys.exit(0)
if args[:3] == ["kv", "metadata", "delete"]:
    kv.pop(strip(args[3]), None); json.dump(kv, open(store_path, "w")); print("Success! Data deleted"); sys.exit(0)
if args[:3] == ["kv", "metadata", "get"]:
    sys.exit(0 if strip(args[3]) in kv else 2)
sys.exit(2)  # policy read / read of an absent object
'''
FAKE_DOCKER = r'''#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
assert a[0] == "exec", a
a = a[1:]
env = dict(os.environ)
while a and a[0].startswith("-"):
    if a[0] == "-e":
        name, _, value = a[1].partition("=")
        if value: env[name] = value
        a = a[2:]
    else:
        a = a[1:]
a = a[1:]  # the container name
os.execvpe(a[0], a, env)
'''
AFTER_DEPLOY = {  # what apply and the notes deploy leave for slug `notes`, plus neighbours that must survive
    "proj-notes/first-user": 1, "proj-notes/postgres": 1, "proj-notes/garage": 1,
    "proj-notes/zitadel/usermgr": 1, "proj-notes/zitadel/oidc/notes-web": 1,
}
NEIGHBOURS = {
    "proj-notes2/first-user": 1, "proj-notes2/postgres": 1, "proj-notes-x/first-user": 1, "notes2/db": 1,
    "proj-shared-zitadel/zitadel": 1, "proj-shared-garage/garage": 1, "proj-shared-dns/pdns": 1,
    "platform/svc07/transit-token": 1,
}


def _tasks():
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text(encoding="utf-8"))
    out = []
    for prefix in NAMES:
        found = [t for t in tasks if isinstance(t, dict) and str(t.get("name", "")).startswith(prefix)]
        assert len(found) == 1, prefix
        out.append(found[0])
    return out


def _run(tmp_path, store, slug="notes", token="tok-1", fail=False):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name, body in (("bao", FAKE_BAO), ("docker", FAKE_DOCKER)):
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    kv = tmp_path / "kv.json"
    kv.write_text(json.dumps(store))
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": _tasks(), "vars": {
        "project_slug": slug, "openbao_addr": "https://10.1.20.10:8200", "consumer_openbao_admin_token": token,
        "consumer_cs_scope": {"openbao": {"action": "run"}}, "consumer_cs_bridge_container": "openbao-openbao-1",
        "consumer_cs_openbao_primary_host": "localhost", "consumer_cs_bridge_connection": "local",
        "consumer_cs_tls_self_signed": True, "ansible_python_interpreter": sys.executable,
        "consumer_cs_project_tree_purge_script": defaults["consumer_cs_project_tree_purge_script"]}}]
    for t in play[0]["tasks"]:
        (t.get("vars") or {}).pop("ansible_python_interpreter", None)
        (t.get("vars") or {}).pop("ansible_user", None)
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "FAKE_KV": str(kv), "PATH": f"{bin_}:{os.environ['PATH']}"}
    if fail:
        env["FAKE_KV_FAIL"] = "1"
    proc = subprocess.run([str(ansible_bin.path()), "-i", "localhost,", str(tmp_path / "play.yml")], capture_output=True,
                          text=True, timeout=300, env=env)
    return proc, json.loads(kv.read_text())


def test_the_deploy_writes_inside_the_project_tree():
    sys.path.insert(0, str(REPO / "examples" / "notes-app"))
    import deploy
    assert deploy.GENERATED_PATH.format(slug="notes").startswith("secret/proj-notes/")


@ansible_bin.needs_ansible
def test_after_a_deploy_the_teardown_empties_the_project_tree_and_the_residue_gate_passes(tmp_path):
    proc, kv = _run(tmp_path, {**AFTER_DEPLOY, **NEIGHBOURS})
    assert proc.returncode == 0, proc.stdout[-3000:]
    gate = proc.stdout.split("TASK [Clean-Slate | GATE — no OpenBao residue", 1)[1].split("TASK [", 1)[0]
    assert "ok: [localhost]" in gate, gate  # the residue gate ran (not skipped) and passed
    assert not [k for k in kv if k.startswith("proj-notes/")]
    assert kv == NEIGHBOURS, "a sibling slug, the shared trees and the platform tree stay intact"


@ansible_bin.needs_ansible
def test_an_absent_tree_is_success(tmp_path):
    proc, kv = _run(tmp_path, dict(NEIGHBOURS))
    assert proc.returncode == 0, proc.stdout[-3000:]
    assert kv == NEIGHBOURS


@ansible_bin.needs_ansible
@pytest.mark.parametrize("slug", ["shared", "shared-zitadel", "shared-garage"])
def test_a_slug_that_names_a_shared_tree_is_refused_before_anything_runs(tmp_path, slug):
    proc, kv = _run(tmp_path, {**AFTER_DEPLOY, **NEIGHBOURS}, slug=slug)
    assert proc.returncode != 0 and "project_kv_tree_refused" in proc.stdout
    assert kv == {**AFTER_DEPLOY, **NEIGHBOURS}


@ansible_bin.needs_ansible
def test_an_openbao_error_stops_the_teardown(tmp_path):
    proc, kv = _run(tmp_path, {**AFTER_DEPLOY, **NEIGHBOURS}, fail=True)
    assert proc.returncode != 0
    assert kv == {**AFTER_DEPLOY, **NEIGHBOURS}


@pytest.mark.parametrize("root", ["secret/proj-shared-zitadel", "secret/proj-shared", "secret/proj-notes/zitadel",
                                  "secret/notes", "secret/platform", "secret/proj-"])
def test_the_script_refuses_any_root_but_exactly_secret_proj_slug(tmp_path, root):
    script = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))["consumer_cs_project_tree_purge_script"]
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "bao").write_text("#!/bin/sh\necho called >> %s/called\n" % tmp_path)
    (bin_ / "bao").chmod(0o755)
    proc = subprocess.run(["sh", "-c", script, "purge", root], capture_output=True, text=True, timeout=30,
                          env={**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"})
    assert proc.returncode == 3 and "refused" in proc.stderr
    assert not (tmp_path / "called").exists(), "nothing is listed or deleted"
