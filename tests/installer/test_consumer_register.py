"""`register` (manifest-apply-entrypoint S15): AT-REG01 to AT-REG03, AT-REG05 to AT-REG10, AT-L05.

A fake GitLab transport keeps a repository (branches of files) and merge requests in memory and records every call, so the tests can
show that `register` contacts only GitLab and opens exactly the listed files. The launcher action runs against it. Offline.
"""
from __future__ import annotations
import base64
import datetime as dt
import io
import json
import shutil
import subprocess
import urllib.parse
from pathlib import Path
import pytest
import yaml
import consumer_apply as ca
import consumer_apply_result as res
import consumer_policy
import consumer_register as creg
import consumer_registry_gate as gate
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
TODAY = dt.date(2026, 12, 1)
POLICY = consumer_policy.load_policy(REPO / gate.POLICY)
ENV = {"CI_API_V4_URL": "https://gitlab.example.test/api/v4", "CI_PROJECT_ID": "7", "GITLAB_TOKEN": "SENTINEL-gitlab-token-XYZ"}


def tracked(prefix: str) -> list[str]:
    return subprocess.run(["git", "ls-files", prefix], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()


class FakeGitLab:
    """An in-memory GitLab: `main` holds the committed ledgers and _TEMPLATE/. `merge_on` decides when an MR merges."""

    def __init__(self):
        main = {p: (REPO / p).read_bytes() for p in tracked(gate.TEMPLATE)}
        main[gate.REGISTRY] = (REPO / gate.REGISTRY).read_bytes()
        main[gate.LEDGER] = (REPO / gate.LEDGER).read_bytes()
        self.branches = {"main": main}
        self.mrs: list[dict] = []
        self.calls: list[tuple[str, str, dict]] = []
        self.merge_after_polls: int | None = None
        self.polls = 0
        self.before_poll = None

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers)))
        parsed = urllib.parse.urlparse(url)
        assert parsed.netloc == "gitlab.example.test", "register contacts only GitLab"
        path = urllib.parse.unquote(parsed.path).split("/projects/7", 1)[1]
        query = dict(urllib.parse.parse_qsl(parsed.query))
        data = json.loads(body) if body else None
        if path.startswith("/repository/files/") and path.endswith("/raw"):
            file_path = path[len("/repository/files/"):-len("/raw")]
            content = self.branches[query["ref"]].get(file_path)
            return (200, content) if content is not None else (404, {"message": "404 File Not Found"})
        if path == "/repository/tree":
            prefix = query["path"].rstrip("/") + "/"
            files = sorted(p for p in self.branches[query["ref"]] if p.startswith(prefix))
            page, per = int(query.get("page", 1)), int(query.get("per_page", 20))
            return 200, [{"path": p, "type": "blob"} for p in files[(page - 1) * per: page * per]]
        if path == "/repository/commits" and method == "POST":
            tree = dict(self.branches[data["start_branch"]]) if data.get("force") or data["branch"] not in self.branches else dict(self.branches[data["branch"]])
            for action in data["actions"]:
                content = base64.b64decode(action["content"]) if action.get("encoding") == "base64" else action["content"].encode()
                if action["action"] == "create" and action["file_path"] in tree:
                    return 400, {"message": "A file with this name already exists"}
                tree[action["file_path"]] = content
            self.branches[data["branch"]] = tree
            return 201, {"id": "c1"}
        if path == "/merge_requests" and method == "GET":
            return 200, [m for m in self.mrs if m["source_branch"] == query["source_branch"] and m["state"] == "opened"]
        if path == "/merge_requests" and method == "POST":
            mr = {"iid": len(self.mrs) + 1, "state": "opened", "web_url": f"https://gitlab.example.test/mr/{len(self.mrs) + 1}", **data}
            self.mrs.append(mr)
            return 201, mr
        if path.startswith("/merge_requests/") and method == "PUT":
            mr = self.mrs[int(path.rsplit("/", 1)[1]) - 1]
            mr.update(data)
            return 200, mr
        if path.startswith("/merge_requests/") and method == "GET":
            mr = self.mrs[int(path.rsplit("/", 1)[1]) - 1]
            self.polls += 1
            if self.before_poll:
                self.before_poll(self)
            if self.merge_after_polls is not None and self.polls >= self.merge_after_polls and mr["state"] == "opened":
                mr["state"] = "merged"
                self.branches["main"] = dict(self.branches[mr["source_branch"]])
            return 200, mr
        return 404, {"message": f"unexpected {method} {path}"}


