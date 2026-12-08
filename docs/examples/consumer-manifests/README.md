# Consumer manifest examples

Worked examples of `consumer-manifest.yml` for the **v2 contract** (`.kiro/specs/manifest-v2-contract/`).
They serve three purposes: documentation, test fixtures, and few-shot material for an AI that writes manifests.

> **Status: implemented.** `scripts/installer/consumer_manifest.py` validates every example here as v2: each valid example exits 0, and each
> invalid example fails with the codes and the exit in its table (checked 2026-12-08). The expected handoffs (`*.handoff.yml`) validate against
> [`consumer-handoff.schema.json`](../../../scripts/installer/consumer-handoff.schema.json), and the tests in the last section read this directory.

All values are placeholders. Slugs start with `example-` (the real project `dronefleet` is the one exception),
the platform domain is `platform.example.test`, ids and digests are fake, and timestamps are fixed. Addresses
are the NET-00 formula results for placeholder VLAN ids 100 to 110 and the platform VLAN, as in the handoff design.
They are not read from a cluster.

## File naming

| Pattern | Meaning |
|---|---|
| `<name>.yml` | A valid manifest. |
| `<name>.handoff.yml` | The handoff apply writes for it on a first apply in a dev environment. |
| `<name>.invalid.yml` | An invalid manifest. |
| `<name>.errors.yml` | The errors validation returns for it (code, severity, path, message, hint, context). |
| `projects-state/` | Registry state that one invalid example needs (a sibling project). |

Each file starts with a comment that states what it demonstrates.

## Valid examples

| # | Example | Demonstrates | v2 features it uses |
|---|---|---|---|
| 1 | `minimal` | Slug only, no block | `schema_version` |
| 2a | `database-only` | `database: {}`, all defaults | `schema_version`, optional `db_name` and `db_role` |
| 2b | `database-only-explicit` | `database` with every field | `schema_version` |
| 3 | `sso-spa` | public-spa app, `roles`, `default_role` | `schema_version`, derived `org_name` and `auth_method`, `${slug}` and `${platform_domain}` |
| 4 | `api-and-secrets` | api app with jwt-profile, `secrets` with two TTLs | `schema_version`, derived `org_name`, `policy`, `path`, TTL defaults |
| 5a | `object-storage` | Private buckets | `schema_version` |
| 5b | `object-storage-website` | `website` buckets | `schema_version` |
| 6 | `workload-expose` | `workload`, `expose`, `${expose.host}` | `schema_version`, derived fields, `${expose.host}`, `secrets: {}` |
| 7 | `full-dronefleet` | All six blocks, values of the real project | `schema_version`, optional `expose.host` |
| 8 | `dev-flags` | `dev_mode` and `allow_register` | `schema_version`, derived `org_name`, environment policy, `${...}` |

Notes:

- Examples 5a and 5b together cover item 5 of the plan (private buckets, then website buckets). 2a and 2b show
  `database` with defaults and with explicit values.
- `full-dronefleet` has the values of `infra/projects/dronefleet/consumer-manifest.yml`, plus `schema_version: 2`
  and an `expose` block. The real file is v1, has no `expose` block, and is not changed. It still passes `--check`
  (see the first command below).
- Every block is shown at least once: `database` (2a, 2b), `sso` (3, 4, 8), `secrets` (4, 6), `object_storage`
  (5a, 5b), `workload` and `expose` (6), and all six together (7).

## Invalid examples

| # | Example | Expected code(s) | Path(s) | Exit |
|---|---|---|---|---|
| 9 | `duplicate-key` | `duplicate_key` (2) | `/database/tier`, `/database` | 1 |
| 10 | `unknown-top-level-key` | `unknown_key` | `/monitoring` | 1 |
| 11 | `reserved-host` | `reserved_name` | `/expose/host` | 3 |
| 12 | `host-collision-with-other-project` | `host_collision` | `/expose/host` | 3 |
| 13 | `expose-without-workload` | `expose_requires_workload` | `/expose/enabled` | 1 |
| 14 | `undefined-substitution-variable` | `undefined_variable` (2) | `/sso/app_registrations/0/redirect_uris/0`, `.../1` | 1 |
| 15 | `quota-exceeded` | `quota_exceeded` (2) | `/secrets/workload_token_max_ttl`, `/object_storage/buckets` | 3 |
| 16 | `dev-flag-denied-in-prod-policy` | `dev_flag_denied` (2) | `/sso/app_registrations/0/dev_mode`, `/sso/login_policy/allow_register` | 3 |
| 17 | `missing-platform-service` | `missing_platform_service` (at apply) | `services.object_storage` in the handoff | 4 |
| 18 | `bad-slug-and-identifiers` | `pattern_violation` (5) | `/slug`, `/sso/app_registrations/0/name`, `/sso/roles/0`, `/object_storage/buckets/0`, `/expose/host` | 1 |

Exit codes are those of the v2 contract: 1 for a structure or rule error, 3 when every error is policy-class,
and 4 for a missing platform service at apply. The validator exits 0 for example 17. The files state the
environment each case assumes.

**Example 17 is not named `.invalid.yml`.** The validator accepts the manifest, so a suffix that says "invalid"
would make a test that globs `*.invalid.yml` expect a validation failure that never comes. The failure is at
apply, and `missing-platform-service.errors.yml` describes the apply result (exit 4), the error object, and the
install command from the dependency graph. It assumes SVC-03 is not installed and SVC-07, SVC-09 and the
platform foundation are.

