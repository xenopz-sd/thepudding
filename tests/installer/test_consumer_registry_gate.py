"""The registration merge gate (manifest-apply-entrypoint S15): AT-G01 to AT-G11, MT-78.

The base tree is the committed registry, ledger and `_TEMPLATE/` of this checkout; the head tree is the base plus one registration built
by the real `consumer_register.plan_commit`. Each test breaks one rule. Offline.
"""
from __future__ import annotations
import base64
import datetime as dt
import subprocess
from pathlib import Path
import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
import consumer_manifest as cm
import consumer_policy
import consumer_register as creg
import consumer_registry_gate as gate
REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
TODAY = dt.date(2026, 12, 1)
POLICY = consumer_policy.load_policy(REPO / gate.POLICY)


def tracked(prefix: str) -> list[str]:
    return subprocess.run(["git", "ls-files", prefix], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()


def base_files() -> dict[str, bytes]:
    files = {p: (REPO / p).read_bytes() for p in tracked(gate.TEMPLATE)}
    files[gate.REGISTRY] = (REPO / gate.REGISTRY).read_bytes()
    files[gate.LEDGER] = (REPO / gate.LEDGER).read_bytes()
    return files


def manifest_for(slug: str, example: str = "full-dronefleet") -> bytes:
    data = yaml.safe_load((EXAMPLES / f"{example}.yml").read_text(encoding="utf-8"))
    text = (EXAMPLES / f"{example}.yml").read_text(encoding="utf-8").replace(data["slug"], slug)
    return text.encode()


def registration(slug: str = "newproj", example: str = "full-dronefleet", today: dt.date = TODAY):
    base = base_files()
    text = manifest_for(slug, example)
    effective = cm.validate_text(text.decode(), platform_domain="platform.example.test").effective
    template = {p: base[p] for p in tracked(gate.TEMPLATE)}
    allocation, actions = creg.plan_commit(effective, text, base[gate.REGISTRY], base[gate.LEDGER], template, today)
    head = dict(base)
    for action in actions:
        content = action["content"]
        head[action["file_path"]] = base64.b64decode(content) if action.get("encoding") == "base64" else content.encode()
    changed = [a["file_path"] for a in actions]
    return base, head, changed, allocation


def run(base, head, changed, tmp_path, symlinks=(), today=TODAY, policy=POLICY):
    return gate.evaluate(gate.Tree(base), gate.Tree(head, symlinks), changed, today=today, projects_dir=tmp_path, policy=policy)


def codes(violations) -> set[str]:
    return {v["code"] for v in violations}


def test_a_clean_registration_passes(tmp_path):
    base, head, changed, allocation = registration()
    assert run(base, head, changed, tmp_path) == []
    assert allocation.vlan_id == max(r["vlan_id"] for r in yaml.safe_load(base[gate.REGISTRY])["projects"]) + 1


def test_rule_1_changed_paths(tmp_path):  # AT-G01
    base, head, changed, _ = registration()
    head["README.md"] = b"x"
    assert "path_not_allowed" in codes(run(base, head, changed + ["README.md"], tmp_path))
    head2 = dict(head)
    head2["infra/projects/other/consumer-manifest.yml"] = b"slug: other\n"
    assert "one_project_directory" in codes(run(base, head2, changed + ["infra/projects/other/consumer-manifest.yml"], tmp_path))


def test_rule_2_append_only(tmp_path):  # AT-G02
    base, head, changed, _ = registration()
    edited = dict(head)
    edited[gate.REGISTRY] = head[gate.REGISTRY].replace(b"vlan_id: 101", b"vlan_id: 99", 1)
    assert "not_append_only" in codes(run(base, edited, changed, tmp_path))
    two = dict(head)
    two[gate.REGISTRY] = head[gate.REGISTRY] + b"  - slug: another\n    vlan_id: 250\n    onboarding_date: \"2026-12-01\"\n    status: active\n"
    assert "one_registry_row" in codes(run(base, two, changed, tmp_path))
    ledger = dict(head)
    ledger[gate.LEDGER] = head[gate.LEDGER].replace(b"host_index: 2", b"host_index: 9", 1)
    assert "not_append_only" in codes(run(base, ledger, changed, tmp_path))


@pytest.mark.parametrize("slug, code", [("Bad_Slug", "slug_pattern"), ("a--b", "slug_pattern"), ("traefik", "slug_reserved"),
                                        ("dronefleet", "slug_present")])
def test_rule_3_slug(tmp_path, slug, code):  # AT-G03
    base, head, changed, _ = registration()
    bad = dict(head)
    bad[gate.REGISTRY] = head[gate.REGISTRY].replace(b"- slug: newproj\n", f"- slug: {slug}\n".encode())
    assert code in codes(run(base, bad, changed, tmp_path))


def test_rule_3_a_decommissioned_slug_is_present_too(tmp_path):  # AT-G03
    base, head, changed, _ = registration()
    base = dict(base)
    head = dict(head)
    extra = b"  - slug: newproj\n    vlan_id: 200\n    onboarding_date: \"2025-01-01\"\n    status: decommissioned\n"
    base[gate.REGISTRY] += extra
    head[gate.REGISTRY] = base[gate.REGISTRY] + head[gate.REGISTRY][len(base[gate.REGISTRY]) - len(extra):]
    assert "slug_present" in codes(run(base, head, changed, tmp_path))


@pytest.mark.parametrize("vlan", [100, 101, 255, 0])
def test_rule_4_vlan(tmp_path, vlan):  # AT-G04
    base, head, changed, allocation = registration()
    bad = dict(head)
    bad[gate.REGISTRY] = head[gate.REGISTRY].replace(f"vlan_id: {allocation.vlan_id}\n    onboarding_date".encode(),
                                                     f"vlan_id: {vlan}\n    onboarding_date".encode())
    assert "vlan_id" in codes(run(base, bad, changed, tmp_path))


def test_rule_5_ledger_rows(tmp_path):  # AT-G05
    base, head, changed, allocation = registration()
    bad = dict(head)
    bad[gate.LEDGER] = head[gate.LEDGER].replace(b"host_index: 1\n  status: allocated\n", b"host_index: 7\n  status: allocated\n")
    bad[gate.LEDGER] = bad[gate.LEDGER] if bad[gate.LEDGER] != head[gate.LEDGER] else head[gate.LEDGER][:-1] + b"\n  - role_code: extra\n    instance: 1\n    host_index: 0\n    status: allocated\n"
    assert {"ledger_rows", "ledger_duplicate"} & codes(run(base, bad, changed, tmp_path))
    missing = dict(head)
    missing[gate.LEDGER] = base[gate.LEDGER]
    assert "ledger_rows" in codes(run(base, missing, changed, tmp_path))


def test_rule_6_manifest_passes_without_environment_gates(tmp_path):  # AT-G06
    base, head, changed, _ = registration(example="dev-flags")
    assert run(base, head, changed, tmp_path) == [], "dev_flag_denied is evaluated at apply, not by the gate"
    invalid = dict(head)
    path = "infra/projects/newproj/consumer-manifest.yml"
    invalid[path] = head[path] + b"\nunknown_key: 1\n"
    assert "manifest_invalid" in codes(run(base, invalid, changed, tmp_path))


def test_rule_6_a_host_collision_with_a_committed_sibling_fails(tmp_path):  # AT-G06
    sibling = tmp_path / "other-project"
    sibling.mkdir()
    (sibling / "consumer-manifest.yml").write_text(manifest_for("other-project", "workload-expose").decode().replace("host: example-shop", "host: taken-host"),
                                                   encoding="utf-8")
    base, head, changed, _ = registration(example="workload-expose")
    path = "infra/projects/newproj/consumer-manifest.yml"
    head[path] = head[path].replace(b"host: example-shop", b"host: taken-host")
    assert "manifest_invalid" in codes(run(base, head, changed, tmp_path))


def test_rule_7_template_bytes_are_pinned(tmp_path):  # AT-G07
    base, head, changed, _ = registration()
    main_tf = "infra/projects/newproj/main.tf"
    changed_byte = dict(head)
    changed_byte[main_tf] = head[main_tf] + b" "
    assert "template_changed" in codes(run(base, changed_byte, changed, tmp_path))
    extra = dict(head)
    extra["infra/projects/newproj/extra.tf"] = b"resource \"x\" \"y\" {}\n"
    assert "extra_file" in codes(run(base, extra, changed + ["infra/projects/newproj/extra.tf"], tmp_path))
    gone = dict(head)
    del gone[main_tf]
    assert "missing_file" in codes(run(base, gone, changed, tmp_path))
    assert "symlink" in codes(run(base, head, changed, tmp_path, symlinks=[main_tf]))
    lock = "infra/projects/newproj/.terraform.lock.hcl"
    hcl = dict(head)
    hcl[lock] = head[lock].replace(b"version", b"versioN", 1)
    assert "template_changed" in codes(run(base, hcl, changed, tmp_path))


@pytest.mark.parametrize("path", [gate.POLICY, ".gitlab-ci.yml", "scripts/installer/consumer_registry_gate.py", "infra/projects/_TEMPLATE/main.tf"])
def test_rule_8_forbidden_paths(tmp_path, path):  # AT-G08, MC-SEC-07
    base, head, changed, _ = registration()
    head = dict(head)
    head[path] = b"changed"
    assert "forbidden_path" in codes(run(base, head, changed + [path], tmp_path))


def test_rule_9_daily_limit(tmp_path):  # AT-G09
    base, head, changed, allocation = registration()
    # The base is the live registry, which may already hold rows dated TODAY (a real registration). Top it up to nine.
    already = sum(1 for r in yaml.safe_load(base[gate.REGISTRY])["projects"] if str(r.get("onboarding_date")) == TODAY.isoformat())
    assert already <= 9, "the live registry already holds ten registrations dated TODAY; move TODAY"
    rows = "".join(f"  - slug: today-{i}\n    vlan_id: {200 + i}\n    onboarding_date: \"{TODAY.isoformat()}\"\n    status: active\n"
                   for i in range(9 - already))
    base9 = dict(base)
    base9[gate.REGISTRY] = base[gate.REGISTRY] + rows.encode()
    head9 = dict(head)
    head9[gate.REGISTRY] = base9[gate.REGISTRY] + head[gate.REGISTRY][len(base[gate.REGISTRY]):].replace(
        f"vlan_id: {allocation.vlan_id}".encode(), b"vlan_id: 209")
    assert "daily_limit" not in codes(run(base9, head9, changed, tmp_path)), "the tenth passes"
    base10 = dict(base9)
    base10[gate.REGISTRY] += f"  - slug: today-9\n    vlan_id: 209\n    onboarding_date: \"{TODAY.isoformat()}\"\n    status: active\n".encode()
    head10 = dict(head9)
    head10[gate.REGISTRY] = base10[gate.REGISTRY] + head[gate.REGISTRY][len(base[gate.REGISTRY]):].replace(
        f"vlan_id: {allocation.vlan_id}".encode(), b"vlan_id: 210")
    assert "daily_limit" in codes(run(base10, head10, changed, tmp_path)), "the eleventh fails with the default 10"
    yesterday = dict(head)
    # Change only the added row's date, not a live row that happens to be dated TODAY.
    yesterday[gate.REGISTRY] = base[gate.REGISTRY] + head[gate.REGISTRY][len(base[gate.REGISTRY]):].replace(TODAY.isoformat().encode(), b"2026-11-30")
    assert "onboarding_date" in codes(run(base, yesterday, changed, tmp_path))
    strict = consumer_policy.Policy(POLICY.reserved_names, POLICY.quotas, POLICY.environments, {"max_per_day": already + 1})
    assert "daily_limit" not in codes(run(base, head, changed, tmp_path, policy=strict))


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(extra=st.lists(st.from_regex(r"[a-z][a-z0-9_./-]{0,40}", fullmatch=True), min_size=1, max_size=3))
def test_gate_never_accepts_a_path_outside_rule_1(tmp_path, extra):  # AT-G10
    base, head, changed, _ = registration()
    outside = [p for p in extra if not (p.startswith("infra/projects/newproj/") or p in (gate.REGISTRY, gate.LEDGER))]
    if not outside:
        return
    head = dict(head)
    for path in outside:
        head[path] = b"x"
    assert run(base, head, changed + outside, tmp_path) != []


def test_ci_job_calls_the_module():  # AT-G11
    ci = yaml.safe_load((REPO / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    job = ci["registry:gate"]
    assert "allow_failure" not in job, "required since S15b (AT-LV-08)"
    assert "onboard" in job["rules"][0]["if"] and "ledger" in job["rules"][0]["if"] and "merge_request_event" in job["rules"][0]["if"]
    script = " ".join(job["script"])
    assert "scripts/installer/consumer_registry_gate.py --target-ref" in script
    assert "python -c" not in script and "yq" not in script, "no inline rules in the job"


def test_the_gate_module_owns_every_rule():  # MT-78
    text = (REPO / "scripts" / "installer" / "consumer_registry_gate.py").read_text(encoding="utf-8")
    for n in range(1, 10):
        assert f"_violation({n}," in text, n


def test_the_gate_runs_against_real_git_refs(tmp_path):  # AT-G11 (the CLI path)
    repo = tmp_path / "r"
    repo.mkdir()
    git = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)  # noqa: E731
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.test")
    git("config", "user.name", "t")
    base, head, changed, _ = registration()
    for path, content in base.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(content)
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "onboard/newproj")
    for path in changed:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(head[path])
    git("add", "-A")
    git("commit", "-q", "-m", "register")
    original = gate.REPO_ROOT
    try:
        gate.REPO_ROOT = repo
        (repo / "infra" / "platform-foundation" / "consumer-policy.yaml").write_bytes((REPO / gate.POLICY).read_bytes())
        assert gate.main(["--target-ref", "main", "--today", TODAY.isoformat()]) == 0
        # The target moves on after the branch was made (AT-LV-08): the gate checks the merged result, so the branch still passes.
        git("checkout", "-q", "main")
        (repo / "docs-moved-on.md").write_text("later work on main\n")
        git("add", "-A")
        git("commit", "-q", "-m", "main moves on")
        assert gate.main(["--target-ref", "main", "--head-ref", "onboard/newproj", "--today", TODAY.isoformat()]) == 0
        # A conflicting change on the target fails closed.
        (repo / gate.REGISTRY).write_bytes(head[gate.REGISTRY] + b"# conflicting\n")
        git("add", "-A")
        git("commit", "-q", "-m", "conflict")
        assert gate.main(["--target-ref", "main", "--head-ref", "onboard/newproj", "--today", TODAY.isoformat()]) == 1
    finally:
        gate.REPO_ROOT = original