def manifest(slug: str = "newproj", example: str = "full-acmefleet") -> bytes:
    data = yaml.safe_load((EXAMPLES / f"{example}.yml").read_text(encoding="utf-8"))
    return (EXAMPLES / f"{example}.yml").read_text(encoding="utf-8").replace(data["slug"], slug).encode()


def effective(text: bytes) -> dict:
    import consumer_manifest as cm

    return cm.validate_text(text.decode(), platform_domain="platform.example.test").effective


def do_register(fake, slug="newproj", wait=0, **kw):
    text = manifest(slug)
    clock = iter(range(0, 100000, 10))
    return creg.register(effective(text), text, POLICY, creg.GitLab(ENV, fake), today=TODAY, wait=wait, sleep=lambda _s: None,
                         clock=lambda: next(clock), **kw)


def test_register_contacts_only_gitlab(monkeypatch):  # AT-REG01
    import subprocess as sp

    def no_subprocess(*_a, **_k):
        raise AssertionError("register must not start a process (no Terraform, Proxmox, OpenBao or ZITADEL)")

    fake = FakeGitLab()  # the fixture reads the committed files with git first
    text = manifest()
    eff = effective(text)
    monkeypatch.setattr(sp, "run", no_subprocess)
    monkeypatch.setattr(sp, "Popen", no_subprocess)
    out = creg.register(eff, text, POLICY, creg.GitLab(ENV, fake), today=TODAY)
    assert out["slug"] == "newproj" and out["merged"] is False and out["merge_request"].startswith("https://gitlab.example.test/mr/")
    assert {urllib.parse.urlparse(u).netloc for _m, u, _h in fake.calls} == {"gitlab.example.test"}


def test_mr_contains_exactly_the_listed_files():  # AT-REG02
    fake = FakeGitLab()
    out = do_register(fake)
    main, branch = fake.branches["main"], fake.branches["onboard/newproj"]
    changed = sorted(p for p in set(main) | set(branch) if main.get(p) != branch.get(p))
    template = tracked(gate.TEMPLATE)
    assert changed == sorted([gate.REGISTRY, gate.LEDGER, "infra/projects/newproj/consumer-manifest.yml"]
                             + ["infra/projects/newproj/" + p[len(gate.TEMPLATE):] for p in template])
    added = branch[gate.REGISTRY][len(main[gate.REGISTRY]):].decode()
    assert added == f'  - slug: newproj\n    vlan_id: {out["vlan_id"]}\n    onboarding_date: "{TODAY.isoformat()}"\n    status: active\n'
    rows = yaml.safe_load(branch[gate.LEDGER])[out["vlan_id"]]
    assert [r["host_index"] for r in rows] == [0, 1]
    for p in template:
        assert branch["infra/projects/newproj/" + p[len(gate.TEMPLATE):]] == main[p]


def test_the_merge_request_passes_the_gate(tmp_path):  # AT-REG02 with AT-G*
    fake = FakeGitLab()
    do_register(fake)
    main, branch = fake.branches["main"], fake.branches["onboard/newproj"]
    changed = [p for p in set(main) | set(branch) if main.get(p) != branch.get(p)]
    assert gate.evaluate(gate.Tree(main), gate.Tree(branch), changed, today=TODAY, projects_dir=tmp_path, policy=POLICY) == []


def test_uses_the_api_and_existing_functions(tmp_path):  # AT-REG03
    text = (REPO / "scripts" / "installer" / "consumer_register.py").read_text(encoding="utf-8")
    for name in ("onboard_project.allocate(", "onboard_project.append_entry(", "consumer_ledger.required_ledger_rows("):
        assert name in text
    for definition in ("def allocate(", "def append_entry(", "def required_ledger_rows("):
        assert definition not in text
    assert "git push" not in text and "write_text(" not in text.replace("path.write_bytes(registry)", "")
    fake = FakeGitLab()
    first = do_register(fake)
    second = do_register(fake)
    assert first["vlan_id"] == second["vlan_id"] and len(fake.mrs) == 1, "a re-run updates the same merge request"
    for _m, _u, headers in fake.calls:
        assert headers.get("PRIVATE-TOKEN") == "SENTINEL-gitlab-token-XYZ"
    assert "SENTINEL-gitlab-token-XYZ" not in json.dumps(second)


