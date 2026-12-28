"""The public release export (fix-release-empty-registry, F-TP-21).

The export is an allowlist of the tracked tree. It must not contain the maintainer's project registry rows, host-index rows of projects, or any name of
``scripts/release/private-names.txt``. Every tracked file must be classified as public or private, so a new file is a decision. A fresh installation from
the export allocates VLAN 100 first and serves no project VLAN.

This test file is itself private (it reads the private-names list, which the export never carries). Offline: git and the file system only.
"""
from __future__ import annotations
import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
RELEASE = REPO / "scripts" / "release"
sys.path.insert(0, str(RELEASE))
sys.path.insert(0, str(REPO / "infra" / "platform-foundation" / "scripts"))

import export_public as ex  # noqa: E402


def private_names() -> list[str]:
    return [line.strip() for line in (RELEASE / "private-names.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    out = tmp_path_factory.mktemp("export") / "thepudding"
    report = ex.export(REPO, out)
    return out, report


def _files(root: Path):
    for path in sorted(root.rglob("*")):
        if path.is_file():
            yield path


# --- the leak test (R5, AC-1, AC-2) --------------------------------------------------------------------------------------------------------------


def test_the_exported_registry_has_no_project_rows(exported):
    out, _ = exported
    doc = yaml.safe_load((out / "infra" / "platform-foundation" / "projects.yaml").read_text(encoding="utf-8"))
    assert doc == {"projects": []}


def test_the_exported_ledger_holds_only_the_platform_vlan(exported):
    out, _ = exported
    doc = yaml.safe_load((out / "infra" / "platform-foundation" / "host-indices.yaml").read_text(encoding="utf-8"))
    assert set(doc) == {20}


def test_no_private_name_appears_in_the_export(exported):
    out, _ = exported
    names = private_names()
    assert names, "the private-names list is empty"
    found = []
    for path in _files(out):
        rel = path.relative_to(out).as_posix()
        try:
            text = path.read_text(encoding="utf-8").lower()
        except UnicodeDecodeError:
            text = path.read_bytes().decode("latin-1").lower()
        for index, name in enumerate(names):
            if name.lower() in rel.lower() or name.lower() in text:
                found.append(f"{rel} (private name #{index})")  # never the matched text
    assert not found, found


def test_the_export_carries_no_private_path(exported):
    out, _ = exported
    for rel in (".kiro", "docs/audit", "scripts/release/private-names.txt", "scripts/release/private-paths.txt",
                "scripts/installer/throwaway-clusters.yml", "PLANNING.md", "tests/installer/test_release_export.py"):
        assert not (out / rel).exists(), rel


def test_a_seeded_leak_is_detected(tmp_path):  # AC-5: the check fails when a private name reaches an allowlisted file
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(REPO), str(work)], check=True)
    (work / "scripts" / "release").mkdir(parents=True, exist_ok=True)
    for name in ("private-names.txt", "public-allowlist.txt", "private-paths.txt", "export_public.py"):
        shutil.copy(RELEASE / name, work / "scripts" / "release" / name)  # the working tree's lists, committed or not
    before = ex.find_leaks(ex.export(work, tmp_path / "before"), tmp_path / "before", private_names())
    assert not any(leak.startswith("LICENSE.md") for leak in before)
    target = work / "LICENSE.md"
    target.write_text(target.read_text(encoding="utf-8") + "\n" + private_names()[0].upper() + "\n", encoding="utf-8")
    after = ex.find_leaks(ex.export(work, tmp_path / "after"), tmp_path / "after", private_names())
    assert any(leak.startswith("LICENSE.md") for leak in after)
    assert all(name.lower() not in leak.lower() for leak in after for name in private_names()), "the report never shows a private name"


# --- classification (R2, AC-3) --------------------------------------------------------------------------------------------------------------------


def test_every_tracked_file_is_classified():
    unclassified = ex.unclassified(REPO)
    assert not unclassified, unclassified[:20]


def test_an_unclassified_path_is_reported(tmp_path):
    rules = ex.Rules(public=("README.md",), private=(".kiro/",))
    assert ex.classify("new-top-level/thing.md", rules) is None
    assert ex.classify("README.md", rules) == "public"
    assert ex.classify(".kiro/specs/x.md", rules) == "private"


