"""Policy tests: reserved names, uniqueness, quotas, environment gating (manifest-v2-contract S3).

Rows: MT-59a (policy schema fails closed on a typo), MT-66 (exit code 3), MT-70 to MT-77, MT-80
(fail closed), MT-95 (the reserved list covers every platform host), MT-98 (ten siblings, time guard).
``projects_dir`` is always a temporary directory built by the test, never ``infra/projects``. Offline.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from hypothesis import given, settings
from hypothesis import strategies as st

import consumer_manifest as cm
import consumer_policy as cp

REPO = Path(__file__).resolve().parents[2]
CLI = REPO / "scripts" / "installer" / "consumer_manifest.py"
EXAMPLES = REPO / "docs" / "examples" / "consumer-manifests"
DOMAIN = "platform.example.test"
POLICY_PATH = cp.DEFAULT_POLICY_PATH
POLICY = cp.load_policy(POLICY_PATH)


def v2(**blocks) -> dict:
    return {"schema_version": 2, "slug": "example", **blocks}


def run(manifest, env="prod", policy=POLICY, projects=None, domain=DOMAIN):
    return cm.validate_document(manifest, environment=env, platform_domain=domain, policy=policy, projects_dir=projects)


def pairs(result):
    return [(f.code, f.path) for f in result.errors]


def exposed(host: str | None = None, **extra) -> dict:
    expose = {"enabled": True, **({"host": host} if host else {})}
    return v2(secrets={}, workload={"enabled": True}, expose=expose, **extra)


def project(root: Path, slug: str, manifest: dict | str) -> None:
    (root / slug).mkdir(parents=True, exist_ok=True)
    text = manifest if isinstance(manifest, str) else yaml.safe_dump(manifest)
    (root / slug / "consumer-manifest.yml").write_text(text, encoding="utf-8")


# --- MT-59a: the policy file and its schema -------------------------------------------


def test_policy_schema_is_valid_closed_and_accepts_the_shipped_file():
    schema = json.loads(cp.POLICY_SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    assert schema["additionalProperties"] is False
    assert not list(Draft202012Validator(schema).iter_errors(yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))))


@pytest.mark.parametrize("edit", [
    lambda d: d.update(reserved_name=["x"]),                 # a typo for reserved_names
    lambda d: d["quotas"].update(workload_cout=1),           # a typo in a quota key
    lambda d: d["environments"]["dev"].update(denied_feature=[]),
    lambda d: d["environments"]["prod"].update(denied_features=["dev_mod"]),
    lambda d: d["quotas"].pop("sso_roles"),                  # a base quota is required
    lambda d: d["environments"].pop("acc"),
    lambda d: d.update(policy_version=2),
])
def test_a_typo_or_a_gap_in_the_policy_fails_closed(tmp_path, edit):
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    edit(data)
    bad = tmp_path / "policy.yaml"
    bad.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(cp.PolicyError) as exc:
        cp.load_policy(bad)
    assert "schema" in exc.value.reason


# --- MT-70, MT-71: reserved names ----------------------------------------------------------


@pytest.mark.parametrize("label", ["auth", "zitadel", "openbao", "traefik", "grafana", "s3", "mail", "web"])
def test_reserved_host_labels(label):  # MT-70
    result = run(exposed(label))
    assert pairs(result) == [("reserved_name", "/expose/host")]
    assert result.exit_code == 3
    assert result.errors[0].context["reserved"] == list(POLICY.reserved_names)


def test_the_python_source_holds_no_copy_of_the_reserved_list():  # MT-70
    assert '"zitadel"' not in (REPO / "scripts/installer/consumer_policy.py").read_text(encoding="utf-8")
    assert '"traefik"' not in (REPO / "scripts/installer/consumer_manifest.py").read_text(encoding="utf-8")


def test_an_operator_extended_label_is_reserved(tmp_path):
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    data["reserved_names"].append("billing")
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert pairs(run(exposed("billing"), policy=cp.load_policy(path))) == [("reserved_name", "/expose/host")]
    assert run(exposed("billing")).valid


def test_reserved_slug_and_derived_host():  # MT-71
    assert pairs(run({"schema_version": 2, "slug": "grafana"})) == [("reserved_name", "/slug")]
    # The default host is the slug, so a reserved slug is caught even when host is omitted.
    assert ("reserved_name", "/slug") in pairs(run({**exposed(), "slug": "mail"}))


# --- MT-72, MT-73, MT-74: uniqueness across projects -------------------------------------


def test_host_collision_with_sibling_projects(tmp_path):  # MT-72
    project(tmp_path, "example-owner", exposed("shop") | {"slug": "example-owner"})
    result = run({**exposed("shop"), "slug": "example-newcomer"}, projects=tmp_path)
    assert pairs(result) == [("host_collision", "/expose/host")]
    assert result.errors[0].context == {"conflicts_with": "example-owner"}
    assert run({**exposed("shop"), "slug": "example-newcomer"}, projects=tmp_path / "empty").valid
    # A project never collides with itself: validating the owner's own manifest from its directory.
    assert run({**exposed("shop"), "slug": "example-owner"}, projects=tmp_path).valid
    # The check is case-insensitive on host names.
    project(tmp_path, "example-upper", exposed("Shop") | {"slug": "example-upper"})
    assert ("host_collision", "/expose/host") in pairs(run({**exposed("shop"), "slug": "example-new2"}, projects=tmp_path))


def test_sibling_redirect_and_website_hosts_collide(tmp_path):  # MT-72
    owner = v2(slug="example-owner", secrets={}, workload={"enabled": True}, expose={"enabled": True, "host": "shop"},
               object_storage={"buckets": ["site"], "website": ["site"]},
               sso={"app_registrations": [{"name": "ui", "app_type": "public-spa", "redirect_uris": ["https://login.owner.example.test/cb"]}]})
    project(tmp_path, "example-owner", owner)
    mine = lambda uri: v2(slug="example-new", sso={"app_registrations": [{"name": "ui", "app_type": "public-spa", "redirect_uris": [uri]}]})  # noqa: E731
    for uri in (f"https://shop.{DOMAIN}/cb", "https://login.owner.example.test/cb", f"https://proj-example-owner-site.web.{DOMAIN}/cb"):
        assert pairs(run(mine(uri), projects=tmp_path)) == [("redirect_host_collision", "/sso/app_registrations/0/redirect_uris/0")], uri
    assert run(mine("https://elsewhere.example.test/cb"), projects=tmp_path).valid
    assert run(mine("https://localhost/cb"), projects=tmp_path).valid  # loopback hosts are exempt


def test_unparsable_and_odd_siblings_are_warnings_not_errors(tmp_path):  # MT-72
    project(tmp_path, "broken", "slug: [unclosed\n")
    project(tmp_path, "listy", "- a\n- b\n")
    project(tmp_path, "_TEMPLATE", exposed("shop") | {"slug": "template"})  # a directory starting with _ is skipped
    result = run({**exposed("shop"), "slug": "example-new"}, projects=tmp_path)
    assert result.valid and result.exit_code == 0
    assert sorted((w.code, w.severity) for w in result.warnings) == [("not_a_mapping", "warning"), ("yaml_syntax", "warning")]


@settings(max_examples=60, deadline=None)
@given(hosts=st.lists(st.sampled_from(["a1", "b2", "c3", "d4"]), min_size=1, max_size=4, unique=True), mine=st.sampled_from(["a1", "z9"]))
def test_cross_project_uniqueness_property(tmp_path_factory, hosts, mine):  # MT-73
    root = tmp_path_factory.mktemp("siblings")
    for i, host in enumerate(hosts):
        project(root, f"sib{i}", exposed(host) | {"slug": f"sib{i}"})
    result = run({**exposed(mine), "slug": "mine"}, projects=root)
    assert result.valid == (mine not in hosts)  # whatever the directory order


def test_redirect_host_must_not_be_a_reserved_platform_host():  # MT-74
    uri = f"https://grafana.{DOMAIN}/cb"
    manifest = v2(sso={"app_registrations": [{"name": "ui", "app_type": "public-spa", "redirect_uris": [uri]}]})
    assert pairs(run(manifest)) == [("reserved_name", "/sso/app_registrations/0/redirect_uris/0")]


# --- MT-75, MT-76: quotas ----------------------------------------------------------------------

def _quota_cases():
    return [
        ("workload_count", v2(secrets={}, workload={"count": 1}), v2(secrets={}, workload={"count": 2}), "/workload/count"),
        ("object_storage_buckets", v2(object_storage={"buckets": [f"b{i}" for i in range(10)]}),
         v2(object_storage={"buckets": [f"b{i}" for i in range(11)]}), "/object_storage/buckets"),
        ("sso_app_registrations", v2(sso={"app_registrations": [{"name": f"a{i}", "app_type": "api"} for i in range(5)]}),
         v2(sso={"app_registrations": [{"name": f"a{i}", "app_type": "api"} for i in range(6)]}), "/sso/app_registrations"),
        ("sso_roles", v2(sso={"app_registrations": [{"name": "a", "app_type": "api"}], "roles": [f"r{i}" for i in range(20)]}),
         v2(sso={"app_registrations": [{"name": "a", "app_type": "api"}], "roles": [f"r{i}" for i in range(21)]}), "/sso/roles"),
        ("sso_redirect_uris_per_app",
         v2(sso={"app_registrations": [{"name": "a", "app_type": "public-spa", "redirect_uris": [f"https://h{i}.example.test/cb" for i in range(5)]}]}),
         v2(sso={"app_registrations": [{"name": "a", "app_type": "public-spa", "redirect_uris": [f"https://h{i}.example.test/cb" for i in range(6)]}]}),
         "/sso/app_registrations/0/redirect_uris"),
        ("secrets_workload_token_max_ttl", v2(secrets={"workload_token_max_ttl": 86400}), v2(secrets={"workload_token_max_ttl": 86401}),
         "/secrets/workload_token_max_ttl"),
        ("secrets_secret_id_ttl", v2(secrets={"secret_id_ttl": 604800}), v2(secrets={"secret_id_ttl": 604801}), "/secrets/secret_id_ttl"),
    ]


@pytest.mark.parametrize("case", _quota_cases(), ids=lambda c: c[0])
def test_each_quota_passes_at_the_limit_and_fails_one_above(case):  # MT-75
    name, at_limit, above, ptr = case
    assert run(at_limit).valid, name
    result = run(above)
    assert pairs(result) == [("quota_exceeded", ptr)]
    context = result.errors[0].context
    assert context["environment"] == "prod" and context["limit"] < context["actual"]
    assert result.exit_code == 3


def test_allowed_tiers_quota_with_a_narrowed_policy(tmp_path):  # MT-75
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    data["quotas"]["allowed_tiers"] = ["small"]
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    narrowed = cp.load_policy(path)
    assert pairs(run(v2(database={"tier": "medium"}), policy=narrowed)) == [("quota_exceeded", "/database/tier")]
    assert pairs(run(v2(secrets={}, workload={"tier": "medium"}), policy=narrowed)) == [("quota_exceeded", "/workload/tier")]
    assert run(v2(database={"tier": "small"}), policy=narrowed).valid
    # `large` is not a structural value: the schema reports it, not the quota.
    assert pairs(run(v2(database={"tier": "large"}), policy=narrowed)) == [("enum_violation", "/database/tier")]


def test_a_manifest_cannot_raise_its_own_quota_and_the_policy_changes_the_limit(tmp_path):  # MT-76
    assert pairs(run(v2(quotas={"workload_count": 99}))) == [("unknown_key", "/quotas")]
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    data["quotas"]["object_storage_buckets"] = 12
    data["environments"]["dev"]["quotas"] = {"object_storage_buckets": 20}
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    raised = cp.load_policy(path)
    eleven = v2(object_storage={"buckets": [f"b{i}" for i in range(11)]})
    twenty = v2(object_storage={"buckets": [f"b{i}" for i in range(20)]})
    assert run(eleven, policy=raised).valid and not run(twenty, policy=raised).valid  # the base limit applies in prod
    assert run(twenty, env="dev", policy=raised).valid  # a per-environment override applies only there


# --- MT-77: environment gating --------------------------------------------------------------------

DEV = v2(sso={"app_registrations": [{"name": "ui", "app_type": "public-spa", "dev_mode": True,
                                      "redirect_uris": ["http://localhost:5173/cb"]}],
              "login_policy": {"allow_register": True}})


def test_environment_gating():  # MT-77
    assert run(DEV, env="dev").valid
    for env in ("ci", "acc", "prod"):
        result = run(DEV, env=env)
        assert pairs(result) == [("dev_flag_denied", "/sso/app_registrations/0/dev_mode"),
                                 ("dev_flag_denied", "/sso/login_policy/allow_register")], env
        assert result.errors[0].context == {"feature": "dev_mode", "environment": env}
        assert result.errors[0].hint == "remove the flag or apply against a dev environment"
        assert result.exit_code == 3


def test_a_false_flag_is_not_a_request():  # MT-77
    quiet = v2(sso={"app_registrations": [{"name": "ui", "app_type": "api", "dev_mode": False}],
                    "login_policy": {"allow_register": False}})
    assert run(quiet, env="prod").valid


def test_the_gating_mechanism_is_generic(tmp_path):  # MT-77: `website` can be gated by policy alone
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    data["environments"]["prod"]["denied_features"] = ["website"]
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    site = v2(object_storage={"buckets": ["docs"], "website": ["docs"]})
    assert pairs(run(site, policy=cp.load_policy(path))) == [("dev_flag_denied", "/object_storage/website")]
    assert run(site).valid  # the shipped policy does not gate it


# --- MT-66, MT-80: exit codes and fail closed -------------------------------------------------------


def cli(*args, cwd=REPO):
    return subprocess.run([sys.executable, str(CLI), *args], capture_output=True, text=True, check=False, cwd=cwd)


def test_exit_code_three_only_for_policy_errors_and_one_for_a_mix(tmp_path):  # MT-66
    only_policy = tmp_path / "a.yml"
    only_policy.write_text("schema_version: 2\nslug: grafana\n")
    mixed = tmp_path / "b.yml"
    mixed.write_text("schema_version: 2\nslug: grafana\ndatabase:\n  tier: gigantic\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert cli("--check", str(only_policy), "--projects-dir", str(empty)).returncode == 3
    assert cli("--check", str(mixed), "--projects-dir", str(empty)).returncode == 1


def test_policy_fail_closed(tmp_path):  # MT-80
    manifest = tmp_path / "m.yml"
    manifest.write_text("schema_version: 2\nslug: example\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    base = ["--check", str(manifest), "--projects-dir", str(empty), "--format", "json"]
    missing = cli(*base, "--policy", str(tmp_path / "absent.yaml"))
    assert missing.returncode == 2 and json.loads(missing.stdout)["errors"][0]["code"] == "policy_unavailable"
    garbage = tmp_path / "garbage.yaml"
    garbage.write_text("[unclosed")
    assert cli(*base, "--policy", str(garbage)).returncode == 2
    invalid = tmp_path / "invalid.yaml"
    invalid.write_text("policy_version: 1\n")
    result = cli(*base, "--policy", str(invalid))
    assert result.returncode == 2 and "valid" in result.stdout and json.loads(result.stdout)["valid"] is False
    # Nothing is accepted without a policy, even a manifest that is valid in every other way.
    assert cli(*base).returncode == 0
    # No environment given means prod; an unknown environment name is refused.
    assert json.loads(cli(*base).stdout)["environment"] == "prod"
    assert cli(*base, "--environment", "moon").returncode == 2


def test_environment_comes_from_the_flag_then_the_cluster_env_file_then_prod(tmp_path):
    manifest = tmp_path / "m.yml"
    manifest.write_text(yaml.safe_dump(DEV | {"slug": "example"}))
    env = tmp_path / "cluster.env"
    env.write_text("PLATFORM_ENVIRONMENT=dev\nPLATFORM_DOMAIN=platform.example.test\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    base = ["--check", str(manifest), "--projects-dir", str(empty), "--format", "json"]
    assert cli(*base).returncode == 3
    assert cli(*base, "--cluster-env-file", str(env)).returncode == 0
    assert cli(*base, "--cluster-env-file", str(env), "--environment", "prod").returncode == 3  # the flag wins
    env.write_text("PLATFORM_ENVIRONMENT=staging\n")
    assert cli(*base, "--cluster-env-file", str(env)).returncode == 2
    assert cli(*base, "--cluster-env-file", str(tmp_path / "absent.env")).returncode == 2


def test_the_default_policy_accepts_the_real_project():
    proc = cli("--check", "infra/projects/dronefleet/consumer-manifest.yml")
    assert proc.returncode == 0, proc.stderr


# --- MT-95: the reserved list covers every platform host --------------------------------------------

PLATFORM_HOSTS = {
    "zitadel-server/defaults/main.yml": r"zitadel_external_domain:\s*\"([a-z0-9-]+)\.\{\{",
    "openbao_install/defaults/main.yml": r"DNS:([a-z0-9-]+)\.\{\{ platform_domain",
    "traefik_install/defaults/main.yml": r"traefik_dashboard_host:\s*\"([a-z0-9-]+)\.\{\{",
    "observability_stack/defaults/main.yml": r"observability_grafana_host:\s*\"([a-z0-9-]+)\.\{\{",
    "garage_install/defaults/main.yml": r"garage_s3_host:\s*\"([a-z0-9-]+)\.\{\{",
    "mailcatcher_install/defaults/main.yml": r"mailcatcher_ui_host:\s*\"([a-z0-9-]+)\.\{\{",
}


def test_reserved_list_covers_every_platform_host():  # MT-95, HT-130
    reserved = set(POLICY.reserved_names)
    found = set()
    for relative, pattern in PLATFORM_HOSTS.items():
        text = (REPO / "ansible" / "roles" / relative).read_text(encoding="utf-8")
        match = re.search(pattern, text)
        assert match, f"{relative}: platform host label not found, update this test with the role"
        found.add(match.group(1))
    assert found == {"auth", "openbao", "traefik", "grafana", "s3", "mail"}
    assert found <= reserved
    assert "web" in reserved  # the *.web website wildcard of SVC-03


# --- MT-98: ten siblings --------------------------------------------------------------------------------


def test_validation_time_guard_with_ten_siblings(tmp_path):  # MT-98
    for i in range(10):
        project(tmp_path, f"example-p{i}", exposed(f"h{i}") | {"slug": f"example-p{i}"})
    text = (EXAMPLES / "full-dronefleet.yml").read_text(encoding="utf-8")
    start = time.monotonic()
    result = cm.validate_text(text, platform_domain=DOMAIN, policy=POLICY, projects_dir=tmp_path)
    elapsed = time.monotonic() - start
    assert result.valid
    assert elapsed < 10  # hang guard at five times the 2 s target (TM-2); the measured value goes to validation.md