def test_bot_credential_is_not_referenced_by_the_launcher():  # AT-REG05
    for name in ("consumer_apply.py", "consumer_register.py", "consumer_registry_gate.py"):
        text = (REPO / "scripts" / "installer" / name).read_text(encoding="utf-8")
        assert "environ.get(MERGE_BOT_VARIABLE" not in text and 'get("REGISTRY_MERGE_TOKEN")' not in text
    assert "/merge" not in (REPO / "scripts" / "installer" / "consumer_register.py").read_text(encoding="utf-8").replace("/merge_requests", "")


def test_conflict_reallocates_up_to_three_times():  # AT-REG06
    fake = FakeGitLab()

    def steal(f):
        mr = f.mrs[-1]
        vlan = yaml.safe_load(f.branches[mr["source_branch"]][gate.REGISTRY])["projects"][-1]["vlan_id"]
        if not any(r.get("vlan_id") == vlan for r in (yaml.safe_load(f.branches["main"][gate.REGISTRY]) or {})["projects"]):
            f.branches["main"][gate.REGISTRY] += f"  - slug: rival-{vlan}\n    vlan_id: {vlan}\n    onboarding_date: \"2026-11-01\"\n    status: active\n".encode()

    fake.before_poll = steal
    with pytest.raises(creg.RegistrationError) as info:
        do_register(fake, wait=900)
    assert info.value.code == "registration_denied" and info.value.exit_code == 3 and info.value.context["attempts"] == "3"
    fake2 = FakeGitLab()
    stolen = {"n": 0}

    def steal_once(f):
        if stolen["n"] == 0:
            steal(f)
            stolen["n"] += 1

    fake2.before_poll = steal_once
    fake2.merge_after_polls = 3
    out = do_register(fake2, wait=900)
    assert out["merged"] is True and out["vlan_id"] == max(r["vlan_id"] for r in yaml.safe_load((REPO / gate.REGISTRY).read_bytes())["projects"]) + 2


def test_quota_and_exhaustion():  # AT-REG07
    fake = FakeGitLab()
    rows = "".join(f"  - slug: t{i}\n    vlan_id: {200 + i}\n    onboarding_date: \"{TODAY.isoformat()}\"\n    status: active\n" for i in range(10))
    fake.branches["main"][gate.REGISTRY] += rows.encode()
    with pytest.raises(creg.RegistrationError) as info:
        do_register(fake)
    assert info.value.code == "registration_denied" and info.value.exit_code == 3
    full = FakeGitLab()
    full.branches["main"][gate.REGISTRY] += b"  - slug: last\n    vlan_id: 254\n    onboarding_date: \"2026-01-01\"\n    status: active\n"
    with pytest.raises(creg.RegistrationError) as info:
        do_register(full)
    assert info.value.code == "registry_exhausted" and info.value.exit_code == 3


def test_reserved_and_decommissioned_and_already_registered():
    fake = FakeGitLab()
    with pytest.raises(creg.RegistrationError) as info:
        text = manifest("newproj")
        eff = effective(text)
        eff["slug"] = "traefik"
        creg.register(eff, text, POLICY, creg.GitLab(ENV, fake), today=TODAY)
    assert info.value.code == "registration_denied"
    fake.branches["main"][gate.REGISTRY] += b"  - slug: oldone\n    vlan_id: 230\n    onboarding_date: \"2025-01-01\"\n    status: decommissioned\n"
    with pytest.raises(creg.RegistrationError) as info:
        do_register(fake, slug="oldone")
    assert info.value.context.get("reason") == "decommissioned"
    # The fake's copy of the committed registry with dronefleet active again (the committed rows are all decommissioned since
    # 2026-12-13); its ledger rows are in the fake's copy of the committed ledger.
    text = fake.branches["main"][gate.REGISTRY].decode()
    start = text.index("- slug: dronefleet")
    row_end = text.index("- slug:", start + 1)
    row = text[start:row_end].replace("status: decommissioned", "status: active")
    fake.branches["main"][gate.REGISTRY] = (text[:start] + row + text[row_end:]).encode()
    out = do_register(fake, slug="dronefleet")
    assert out["already_registered"] is True and out["vlan_id"] == 100 and fake.mrs == []