def test_private_wins_over_public():
    rules = ex.Rules(public=("scripts/",), private=("scripts/release/private-names.txt",))
    assert ex.classify("scripts/release/private-names.txt", rules) == "private"
    assert ex.classify("scripts/release/export_public.py", rules) == "public"


# --- sanitising (R3) -------------------------------------------------------------------------------------------------------------------------------


def test_the_sanitisers_refuse_an_unknown_ledger_shape():
    with pytest.raises(ex.ExportError):
        ex.sanitise_projects("# header\nsomething_else: 1\n")
    with pytest.raises(ex.ExportError):
        ex.sanitise_host_indices("# header\n100:\n- svc_code: svc01\n")  # no platform VLAN 20


def test_the_registry_header_is_kept():
    text = (REPO / "infra" / "platform-foundation" / "projects.yaml").read_text(encoding="utf-8")
    header = text.split("\nprojects:", 1)[0]
    assert ex.sanitise_projects(text).startswith(header)


def test_the_ledger_keeps_the_vlan_20_block_byte_for_byte():
    text = (REPO / "infra" / "platform-foundation" / "host-indices.yaml").read_text(encoding="utf-8")
    original = yaml.safe_load(text)
    assert yaml.safe_load(ex.sanitise_host_indices(text)) == {20: original[20]}


# --- a fresh installation (R4, AC-4) --------------------------------------------------------------------------------------------------------------


def test_a_fresh_export_allocates_vlan_100_and_serves_no_project_vlan(exported):
    import onboard_project as op
    from netfoundation import registry_views as rv
    out, _ = exported
    registry = yaml.safe_load((out / "infra" / "platform-foundation" / "projects.yaml").read_text(encoding="utf-8"))
    assert op.allocate(registry, "first-app").vlan_id == 100
    assert rv.active_vlan_ids(registry) == []


def test_the_first_registration_runs_on_the_export_itself(exported, tmp_path):  # AC-11: `projects: []` + appended text was invalid YAML
    sys.path.insert(0, str(REPO / "scripts" / "installer"))
    out, _ = exported
    work = tmp_path / "thepudding"
    shutil.copytree(out, work, symlinks=True)
    sys.path.insert(0, str(work / "scripts" / "installer"))
    import consumer_local as cl
    cluster = cl.Cluster((), ())
    for slug, vlan in (("first-app", 100), ("second-app", 101)):
        plan = cl.plan_registration(work, {"slug": slug, "database": {}}, cluster)
        assert plan.vlan_id == vlan
        cl.apply_registration(work, plan)
        rows = yaml.safe_load((work / cl.REGISTRY).read_text(encoding="utf-8"))["projects"]
        assert [r["slug"] for r in rows][-1] == slug and rows[-1]["vlan_id"] == vlan and rows[-1]["status"] == "active"
    ledger = yaml.safe_load((work / cl.LEDGER).read_text(encoding="utf-8"))
    assert {100, 101} <= set(ledger), "the ledger rows of both projects were written"


# --- determinism and links (R7a) -------------------------------------------------------------------------------------------------------------------


