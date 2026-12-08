# Consumer_Manifest — format reference

| | |
|---|---|
| **Document type** | Reference (field-level facts, rules and limits). The walkthrough is the [Consumer Journey](CONSUMER-JOURNEY.md). An AI agent should start at the [AI authoring guide](AI-MANIFEST-AUTHORING.md). |
| **Audience** | Project developers and AI agents who write a manifest, and the platform operator who owns the policy. |
| **Describes** | Manifest contract **v2** (the structure is implemented, the rest is specified) and **v1** (shipped). |
| **Owner** | Platform operator (repository owner). |
| **Review trigger** | A change to the manifest schema, the validator, the policy file, a role default that a derivation mirrors, or a new service block ([extension recipe](../.kiro/steering/manifest-service-extension.md)). |

The per-project Consumer_Manifest (`infra/projects/<slug>/consumer-manifest.yml`) is the single input from which
[`project-consumer-bootstrap.yml`](../ansible/playbooks/project-consumer-bootstrap.yml) provisions every implemented
service a project consumes ([ADR-0030](../.kiro/decisions/0030-consumer-manifest-is-the-platform-contract.md),
[ADR-0020](../.kiro/decisions/0020-manifest-driven-consumer-onboarding-orchestrator.md)).

> **v2, from v0.19.0.** The contract is specified in [`.kiro/specs/manifest-v2-contract/`](../.kiro/specs/manifest-v2-contract/) and implemented:
> [`scripts/installer/consumer_manifest.py`](../scripts/installer/consumer_manifest.py) validates against the JSON Schema
> [`consumer-manifest.schema.json`](../scripts/installer/consumer-manifest.schema.json), accepts `schema_version` 1 and 2,
> reports **every** error with a stable code and a JSON pointer, has `--format json`, applies derived defaults and `${…}`
> substitution, enforces the cross-field rules and the policy (reserved names, uniqueness, quotas, environment gating, exit code 3),
> and returns the effective manifest. The roles and the [apply entry point](CONSUMER-APPLY-REFERENCE.md) read the effective manifest.
> `consumer_clean_slate` reads the raw file, because it only needs which blocks exist.
> The v1 contract stays in [Part E](#part-e--migrating-a-v1-manifest).
## Where each fact lives

One authoritative home per fact. Other documents link here and do not copy.

| Fact | Authoritative source | Notes |
|---|---|---|
| Which fields exist, their types, enums, patterns, bounds and defaults | `scripts/installer/consumer-manifest.schema.json`. The validator reads its constants from it. | This page describes them. A test checks the page against the schema (see [Checking this page](#checking-this-page)). |
| Derived values (`policy-<slug>`, `proj-<slug>`, …) | `scripts/installer/consumer_derivation.py` | Parity tests tie each one to the role default it mirrors. |
| Reserved names, quotas, environment gating | `infra/platform-foundation/consumer-policy.yaml` (to be created) | The values on this page are the initial defaults. The file wins. |
| Validation error codes and how to fix each | [AI authoring guide, "Error codes"](AI-MANIFEST-AUTHORING.md#error-codes-and-how-to-fix-each) and `consumer-validation-result.schema.json` (to be created) | |
| Apply commands, exit codes, the apply result, locking, registration | [Consumer apply reference](CONSUMER-APPLY-REFERENCE.md) | |
| The handoff file | [Consumer handoff reference](CONSUMER-HANDOFF-REFERENCE.md) | |
| Worked manifests | [`docs/examples/consumer-manifests/`](examples/consumer-manifests/README.md) | |

---

## Part A — File, versions and the minimal manifest

One YAML document per project at `infra/projects/<slug>/consumer-manifest.yml`. `slug` is the only mandatory key.
Every service block is optional: a project consumes any subset. `vlan_id` is **never** declared; it is resolved from
the Registry for the slug. The manifest never describes how the application is built or deployed
([ADR-0031](../.kiro/decisions/0031-platform-app-boundary-ready-guest-and-handoff.md)). No field holds a secret value.

**The minimal manifest** (v2, **from v0.19.0**):

<!-- doctest: display-only -->
```yaml
# yaml-language-server: $schema=../../../scripts/installer/consumer-manifest.schema.json
schema_version: 2
slug: example
```

It validates with no warning and provisions nothing. The v1 minimal manifest is `slug: example` alone. It validates today and
gets only the warning `schema_version_missing` once v2 ships.

| `schema_version` | Meaning | Status |
|---|---|---|
| absent | Treated as `1`, with the warning `schema_version_missing` (exit code unchanged). | implemented |
| `1` | Today's contract: the five derivable fields and the four TTLs are **required**, and substitution is not available. | implemented |
| `2` | Derivable fields are optional, defaults apply, `${…}` substitution is available. | **from v0.19.0** |
| any other integer | `schema_version_unsupported`. | implemented |

The security rules (reserved names, uniqueness, quotas, environment gating) and the rules that catch silent
misbehaviour apply to **every** manifest, whatever its `schema_version`, so omitting `schema_version` never
bypasses a rule. Within one version, changes are additive only (new optional fields, blocks and enum values).

### Top-level keys

The key set is closed. Any other key, or a duplicate key at any depth, is rejected and the offending key is named.

| Key | Catalog service | Handoff section | Details |
|---|---|---|---|
| `schema_version` | | `manifest.schema_version` | [Part A](#part-a--file-versions-and-the-minimal-manifest) |
| `slug` | | `slug` | [Part B](#part-b--field-reference-v2) |
| `database` | SVC-01 (per-project PostgreSQL or MariaDB) | `services.database` | [Part B](#part-b--field-reference-v2) |
| `sso` | SVC-06 (ZITADEL organization and app registrations) | `services.sso` | [`sso`](#sso-block) |
| `secrets` | SVC-07 (OpenBao policy, KV path, workload AppRole) | `services.secrets` | [Workload-readable DB path](#workload-readable-db-credential-path-authoritative) |
| `object_storage` | SVC-03 (Garage buckets and one scoped key) | `services.object_storage` | [`object_storage`](#object_storage-block) |
| `workload` | The per-project workload guest (an LXC on the project VLAN) | `services.workload` | [`workload`](#workload-block) |
| `expose` | Public ingress for the workload through the shared Traefik (SVC-09) | `services.expose` | [`expose`](#expose-block) |

Platform-wide services (SVC-08 PKI, SVC-09 as a proxy, SVC-10 DNS, SVC-17/18 observability, the dev mail catcher) have **no
block**. They are reported in the handoff `platform` section and are not declared. A service enters the manifest only
when it is released and has a per-project onboarder the orchestrator can compose.

---

## Part B — Field reference (v2)

> **From v0.19.0.** Column "v1" says how the v1 contract differs.
> "Derived" means the platform computes the value from `slug`. Leave the field out. If you write it, it must equal the
> derived value, otherwise the error is `derived_value_mismatch`.

| Field | Type and constraint | Required / default | v1 | Rules |
|---|---|---|---|---|
| `schema_version` | integer, `1` or `2` | optional, default `1` with a warning | not accepted | MC-VER |
| `slug` | string, `^[a-z0-9]+(-[a-z0-9]+)*$`, at most 20 characters | **required** | pattern also accepts `a--b` | XF-04, reserved names |
| `database.engine` | `postgres` \| `mariadb` | default `postgres` | same | XF-05. See the [MariaDB limit](#known-limits). |
| `database.tier` | `small` \| `medium` | default `small` | same | quota `allowed_tiers` |
| `database.db_name` | identifier | derived: slug with `-` replaced by `_` | required | XF-26 |
| `database.db_role` | identifier | derived: `<db_name>_app` | required | XF-26 |
| `sso.org_name` | string | derived: `proj-<slug>` | required | XF-26 |
| `sso.app_registrations` | non-empty list | **required** when `sso` is present | same | XF-16, quota 5 |
| `sso.app_registrations[].name` | `^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$`, unique in the manifest | **required** | any non-empty string | XF-15 |
| `sso.app_registrations[].app_type` | `public-spa` \| `confidential-web` \| `api` | **required** | same | XF-05 |
| `sso.app_registrations[].auth_method` | `none` \| `basic` \| `jwt-profile` | derived from `app_type` (table below) | required | XF-14 |
| `sso.app_registrations[].redirect_uris` | list of absolute `https` URLs, no fragment, userinfo or wildcard; substitution allowed | required and non-empty for `public-spa` and `confidential-web`, **forbidden** for `api` | documented, not enforced | XF-11 to XF-13, quota 5 per app |
| `sso.app_registrations[].dev_mode` | bool | default `false`. `true` allows `http` redirect URIs. Environment-gated. | same | MC-SEC-06 |
| `sso.roles` | non-empty list of a key string or `{key, display_name?, group?}`; key `^[A-Za-z0-9_.:-]{1,200}$`, unique | default `admin`, `member`, `viewer` | same | XF-10, quota 20 |
| `sso.default_role` | a role key from `sso.roles`, or `false` | optional, untouched when omitted | same | XF-09 |
| `sso.project_role_assertion` | bool | default `true` | same | XF-18 (warning) |
| `sso.login_policy.allow_register` | bool; the only key allowed under `login_policy` | optional, untouched when omitted. `true` is environment-gated. | same | XF-17, MC-SEC-06 |
| `secrets.policy` | string | derived: `policy-<slug>` | required | XF-21 |
| `secrets.path` | string | derived: `secret/data/<slug>` | required, only the prefix `secret/` is checked | XF-21, [one canonical form](#the-two-forms-of-a-kv-path) |
| `secrets.workload_token_ttl` | integer ≥ 1 seconds, ≤ `workload_token_max_ttl` | default `3600` | required | XF-19, XF-20 |
| `secrets.workload_token_max_ttl` | integer ≥ 1 seconds | default `86400`. Quota ceiling. | required | XF-20, quota |
| `secrets.secret_id_ttl` | integer ≥ 1 seconds | default `86400`. Quota ceiling. | required | XF-20, quota |
| `secrets.secret_id_num_uses` | integer ≥ 0 (`0` = unlimited within the TTL) | default `0` | required | XF-20 |
| `workload.enabled` | bool | default `false`. `true` requires a `secrets` block (rule XF-08, [pending confirmation](#known-limits)). | same | XF-08 |
| `workload.tier` | `small` \| `medium` | default `small` | same | quota `allowed_tiers` |
| `workload.count` | integer ≥ 1 | default `1`. Quota: `1`. | `> 1` accepted | XF-22, quota |
| `expose.enabled` | bool | default `false`. `true` requires `workload.enabled: true`. | accepted without a workload | XF-06 |
| `expose.host` | bare DNS label, at most 63 characters, not reserved, unique across projects | derived: `<slug>` | required when enabled | XF-07, MC-SEC-01, MC-SEC-03 |
| `expose.port` | integer 1 to 65535 | default `8080` | same | XF-23 |
| `expose.tls` | `terminate` \| `passthrough` | default `terminate` | same | XF-05 |
| `expose.health_path` | absolute path, at most 255 characters, restricted character class | default `/` | same, class not enforced | XF-23 |
| `object_storage.buckets` | non-empty list of unique purposes, each `^[a-z0-9]{1,32}$` (no hyphen) | **required** when `object_storage` is present. Quota 10. | same | XF-24 |
| `object_storage.website` | list of unique purposes, each present in `buckets` | optional, default none | same | XF-25 |

An empty block is valid in v2 where the table has no **required** field: `database: {}`, `secrets: {}`,
`workload: {enabled: true}` (with `secrets: {}`), `object_storage: {buckets: [data]}`.

### Derived defaults

Each rule is one pure function in `consumer_derivation.py` and equals the role default it mirrors (checked by a parity test).
`<sl>` is the slug with every `-` replaced by `_`. Slugs cannot contain `_`, so no two slugs derive the same `db_name`.

| Derived value | Rule | Mirrors |
|---|---|---|
| `secrets.policy` | `policy-<slug>` | `openbao_workload_approle` role default |
| `secrets.path` | `secret/data/<slug>` | the KV sub-paths in `policy-<slug>` |
| `sso.org_name` | `proj-<slug>` | `zitadel-org-provision` role default |
| `database.db_name` | `<sl>` | `postgres-server` role default |
| `database.db_role` | `<sl>_app` | `postgres-server` role default |
| `…auth_method` | `public-spa` → `none`, `confidential-web` → `basic`, `api` → `jwt-profile` | `zitadel_provision.py` valid pairs |
| `expose.host` | `<slug>` | none (new). Unique because slugs are unique. |
| bucket name | `proj-<slug>-<purpose>`, at most 63 characters | `object_storage` onboarder |
| Terraform state names | `<slug>-db`, `<slug>-infra` | `consumer_derivation.py` |

The file on disk is never rewritten. The validator emits an **effective manifest** (defaults, derivations and
substitutions applied). Apply, `plan` and the handoff read the effective manifest, so nothing is derived twice.

### Substitution

> **From v0.19.0.** In v1 a `${` in any value is `substitution_not_allowed`.

In v2 a string **in `sso.app_registrations[].redirect_uris[]` only** may contain `${name}`. `$${` is a literal `${`. Nothing else
is recognised (no defaults, filters, nesting or expressions). Substitution runs once, in the validator, in a single pass.

| Variable | Resolves from | Defined when |
|---|---|---|
| `${slug}` | the manifest `slug` | always |
| `${platform_domain}` | the validator input `--platform-domain`, else `PLATFORM_DOMAIN` in the cluster env file. Never from the manifest. | the input or the key is present and valid |
| `${expose.host}` | the effective `expose.host`, including the derived default | `expose.enabled` is true |

An undefined variable is `undefined_variable` at the path of the string. It is never left literal, never replaced by an empty
string and never replaced by the placeholder domain other installers use. After substitution the result must pass the
`redirect_uris` rules and the injection-safe character class. Use `https://${expose.host}.${platform_domain}/<callback path>`
so the registered redirect URI always equals the exposed URL.

### Cross-field rules

The structure rules (types, enums, patterns, bounds, closed objects) come from the schema. These rules need more than one field
or a derivation. Codes and fixes: [AI guide, error codes](AI-MANIFEST-AUTHORING.md#error-codes-and-how-to-fix-each).
"All" means every `schema_version`.

| Rule | What is checked | Code | Applies |
|---|---|---|---|
| XF-02 | Unknown keys are rejected inside every block and list entry. | `unknown_key` | all |
| XF-03 | Duplicate keys are rejected at any depth. | `duplicate_key` | all |
| XF-06 | `expose.enabled: true` needs `workload.enabled: true`. | `expose_requires_workload` | all |
| XF-08 | `workload.enabled: true` needs a `secrets` block. The credential is minted only with `secrets`. **Proposed, pending confirmation by the apply design.** | `workload_requires_secrets` | v2 |
| XF-09 | `default_role` is in `roles`, or one of `admin`, `member`, `viewer` when `roles` is absent. `false` is allowed. | `default_role_not_in_roles` | all |
| XF-11 | `redirect_uris` is non-empty for `public-spa` and `confidential-web`. | `redirect_uris_required` | all |
| XF-12 | `redirect_uris` is not allowed for `api`. | `redirect_uris_not_applicable` | all |
| XF-13 | Redirect URIs are absolute `https`, with a host, no fragment, userinfo or wildcard. `http` only with `dev_mode: true` where policy allows. | `redirect_uri_invalid`, `redirect_uri_insecure_scheme` | all |
| XF-14 | `auth_method` matches `app_type`. | `auth_method_mismatch` | all |
| XF-15 | App names match the pattern and are unique. | `pattern_violation`, `duplicate_value` | all |
| XF-18 | `project_role_assertion: false` while `roles` or `default_role` is set: the roles never reach a token. Warning only. | `roles_not_asserted` | v2 |
| XF-19 | `workload_token_ttl ≤ workload_token_max_ttl`, after defaults. | `token_ttl_order` | all |
| XF-21, XF-26 | Derivable fields equal their derived value. | `derived_value_mismatch` | all |
| XF-24 | Bucket purposes match the pattern and each bucket name is at most 63 characters. | `pattern_violation`, `bucket_name_too_long` | all |
| XF-25 | Every `website` entry is in `buckets`. | `website_not_in_buckets` | all |
| XF-27 | The slug is registered and not decommissioned. Checked at apply and `plan`, not by the validator. | `slug_not_registered` | apply |
| XF-28 | The platform services the declared blocks need are installed. Checked at apply and `plan`. | `missing_platform_service` | apply |

A rule whose input field is already invalid is skipped, so one mistake does not produce a cascade. Every independent error is reported in one run.

---

## Part C — Policy: reserved names, quotas, environment gating

> **Implemented (slice S3).** The checks run in the validator and in `consumer_preflight`. The release that carries them is v0.19.0.

The policy is operator data in `infra/platform-foundation/consumer-policy.yaml`. It is not part of the manifest, so a manifest
cannot raise its own limits. The CI job that merges registration requests refuses any merge request that touches the
policy file. If the file is missing, unreadable or invalid, validation stops with `policy_unavailable` (exit 2) and accepts nothing.

**Environment.** One of `dev`, `ci`, `acc`, `prod`. The validator takes `--environment`, else `PLATFORM_ENVIRONMENT` from the cluster
env file given with `--cluster-env-file`, else `prod` (the strictest). The apply entry point has **no** override: it reads
`PLATFORM_ENVIRONMENT` from the cluster env file only. An unknown name is `policy_unavailable`.

Pass `--cluster-env-file` to the validator rather than `--environment`. A manifest checked with `--environment dev` can pass a dev-only flag that `apply` later denies, because apply always uses the cluster's own environment.

**Reserved names** (initial list, the platform host labels in use): `auth`, `zitadel`, `openbao`, `traefik`, `grafana`, `s3`, `mail`, `web`.
They cannot be a `slug`, an `expose.host`, or the first label of a redirect-URI host under the platform domain (`reserved_name`).

**Uniqueness across projects.** An effective `expose.host` must differ from every other project's `expose.host`
(`host_collision`). A redirect-URI host must differ from other projects' redirect hosts, expose FQDNs and website bucket hosts
(`redirect_host_collision`). Loopback hosts are exempt. The offline scan sees committed manifests only. Apply repeats the
check under its lock, so two manifests proposed at the same time cannot both win.

**Quotas** (initial defaults, `quota_exceeded` with `context.limit` and `context.actual`):

| Quota | Applies to | Initial default |
|---|---|---|
| `allowed_tiers` | `database.tier`, `workload.tier` | `small`, `medium` |
| `workload.count` | `workload.count` | 1 |
| `object_storage.buckets` | number of buckets | 10 |
| `sso.app_registrations` | number of apps | 5 |
| `sso.roles` | number of roles | 20 |
| `sso.redirect_uris_per_app` | redirect URIs in one app | 5 |
| `secrets.workload_token_max_ttl` | seconds | 86400 |
| `secrets.secret_id_ttl` | seconds | 604800 (7 days) |

**Environment-gated flags.** A flag that widens exposure is accepted only where the environment allows it. A flag set to `false`
is not a request and is never denied. A denied flag is `dev_flag_denied`.

| Flag | `dev` | `ci`, `acc`, `prod` |
|---|---|---|
| `sso.app_registrations[].dev_mode: true` | allowed | denied |
| `sso.login_policy.allow_register: true` | allowed | denied |

---

## Part D — Lifecycle, validation output and limits

### Apply converges up, and never deletes

> **From v0.19.0** for `plan`, `status` and the stated reconciliations. The v1 apply was
> already additive.

Apply creates what the effective manifest declares and is missing, and updates attributes that differ from a declared value.
It never deletes a resource or data because the manifest no longer mentions it. In particular:

- removing a block (`database`, `sso`, `secrets`, `object_storage`, `workload`, `expose`) leaves everything that block provisioned;
- removing a bucket purpose leaves the bucket and its objects;
- removing an `app_registrations` entry leaves the application in ZITADEL;
- `workload.enabled: true` → `false` leaves the guest;
- only the consumer clean-slate deletes, and it is a separate, destructive, operator-run command ([Reset](CONSUMER-JOURNEY.md#reset)).

**Declared-value reconciliation is not deletion.** These fields are set to the declared value when present: `login_policy.allow_register`,
`dev_mode`, `default_role` (`false` removes the platform-owned action), `project_role_assertion`, and `object_storage.website` (a
purpose removed from `website` becomes private). Two reconciliations remove something, and `plan` marks them `destructive: true`:

- `sso.roles` makes the project's role set **exactly** the declared set and removes the others, including ZITADEL's default `admin`, `member` and `viewer`;
- an **explicit** `expose.enabled: false` removes the Traefik route. A manifest with no `expose` block leaves an existing route in place, and `plan` lists it under `orphaned`.

Pruning (deleting what the manifest no longer lists) is **not specified**. If it is ever added it needs a separate explicit command, a prior `plan` that
lists every deletion, a confirmation token bound to that plan, and a backup rule for data stores.

### `plan` and `status`

Both are read-only. They never write the registry, OpenBao, ZITADEL, Garage, Proxmox or the handoff, and do not run Terraform.
`plan` validates first, then lists per block the changes apply would make (`create`, `update`, `none`, `reconcile-remove`, with `destructive`),
plus `orphaned` platform resources of the slug that the manifest no longer lists. `plan` on an applied, unchanged manifest returns only `none`.
`status` reports per block `converged`, `drifted`, `absent`, `pending` or `unknown`, and exits 0 whenever it produced a result: drift is data.
A dependency or state read that fails is an error, not a partial result presented as complete. Commands and exit codes:
[Consumer apply reference](CONSUMER-APPLY-REFERENCE.md).

### Validation output

> **Implemented (slices S1 to S3).**

The validator reports **all** errors in one run, ordered by position in the file, then code. Each finding has `code`, `severity`
(`error` or `warning`), `path` (an RFC 6901 JSON pointer), `message`, and where possible `hint` and `context`. Codes are stable once released.
Match on `code` and `path`, never on `message`. With `--format json` the validator prints exactly one JSON document.

| Exit | Meaning |
|---|---|
| 0 | Valid. Warnings may be present. |
| 1 | Invalid: at least one structure, rule, derivation or substitution error. |
| 2 | The validation could not run: file unreadable, bad arguments, policy missing or invalid, unknown environment. |
| 3 | Denied by policy: every error is policy-class (`reserved_name`, `host_collision`, `redirect_host_collision`, `quota_exceeded`, `dev_flag_denied`). |

The result also carries `effective` (the effective manifest) when it is valid. Identical input gives byte-identical output.

### Known limits

- **`database.engine: mariadb`:** the bridged `database_url` is composed as a `postgresql://` URL for every engine. For MariaDB it is wrong and is not verified at runtime. Until it is fixed, apply is specified to reject the bridge for `mariadb` with a clear message.
- **XF-08** (`workload` requires `secrets`) is implemented behind a named rule and is removed before release if the apply design rejects it.
- **`redirect_uris`** may point to any non-reserved, non-colliding `https` host. Restricting them to the project's own hosts is an open item.

---

## Annotated example (v2, placeholders only)

> **From v0.19.0.** The same manifest in v1 form is in [Part E](#part-e--migrating-a-v1-manifest).

<!-- doctest: display-only -->
```yaml
# infra/projects/<slug>/consumer-manifest.yml
schema_version: 2
slug: example-web                   # REQUIRED. Lowercase, hyphenated, at most 20 characters.

database: {}                        # SVC-01. Defaults: postgres, small. db_name and db_role are derived.

sso:                                # SVC-06. org_name is derived: proj-example-web
  app_registrations:
    - name: example-web-ui
      app_type: public-spa          # auth_method is derived: none
      redirect_uris:
        - "https://${expose.host}.${platform_domain}/oauth/callback"

secrets: {}                         # SVC-07. policy, path and the four TTLs take their defaults.

workload:                           # the project's workload guest
  enabled: true
  tier: small

expose:                             # needs workload.enabled. host defaults to the slug.
  enabled: true
  port: 8080
  health_path: /healthz

object_storage:                     # SVC-03
  buckets: [uploads]                # -> bucket proj-example-web-uploads
```

More examples, each with its expected handoff or expected errors:
[`docs/examples/consumer-manifests/`](examples/consumer-manifests/README.md).

## Validation commands

The validator is offline and side-effect-free. Run it from the repository root. Text mode (one line per finding, a `VALID:` or `INVALID:` summary):

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check infra/projects/dronefleet/consumer-manifest.yml
```

JSON mode (exactly one document on stdout, the same findings plus the effective manifest when valid):

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check docs/examples/consumer-manifests/minimal.yml --format json
```

A manifest that uses `${platform_domain}` needs `--platform-domain <domain>` or `--cluster-env-file <file>` (only `PLATFORM_DOMAIN` is read
from it); the flag wins. `--environment` overrides `PLATFORM_ENVIRONMENT` from that file, which defaults to `prod`. `--policy` and
`--projects-dir` name the policy file and the directory of the other projects' manifests (defaults: `infra/platform-foundation/consumer-policy.yaml`
and `infra/projects`). A manifest with a dev-only flag is valid in `dev` and denied (exit 3) elsewhere:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check docs/examples/consumer-manifests/dev-flags.yml \
  --platform-domain platform.example.test --environment dev --format json
```

With the cluster env file instead of the flags (`display-only`: the file is yours and is not committed):

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check infra/projects/<slug>/consumer-manifest.yml \
  --format json --cluster-env-file <cluster-env-file>
```

### Checking this page

`test_consumer_manifest_reference_matches_schema.py` fails when a schema property path is missing from this page, when this page
documents a path that the schema does not have, or when `secret/<slug>` appears as a manifest value.

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python -m pytest tests/installer/test_consumer_manifest_reference_matches_schema.py -q
```

---

## Block details (both versions)

These sections describe behaviour that is the same in v1 and v2, unless a note says otherwise.

### `sso` block

Onboarding creates the project's own ZITADEL organization (`sso.org_name`, `proj-<slug>`) and one OIDC application per
`app_registrations[]` entry. The issuer is `https://auth.<platform-domain>`. Which organization a new user lands in, self-registration,
`default_role`, and the dev reachability recipes are explained in the [Consumer Journey](CONSUMER-JOURNEY.md#sso-consumption-which-org-does-a-new-user-land-in).
The `redirect_uris` rules (https, no wildcard, own host) are the contract. Which hosts are allowed is a policy matter (Part C).
### `app_type` / `auth_method` combinations

The manifest uses descriptive values. The ZITADEL provisioning role (`zitadel-org-provision`) takes short ones,
and onboarding maps between them at `consumer_bootstrap` STEP 4 (`consumer_app_type_map` /
`consumer_auth_method_map`): `public-spa` → `spa`, `confidential-web` → `web`, `api` → `api`; `none` → `none`,
`basic` → `basic`, `jwt-profile` → `jwt`. Write the descriptive form in the manifest; a value outside these maps
stops onboarding naming the entry (`fix-consumer-manifest-app-type-mapping`). The typical valid combinations:

| `app_type` | `auth_method` | Typical use |
|---|---|---|
| `public-spa` | `none` | Browser single-page app (PKCE, no client secret) |
| `confidential-web` | `basic` | Server-rendered web app with a client secret |
| `api` | `jwt-profile` | Machine/API client authenticating with a JWT profile |
### `workload` block

The optional `workload` block provisions a **workload guest** — an LXC on the
project's own VLAN (100+), within the project's existing per-project Terraform
root/state — to run the application's Compose stack (the agent sidecar + the app
container). It answers "where does my app run?" with a documented, provisioned
guest instead of defaulting to the database guest. Its three fields are all
optional with documented defaults (Req 2.1):

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `false` | `true` provisions the guest; `false`/absent provisions **nothing** |
| `tier` | `small` | sizing band `small` \| `medium` (reuses the `database` tiers verbatim) |
| `count` | `1` | number of workload guests; `>1` is schema-accepted but **reserved for a later increment** (a single guest is the validated path) |

**Strict no-op when absent or disabled (Req 2.3).** A manifest with no `workload`
block — or `workload.enabled: false` — provisions no workload guest and behaves
exactly as before this block existed. The gate is a strict no-op; adding the
block is additive and backward compatible.

**Derived, never hand-chosen addressing.** When enabled, the guest is placed on
the project VLAN with its `host_index` read from the per-VLAN host-index ledger
([`infra/platform-foundation/host-indices.yaml`](../infra/platform-foundation/host-indices.yaml),
ADR-0015) and its IP computed via the NET-00 formula
`cidrhost("10.0.<vlan_id>.0/24", 10 + host_index)` — never typed by hand. Its
hostname follows the ADR-0021 **non-catalog role-code** form
`workload-<vlan_id>-<instance>` (e.g. `workload-100-01`) and its `tags` attribute
is `proj-<slug>-workload`. A workload guest is deliberately **not** a catalog
`SVC-NN` slot: the `proxmox-compute` module identifies it by the stable role code
`workload` rather than overloading `svc_code` (ADR-0021).

For the supported topologies (dedicated guest vs. co-locate on the DB guest vs.
bring-your-own host) and the end-to-end last-mile walkthrough, see the
[Consumer Journey Runbook](CONSUMER-JOURNEY.md#the-last-mile--where-your-workload-runs-b).
### `expose` block

> **v2 (from v0.19.0).** Apply registers the route, not the deploy step, and probes it once. The section is `pending`
> in the handoff until the app answers. `expose.host` defaults to the slug. The platform domain comes from `PLATFORM_DOMAIN` in the cluster env
> file and no `-e` flag is needed. The text below describes v1.


The optional `expose` block makes the workload **user-facing**: the deploy step registers a Traefik route
`https://<expose.host>.<platform-domain>` to the workload guest's backend port (the ADR-0018 file-provider route,
so no host port is published to the LAN). The platform domain comes from the operator's configuration
(`PLATFORM_DOMAIN` in the cluster env file; `-e consumer_platform_domain=…` for onboarding, `-e hello_workload_platform_domain=…` for the deploy step), never from the manifest. The deploy step (`hello-workload-deploy.yml`) reads `expose` from the manifest, renders the route and then checks it end to end through Traefik at `expose.health_path`; onboarding only prints the URL. A workload deployed with `openbao-agent` directly, not through `hello_workload_deploy`, must pass the same inputs itself (`openbao_agent_workload_host_rule`, `openbao_agent_workload_http_port`, `openbao_agent_traefik_route_enabled: true`). Browser OIDC
login additionally needs the browser to reach both the app host and the ZITADEL issuer host; see the
[dev issuer-reachability recipe](CONSUMER-JOURNEY.md#sso-consumption-dev-issuer-reachability-recipe-d).
Protecting a route with SSO at the proxy (forward-auth) is not offered to consumers yet (WS-C31).
### `object_storage` block

The optional `object_storage` block gives the project S3 buckets on the shared SVC-03 Garage cluster. For each
purpose the orchestrator creates `proj-<slug>-<purpose>`, and one key `proj-<slug>-cikey` with read and write on
exactly those buckets (no owner flag, cannot create buckets). The key lands in OpenBao at
`secret/proj-<slug>/garage` with the fields `access_key_id`, `secret_access_key`, `endpoint` (Traefik,
`https://s3.<platform-domain>`), `internal_endpoint` (VLAN 20), `region` (`garage`) and `buckets`. Clients must use
path-style addressing. A re-run never rotates the key; rotation is an operator action
([SVC-03 runbook, A.4b](../infra/projects/svc-03-object-storage/INSTALL-RUNBOOK.md#a4b--rotate-a-projects-key)). Removing a purpose from the manifest does **not** delete its
bucket (provisioning never deletes data); the consumer clean-slate deletes every bucket the key is granted on, the key
and the OpenBao entry. Purposes have no hyphen so `proj-<slug>-<purpose>` can never equal another project's bucket
(slugs may contain hyphens). SVC-03 must be installed first; preflight stops naming `svc-03-bootstrap.yml` otherwise.

---

## Workload-readable DB credential path (authoritative)

> This section is the **single source of truth** for where a database-declaring
> project's DB credential is readable by its `<slug>-workload` AppRole. The
> consumer→deploy walkthrough ([Consumer Journey Runbook](CONSUMER-JOURNEY.md))
> cross-references this section rather than restating it.

A project that declares a `database` block has its DB credential written by the
`postgres-server` role to the **source record** `secret/proj-<slug>/postgres`
(fields `app_role`, `app_password`, `host`, `port`, `db_name`, …). That `proj-`
prefix is **outside** `policy-<slug>` — the per-project ACL grants capabilities on
exactly the five KV v2 sub-paths under the bare `<slug>` prefix
(`secret/{data,metadata,delete,undelete,destroy}/<slug>/*`) and nothing else — so
the `<slug>-workload` AppRole cannot read the source record directly.

Onboarding therefore **bridges** the credential into the workload-readable tree.
The agreed path the workload reads is:

| What | Value |
|---|---|
| KV path | `secret/data/<slug>/db` |
| Field | `database_url` |
| Value | a composed `postgresql://<app_role>:<app_password>@<host>:<port>/<db_name>` connection string |
| Workload env var | `DATABASE_URL` |

This path lives **inside** the existing `policy-<slug>` boundary, so no policy
change is needed, and it is the same `secret/data/<slug>` prefix the manifest's
`secrets.path` already advertises. The bridge is idempotent and **never rotates**
the source password — it reads the value already stored at
`secret/proj-<slug>/postgres` and re-composes the URL, writing only when absent or
changed.

The `openbao-agent` sidecar resolves it automatically via the default DB mapping
`{ kv_subpath: db, kv_field: database_url, env_key: DATABASE_URL }` (a
`consumer_bootstrap` role default, **not** a manifest key; the [top-level keys](#top-level-keys) are
unchanged). A non-default workload may override the mapping deliberately.

### Bridged object storage and OIDC records

Apply bridges two more records into the same workload-readable tree. Each is copied from the project-isolated tree, written
only when absent or different, never rotated, and the source is never changed.

| Declared block | Source record | Bridged record | Fields |
|---|---|---|---|
| `object_storage` | `secret/proj-<slug>/garage` | `secret/data/<slug>/s3` | `access_key_id`, `secret_access_key` |
| `sso`, per `confidential-web` application | `secret/proj-<slug>/zitadel/oidc/<app>` | `secret/data/<slug>/oidc/<app>` | `client_id`, `client_secret` |

A `public-spa` or `api` application has no client secret, so it has no bridged record. Clean-slate removes both kinds of record.

### The two forms of a KV path

OpenBao's KV v2 engine has two spellings of one location, and this repository uses each in a fixed place:

| Where | Form | Example for slug `example` |
|---|---|---|
| The manifest (`secrets.path`), the ACL policy, the handoff, the HTTP API | **API form**, with `data/` | `secret/data/example/db` |
| The `bao kv` command line | **Logical form**, without `data/` (the CLI adds it) | `bao kv get secret/example/db` |

The canonical `secrets.path` is `secret/data/<slug>`. In v2 the logical form `secret/<slug>` is rejected with
`derived_value_mismatch` and the hint to use the API form. In v1 only the prefix `secret/` is checked, and the roles ignore the value and
derive their own, so a different value is silently without effect. Do not pass the API form to `bao kv`: it would
read `secret/data/data/<slug>/…`.

### Confirming the bridged path (live, placeholders only)

After onboarding a database-declaring project, an operator can confirm the
workload-readable path resolves by logging in with the `<slug>-workload` AppRole
and reading the agreed path. Substitute placeholders with values from your
environment — never commit real tokens or hostnames (see
[`documentation-testing.md`](../.kiro/steering/documentation-testing.md) placeholder rules).

<!-- doctest: requires-infra -->
```bash
# Reads the bridged DB credential on the agreed workload path.
# <SLUG>            — the project slug
# <WORKLOAD_TOKEN>  — a token from a `<slug>-workload` AppRole login (never committed)
bao kv get -field=database_url secret/<SLUG>/db
```

The source record at `secret/proj-<SLUG>/postgres` is **not** reachable by the
workload AppRole by design (least-privilege); a read of it with a workload token
returns a policy denial — that is correct, and is exactly why the bridge exists.

---

## Part E — Migrating a v1 manifest

A manifest without `schema_version` is version 1 and keeps working: the validator reads it with the v1 required fields and
reports the warning `schema_version_missing`. The "v1" column of [Part B](#part-b--field-reference-v2) says how version 1
differs field by field. The real project `infra/projects/dronefleet/consumer-manifest.yml` is a v1 manifest and stays valid.

To move to version 2:

1. Add `schema_version: 2` as the first line.
2. Delete every derivable field whose value equals the derived value: `database.db_name`, `database.db_role`, `sso.org_name`,
   `secrets.policy`, `secrets.path`, `sso.app_registrations[].auth_method`, and `expose.host` when it equals the slug. A value
   that differs is the error `derived_value_mismatch`: the roles never read it, so it was ignored before.
3. Delete a TTL that equals its default (`3600`, `86400`, `86400`, `0`).
4. Replace a repeated host in `redirect_uris` with `${slug}`, `${platform_domain}` or `${expose.host}`.
5. Run the validator with `--platform-domain` (or `--cluster-env-file`) and fix what it reports.

Rules that apply to every manifest, with or without `schema_version`, and that reject a manifest accepted before:
`unknown_key` inside a block, `duplicate_key` at any depth, `expose_requires_workload`, `redirect_uris_required`,
`redirect_uris_not_applicable`, `redirect_uri_invalid`, `redirect_uri_insecure_scheme`, `auth_method_mismatch`,
`derived_value_mismatch`, `token_ttl_order` against the default maximum, and the pattern checks on names, hosts, paths and
role fields. `CHANGELOG.md` lists each with its code.