def test_missing_gitlab_variables_are_named_not_valued():
    with pytest.raises(creg.RegistrationError) as info:
        creg.GitLab({"CI_PROJECT_ID": "7"})
    assert "CI_API_V4_URL" in str(info.value) and info.value.exit_code == 2


# --- the launcher action and the checkout rules ------------------------------------------------------------------------------------


ENV_TEXT = ("PROXMOX_ENDPOINT=https://192.0.2.1:8006\nPROXMOX_API_TOKEN=SENTINEL-token-ABC123\nPROXMOX_NODE_NAME=node1\n"
            "PROXMOX_LXC_TEMPLATE=local:vztmpl/debian-12.tar.zst\nPLATFORM_DOMAIN=platform.example.test\nPLATFORM_ENVIRONMENT=dev\n"
            "REGISTRATION_MODE=gitlab\n")  # the v0.19.0 behaviour these tests assert; local mode: test_local_mode_*.py


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "infra" / "platform-foundation").mkdir(parents=True)
    shutil.copy(REPO / gate.POLICY, root / gate.POLICY)
    shutil.copy(REPO / gate.REGISTRY, root / gate.REGISTRY)
    (root / "cluster.dev.env").write_text(ENV_TEXT, encoding="utf-8")
    (root / "infra" / "projects" / "newproj").mkdir(parents=True)
    (root / "infra" / "projects" / "newproj" / "consumer-manifest.yml").write_bytes(manifest())
    monkeypatch.chdir(root)
    return root


def launch(repo, fake, wait=0, update=None):
    out = io.StringIO()
    clock = iter(range(0, 100000, 10))
    code = ca.run_register("infra/projects/newproj/consumer-manifest.yml", "cluster.dev.env", "json", wait, 2, out=out,
                           gitlab=creg.GitLab(ENV, fake), state_dir=repo / ".apply-state", repo_root=repo, environ=ENV, today=TODAY,
                           sleep=lambda _s: None, clock=lambda: next(clock), update_checkout=update)
    doc = json.loads(out.getvalue())
    assert res.validate_result(doc) == [], res.validate_result(doc)
    return code, doc


def test_register_without_wait_exits_10_with_the_merge_request(repo):  # AP-EXIT-01
    code, doc = launch(repo, FakeGitLab())
    assert code == 10 and doc["outcome"] == "registration_pending" and doc["action"] == "register"
    assert doc["registration"]["merged"] is False and doc["registration"]["merge_request"].startswith("https://")
    assert "SENTINEL" not in json.dumps(doc)


def test_checkout_update_rules(repo):  # AT-REG09, AT-L05
    fake = FakeGitLab()
    fake.merge_after_polls = 1
    seen = {}

    def update(root, target):
        from consumer_apply_lock import probe

        seen["held"] = probe(repo / ".apply-state")
        return True, "cmd"

    code, doc = launch(repo, fake, wait=900, update=update)
    assert code == 0 and doc["registration"]["merged"] is True and seen["held"]["holder_action"] == "register", "only under the lock"
    fake2 = FakeGitLab()
    fake2.merge_after_polls = 1
    code, doc = launch(repo, fake2, wait=900, update=lambda r, t: (False, "git fetch origin main && git merge --ff-only origin/main"))
    assert code == 10 and doc["errors"][0]["code"] == "checkout_not_current" and "merge --ff-only" in doc["errors"][0]["remedy"]["command"]


def test_update_checkout_refuses_a_dirty_tree_or_another_branch(tmp_path):  # AT-REG09
    origin = tmp_path / "origin"
    clone = tmp_path / "clone"
    git = lambda cwd, *a: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)  # noqa: E731
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "config", "user.email", "t@example.test")
    git(origin, "config", "user.name", "t")
    (origin / "f").write_text("1")
    git(origin, "add", "f")
    git(origin, "commit", "-q", "-m", "1")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    (origin / "f").write_text("2")
    git(origin, "commit", "-q", "-am", "2")
    (clone / "f").write_text("dirty")
    ok, command = creg.update_checkout(clone, "main")
    assert ok is False and "ff-only" in command and (clone / "f").read_text() == "dirty", "a dirty tree is untouched"
    git(clone, "checkout", "-q", "--", "f")
    git(clone, "checkout", "-q", "-b", "other")
    assert creg.update_checkout(clone, "main")[0] is False
    git(clone, "checkout", "-q", "main")
    assert creg.update_checkout(clone, "main")[0] is True and (clone / "f").read_text() == "2"