def test_the_export_is_deterministic(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    ex.export(REPO, a)
    ex.export(REPO, b)
    digest = lambda root: {p.relative_to(root).as_posix(): p.read_bytes() for p in _files(root)}  # noqa: E731
    assert digest(a) == digest(b)


def test_no_shipped_document_links_to_a_path_outside_the_export(exported):
    out, report = exported
    assert report["dangling_links"] == [], report["dangling_links"][:20]


def test_a_link_to_a_private_path_becomes_its_text():
    private = {".kiro/specs/x/requirements.md", ".kiro/specs/x/design.md"}
    text = "See [the spec](../.kiro/specs/x/) and [the site](https://example.org) and [ours](./CONSUMER-JOURNEY.md#top)."
    got = ex.unwrap_private_links(text, "docs/README.md", private)
    assert got == "See the spec and [the site](https://example.org) and [ours](./CONSUMER-JOURNEY.md#top)."
    nested = "in [`#[[file:.kiro/specs/x/design.md]]`](../../.kiro/specs/x/design.md)."
    assert ex.unwrap_private_links(nested, "a/b/README.md", private) == "in `#[[file:.kiro/specs/x/design.md]]`."


def test_link_unwrapping_changes_only_markdown_links_to_private_paths(exported):
    out, report = exported
    assert report["unwrapped_links"] > 0
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert "](./.kiro/" not in readme and "](./docs/" in readme


def test_the_report_lists_what_was_left_out(exported):
    _, report = exported
    assert report["files"] > 0 and report["private"] > 0
    json.dumps(report)  # the report is plain data


def test_the_output_parent_is_created(tmp_path):
    out = tmp_path / "does" / "not" / "exist" / "thepudding"
    report = ex.export(REPO, out)
    assert (out / "README.md").is_file() and report["files"] > 0
    assert not list((tmp_path / "does" / "not" / "exist").glob(".export-*")), "no staging directory is left behind"


def test_an_export_from_git_objects_equals_the_export_of_the_checkout(tmp_path):  # the CI job exports --ref <tag sha>
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(REPO), str(work)], check=True)
    (work / "scripts" / "release").mkdir(parents=True, exist_ok=True)
    for name in ("private-names.txt", "public-allowlist.txt", "private-paths.txt", "export_public.py"):
        shutil.copy(RELEASE / name, work / "scripts" / "release" / name)
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), "-c", "user.email=t@invalid", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "lists"], check=True)
    a = ex.export(work, tmp_path / "from-tree")
    b = ex.export(work, tmp_path / "from-ref", ref="HEAD")
    assert a["files"] == b["files"]
    tree = {p.relative_to(tmp_path / "from-tree").as_posix(): (p.read_bytes(), p.stat().st_mode & 0o777) for p in _files(tmp_path / "from-tree")}
    ref = {p.relative_to(tmp_path / "from-ref").as_posix(): (p.read_bytes(), p.stat().st_mode & 0o777) for p in _files(tmp_path / "from-ref")}
    assert tree == ref