**Example 12 needs registry state.** The manifest is valid on its own. It fails because a sibling project owns the
host `shop`. The sibling is `projects-state/host-collision-with-other-project/example-owner/consumer-manifest.yml`.
Pass its parent directory as `--projects-dir`. With an empty directory the same manifest is valid.

**Matching rule for `*.errors.yml`.** A test compares `code`, `severity` and `path` (and `context` where the file
lists it). `message` and `hint` are illustrative, because messages may change while codes stay stable (MC-OUT-03).
Paths are RFC 6901 JSON pointers. For `unknown_key` the path is the unknown key, and for `duplicate_key` it is
the second occurrence.

## Validator commands

### Today (v1 validator)

Check the real project. It is a v1 manifest and passes.

<!-- doctest: offline -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check infra/projects/dronefleet/consumer-manifest.yml
```

Check an example as written. Without `--projects-dir` the sibling-uniqueness rules read `infra/projects/`, which is fine for an example slug.
<!-- doctest: offline -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check docs/examples/consumer-manifests/object-storage.yml --platform-domain platform.example.test
```

### After the v2 validator exists (specified, not implemented)

The flags below are in the v2 design. They do not exist yet, and the command fails today with a usage error.
Valid examples use `--environment prod` (the strictest), except `dev-flags`, which needs `--environment dev`.
`--projects-dir` points at an empty directory so no sibling project can collide.

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check docs/examples/consumer-manifests/sso-spa.yml \
  --format json --environment prod \
  --platform-domain platform.example.test \
  --projects-dir "$(mktemp -d)"
```

Host collision example, with the sibling project as registry state:

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check docs/examples/consumer-manifests/host-collision-with-other-project.invalid.yml \
  --format json --environment prod \
  --platform-domain platform.example.test \
  --projects-dir docs/examples/consumer-manifests/projects-state/host-collision-with-other-project
```

### Check the expected handoffs

This validates every `*.handoff.yml` against the handoff schema. It runs offline.

<!-- doctest: offline -->
```bash
~/venv/devinfra/bin/python - <<'EOF'
import glob, json, sys, yaml
from jsonschema import Draft202012Validator
schema = json.load(open("scripts/installer/consumer-handoff.schema.json"))
validator = Draft202012Validator(schema)
failed = 0
for path in sorted(glob.glob("docs/examples/consumer-manifests/*.handoff.yml")):
    errors = list(validator.iter_errors(yaml.safe_load(open(path))))
    print("ok  " if not errors else "FAIL", path)
    failed += bool(errors)
sys.exit(1 if failed else 0)
EOF
```

## Which tests use which example
Every test below is under `tests/installer/` and reads this directory.
| Test | What it asserts |
|---|---|
| `test_consumer_manifest_examples.py` | Each valid manifest validates and its effective manifest equals the golden file; each invalid one fails with exactly the codes and paths in its `.errors.yml`. |
| `test_consumer_policy.py` | Reserved names, sibling collisions (with `projects-state/`), quotas, environment gating. |
| `test_consumer_manifest_cli.py` | Exit codes 0, 1 and 3, JSON-only stdout, byte-identical output on two runs. |
| `test_consumer_manifest_compat.py` | `dronefleet` stays valid as v1 and as v2. |
| `test_consumer_handoff_example.py` | Each `*.handoff.yml` validates against the handoff schema and holds only placeholders. |
| `test_consumer_handoff_build.py` | The builder derives these statuses, notes and error objects from facts. |
| `test_consumer_closure.py` | The closure for example 17 reports SVC-03 as missing, with the install command. |

## Open points found while writing the examples

These are gaps in the specs, not in the examples. Each is flagged in the file that shows it.

1. **Secret references without a `secrets` block.** Examples 2a, 2b, 5a and 5b have no `secrets` block, so no
   workload AppRole exists. The handoff requirements set `app_readable: true` for the bridged database and S3 paths
   (HO-SVC-DB-03, HO-SVC-OBJ-03) and do not cover this case. The examples follow the requirement as written.
2. **Credential without a guest.** Example 4 has `secrets` and no `workload`, so no guest exists. The handoff
   shows `credential.staged: false`. The requirements define `staged` as "both files exist on the guest" and do not cover
   a project without a guest.
3. **Closure node ids.** `missing-platform-service.errors.yml` lists `closure.required` with the id
   `platform-foundation`, which comes from the proposed graph data shape in `dependency-graph.md`. The ids are not
   final until Phase 9 writes `consumer-dependency-graph.yaml`.
4. **List order differs from the design's worked example.** The handoff examples sort `changes`, `notes`,
   `applications` and secret references as HO-FILE-06 states. The worked example in the handoff design does not
   follow that order everywhere.

## What was and was not checked

- Checked: the five v1-compatible manifests pass today's `--check` once `schema_version` is removed, and `dronefleet` passes
  as is. The "today" column for the other examples comes from running `--check` and reading the validator source.
- Checked: all ten handoffs validate against the draft handoff schema. The `handoff_excerpt` of example 17 does too,
  when placed in a full document.
- Not checked: the manifests against a v2 schema (none exists), and the expected errors (no v2 validator exists). The codes
  and paths in `*.errors.yml` follow the requirements and the design. A mistake in them surfaces when Phase 9 writes
  the drift test.