def test_update_checkout_replaces_the_identical_untracked_manifest(tmp_path):  # AT-REG09, found live in AT-LV-08
    """The agent writes the manifest, then registers: the merged file arrives at the same untracked path. Identical: replaced.
    Different: nothing is touched and the update is refused."""
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    git = lambda cwd, *a: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)  # noqa: E731
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "config", "user.email", "t@example.test")
    git(origin, "config", "user.name", "t")
    (origin / "f").write_text("1")
    git(origin, "add", "f")
    git(origin, "commit", "-q", "-m", "1")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    manifest = b"schema_version: 2\nslug: x\n"
    (origin / "p").mkdir()
    (origin / "p" / "m.yml").write_bytes(manifest)
    git(origin, "add", "p")
    git(origin, "commit", "-q", "-m", "register x")
    (clone / "p").mkdir()
    (clone / "p" / "m.yml").write_bytes(manifest + b"# edited after register\n")
    assert creg.update_checkout(clone, "main")[0] is False
    assert (clone / "p" / "m.yml").read_bytes().endswith(b"# edited after register\n"), "a different file is never removed"
    (clone / "p" / "m.yml").write_bytes(manifest)
    assert creg.update_checkout(clone, "main")[0] is True
    assert (clone / "p" / "m.yml").read_bytes() == manifest
    assert subprocess.run(["git", "status", "--porcelain"], cwd=clone, capture_output=True, text=True).stdout == ""


def test_unregistered_slug_gives_exit_7_with_the_register_command(tmp_path, monkeypatch):  # AT-REG10
    from test_consumer_apply_launcher import FakeRunner, facts_doc, put_manifest

    root = tmp_path / "repo"
    (root / "infra" / "platform-foundation").mkdir(parents=True)
    shutil.copy(REPO / gate.POLICY, root / gate.POLICY)
    shutil.copy(REPO / gate.REGISTRY, root / gate.REGISTRY)
    (root / "cluster.dev.env").write_text(ENV_TEXT, encoding="utf-8")
    monkeypatch.chdir(root)
    manifest_rel = put_manifest(root)
    out = io.StringIO()
    code = ca.run_apply(manifest_rel, "cluster.dev.env", "json", 2, out=out,
                        runner=FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="slug_not_registered")),
                        state_dir=root / ".apply-state", repo_root=root, probe=lambda *a, **k: {})
    err = json.loads(out.getvalue())["errors"][0]
    assert code == 7 and err["remedy"]["kind"] == "retry" and "consumer_apply.py register --manifest" in err["remedy"]["command"]
    assert "--wait 1800" in err["remedy"]["command"] and err["retryable"] is False
    (root / gate.REGISTRY).write_text((root / gate.REGISTRY).read_text() + "  - slug: example-db\n    vlan_id: 240\n    onboarding_date: \"2025-01-01\"\n    status: decommissioned\n")
    out = io.StringIO()
    ca.run_apply(manifest_rel, "cluster.dev.env", "json", 2, out=out,
                 runner=FakeRunner(rc=2, facts=facts_doc(stopped="preflight", hint="slug_not_registered")),
                 state_dir=root / ".apply-state", repo_root=root, probe=lambda *a, **k: {})
    err = json.loads(out.getvalue())["errors"][0]
    assert err["remedy"]["kind"] == "operator" and err["context"] == {"reason": "decommissioned"}


def test_the_registration_gate_option_is_rejected_by_the_launcher_and_preflight():  # AT-G06
    launcher = (REPO / "scripts" / "installer" / "consumer_apply.py").read_text(encoding="utf-8")
    preflight = (REPO / "ansible" / "roles" / "consumer_preflight" / "tasks" / "main.yml").read_text(encoding="utf-8")
    assert "--registration-gate" not in launcher and "registration-gate" not in preflight
    assert ca.main(["apply", "--manifest", "m", "--cluster-env", "c", "--registration-gate"]) == 2