def test_every_other_exported_file_is_byte_identical_to_its_source(exported):
    """The exporter may (a) sanitise the two ledgers and (b) turn links to excluded paths into their link text. Nothing else (owner decision on !250)."""
    out, _ = exported
    rules = ex.load_rules(RELEASE)
    private = {rel for rel in subprocess.run(["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True, check=True).stdout.splitlines()
               if ex.classify(rel, rules) == "private"}
    changed = []
    for path in _files(out):
        rel = path.relative_to(out).as_posix()
        if rel in (ex.REGISTRY, ex.LEDGER):
            continue
        source = (REPO / rel).read_bytes()
        got = path.read_bytes()
        if got == source:
            continue
        if rel.endswith(".md") and got == ex.unwrap_private_links(source.decode("utf-8"), rel, private).encode("utf-8"):
            continue  # only link conversions differ
        changed.append(rel)
    assert not changed, changed[:20]


def test_a_converted_link_keeps_its_text_and_removes_only_the_target():
    private = {".kiro/specs/x/requirements.md"}
    before = "Read [the **spec** text](.kiro/specs/x/requirements.md) now."
    after = ex.unwrap_private_links(before, "README.md", private)
    assert after == "Read the **spec** text now."
    assert ex.unwrap_private_links("![diagram](.kiro/specs/x/requirements.md)", "README.md", private) == "![diagram](.kiro/specs/x/requirements.md)"


def test_the_example_deploys_from_the_export_without_git(exported):  # AC-11: a release unpacked from an archive has no .git
    import importlib.util
    out, _ = exported
    assert not (out / ".git").exists()
    sys.path.insert(0, str(out / "scripts" / "installer"))
    cspec = importlib.util.spec_from_file_location("exported_consumer_deploy", out / "scripts" / "installer" / "consumer_deploy.py")
    cdep = importlib.util.module_from_spec(cspec)
    cspec.loader.exec_module(cdep)  # the export's own module, not the checkout's
    app = out / "examples" / "notes-app"
    with pytest.raises(cdep.DeployError) as exc:
        cdep.context_files(app, no_git=False)
    assert exc.value.code == "context_not_git" and "--no-git" in exc.value.description
    assert cdep.context_files(app, no_git=True) == ["Dockerfile", "README.md", "app.py", "compose.yaml", "consumer-manifest.yml", "deploy.py"]
    spec = importlib.util.spec_from_file_location("exported_notes_deploy", app / "deploy.py")
    assert 'add_argument("--no-git"' in (app / "deploy.py").read_text(encoding="utf-8") and spec is not None
# --- the release gate runs the consumer path for real (AC-12 run 1, 2026-12-15) ---------------------------------------------------------------
# Two defects reached AC-12 although every offline test was green: the goldens render a task in the play host's context, where a delegated task's
# connection vars are templated in the delegated host's, and a teardown never ran after a run that stopped early. The two tests below run the
# real consumer path under ansible-core. The release job must run them, inside the export, and must not skip them.
CONSUMER_PATH_TESTS = ("tests/installer/test_delegated_connection_vars.py", "tests/installer/test_teardown_partial_state.py")
CONSUMER_PATH_NEEDS = ("tests/installer/fake_bao.py", "examples/notes-app/consumer-manifest.yml",
                       "ansible/playbooks/project-consumer-bootstrap.yml", "ansible/roles/consumer_clean_slate/tasks/main.yml")
def _ci() -> dict:
    return yaml.safe_load((REPO / ".gitlab-ci.yml").read_text(encoding="utf-8"))
def test_the_consumer_path_tests_are_in_the_public_export_with_what_they_need():
    rules = ex.load_rules()
    for path in CONSUMER_PATH_TESTS + CONSUMER_PATH_NEEDS:
        assert (REPO / path).is_file(), path
        assert ex.classify(path, rules) == "public", f"{path} must be in the export: the release job runs the suites inside it"
def test_the_consumer_path_tests_fail_instead_of_skipping_when_the_gate_requires_ansible():
    for path in CONSUMER_PATH_TESTS:
        text = (REPO / path).read_text(encoding="utf-8")
        assert 'os.environ.get("THEPUDDING_REQUIRE_ANSIBLE") != "1"' in text, path
        assert "needs_ansible" in text and "@needs_ansible" in text, path
def test_the_release_job_and_the_installer_job_run_the_whole_installer_suite_with_ansible_required():
    ci = _ci()
    release = ci["release:export"]
    script = "\n".join(release["script"]) if isinstance(release["script"], list) else release["script"]
    # the whole suite: no path below tests/installer, no -k/-m/--deselect; only the xdist worker count may be added
    whole = r'^\s*-?\s*python -m pytest(?: -n "\$PYTEST_WORKERS")? tests/installer\s*$'
    assert re.search(whole, script, re.M), "the release job runs every installer test inside the export"
    assert release["variables"]["THEPUDDING_REQUIRE_ANSIBLE"] == "1"
    installer = ci["pytest:installer"]
    assert installer["variables"]["THEPUDDING_REQUIRE_ANSIBLE"] == "1"
    assert any(re.search(whole, line) for line in installer["script"]), "the installer job runs every installer test"
    assert 'python -m pip install "ansible==$ANSIBLE_PACKAGE_VERSION"' in "\n".join(release["script"])  # the collections, from PyPI
def _git_repo(tmp_path):
    """A clone with a bare `origin`: main pushed, a tag v9.9.9 on it, and a branch commit not on main."""
    def git(cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@invalid", "-c", "user.name=t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    (work / "a.txt").write_text("a\n")
    git(work, "add", "a.txt")
    git(work, "commit", "-qm", "a")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "main")
    git(work, "fetch", "-q", "origin")
    git(work, "tag", "v9.9.9")
    git(work, "checkout", "-qb", "feature")
    (work / "b.txt").write_text("b\n")
    git(work, "add", "b.txt")
    git(work, "commit", "-qm", "b")
    return work, git


def test_an_export_is_made_from_origin_main_or_a_tag_only(tmp_path):  # owner 2026-12-17: always export from origin/main
    work, git = _git_repo(tmp_path)
    main_sha = git(work, "rev-parse", "origin/main")
    assert ex.source_basis(work, "origin/main") == {"commit": main_sha, "basis": "origin/main"}
    assert ex.source_basis(work, "v9.9.9") == {"commit": main_sha, "basis": "tag v9.9.9"}
    with pytest.raises(ex.SourceRefused, match="is not origin/main"):
        ex.source_basis(work, "feature")
    with pytest.raises(ex.SourceRefused, match="is not origin/main"):
        ex.source_basis(work, None)  # HEAD is the feature commit
    assert ex.source_basis(work, "feature", test_export=True)["basis"] == "test_export"


def test_a_stale_origin_main_and_a_dirty_tree_are_refused(tmp_path):
    work, git = _git_repo(tmp_path)
    git(work, "checkout", "-q", "main")
    assert ex.source_basis(work, None)["basis"] == "origin/main"
    (work / "a.txt").write_text("changed\n")
    with pytest.raises(ex.SourceRefused, match="uncommitted changes"):
        ex.source_basis(work, None)
    git(work, "checkout", "-q", "--", "a.txt")
    other = tmp_path / "other"  # someone else pushes to main: the local origin/main is now behind
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], check=True)
    (other / "c.txt").write_text("c\n")
    git(other, "add", "c.txt")
    git(other, "commit", "-qm", "c")
    git(other, "push", "-q", "origin", "main")
    with pytest.raises(ex.SourceRefused, match="git fetch origin"):
        ex.source_basis(work, "origin/main")


def test_the_launcher_refuses_a_branch_export_with_exit_3_and_writes_nothing(tmp_path, capsys):
    work, _git = _git_repo(tmp_path)
    out = tmp_path / "out"
    assert ex.main(["--repo", str(work), "--ref", "feature", "--out", str(out)]) == 3
    assert json.loads(capsys.readouterr().out)["outcome"] == "refused_source"
    assert not out.exists()


def test_the_release_job_exports_the_tag_by_name():
    ci = yaml.safe_load((REPO / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    script = "\n".join(ci["release:export"]["script"])
    assert 'EXPORT_REF="$CI_COMMIT_TAG"' in script and 'export_public.py --ref "$EXPORT_REF" $EXPORT_FLAGS --out' in script, \
        "a tag is exported by its name (without --test-export)"


def test_every_exported_test_module_imports_only_exported_test_modules(exported):
    """An exported test that imports a private test module (a shared fake or fixture helper) cannot be collected inside the export,
    and the tag job runs the export's own suites there: v0.23.0's release:export failed on two such tests. Every exported module of
    tests/installer may import only sibling modules that are exported too (imports inside functions included)."""
    out, _ = exported
    siblings = {p.stem for p in (REPO / "tests" / "installer").glob("*.py")}
    shipped = {p.stem for p in (out / "tests" / "installer").glob("*.py")}
    missing = {}
    for path in sorted((out / "tests" / "installer").glob("*.py")):
        names = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names.add(node.module.split(".")[0])
        bad = sorted(n for n in names if n in siblings and n not in shipped)
        if bad:
            missing[path.name] = bad
    assert not missing, f"exported tests import private test modules (add them to private-paths.txt): {missing}"


# --- the exporter and its lists are the exported commit's (owner decision 2026-12-18) -------------------------------------------------------


def test_an_exporter_whose_lists_differ_from_the_exported_commit_is_refused(tmp_path, monkeypatch, capsys):
    """v0.23.0's local test exports ran with another checkout's lists. Now a run whose exporter or lists differ from the exported
    commit's copies stops (exit 3, `refused_tooling`) before it writes anything, and names the files that differ."""
    other = tmp_path / "checkout"
    shutil.copytree(RELEASE, other / "scripts" / "release")
    (other / "scripts" / "release" / "private-paths.txt").write_text("tests/installer/\n", encoding="utf-8")
    monkeypatch.setattr(ex, "HERE", other / "scripts" / "release")
    out = tmp_path / "out"
    assert ex.main(["--repo", str(REPO), "--out", str(out), "--test-export"]) == 3
    doc = json.loads(capsys.readouterr().out)
    assert doc["outcome"] == "refused_tooling" and doc["differs"] == ["scripts/release/private-paths.txt"] and not out.exists()


def test_the_exporter_of_the_exported_tree_passes_the_check():
    assert ex.tooling_mismatch(REPO, None) == []


def test_the_lists_are_read_from_the_exported_commit_not_from_a_working_tree(tmp_path, monkeypatch):
    """With --ref, the rules come from that commit's objects: an export works although the lists of any working tree are unreadable."""
    monkeypatch.setattr(ex, "_read_list", lambda _path: (_ for _ in ()).throw(AssertionError("read a working-tree list")))
    report = ex.export(REPO, tmp_path / "out", "HEAD")
    assert report["files"] > 0 and not report["unclassified"]


def test_the_release_job_runs_on_tags_and_on_main_pushes_but_never_on_merge_requests():
    rules = [r.get("if", "") for r in _ci()["release:export"]["rules"]]
    assert any("CI_COMMIT_TAG" in r for r in rules)
    assert any("CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH" in r and '"push"' in r for r in rules)
    assert not any("merge_request" in r for r in rules)
    script = "\n".join(_ci()["release:export"]["script"])
    assert 'EXPORT_REF="$CI_COMMIT_SHA"; EXPORT_FLAGS="--test-export"' in script, "main exports its own commit as a test export"
