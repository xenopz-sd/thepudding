# Consumer handoff artefact — reference

| | |
|---|---|
| **Document type** | Reference (every field, status, error and note id of the file). The task guide for an AI agent is the [AI authoring guide](AI-MANIFEST-AUTHORING.md#read-the-handoff). |
| **Audience** | An app developer or AI agent that reads `consumer-handoff.yml`, and the maintainers who change it. |
| **Authoritative source** | The JSON Schema [`scripts/installer/consumer-handoff.schema.json`](../scripts/installer/consumer-handoff.schema.json). This page is checked against it, see [Checking this page](#checking-this-page). |
| **Specification** | [`.kiro/specs/consumer-handoff-artifact/`](../.kiro/specs/consumer-handoff-artifact/) and [ADR-0033](../.kiro/decisions/0033-handoff-artefact-contract.md) |
| **Classification** | **Internal.** The file holds no secret value, but it holds this cluster's addresses, identifiers and expiry times. Do not publish it, paste it into a public issue or commit it. It is git-ignored. |
| **Owner** | Platform operator (repository owner). |
| **Review trigger** | A change to the handoff schema, a new service block, a new error code or note id. |

> **Written by apply from v0.19.0.** `consumer_apply.py apply` (through `project-consumer-bootstrap.yml`) writes this file at the end of a
> successful run, from the phase failure handlers of a run that stopped in provisioning, bootstrap or handoff (exit 5), and for a
> missing or unreachable platform service found by the preflight (exit 4 and 8). The `consumer_handoff` role still prints its older
> summary, and then prints the banner rendered from the file. Examples of the file are in
> [`docs/examples/consumer-manifests/`](examples/consumer-manifests/README.md) (`*.handoff.yml`).

## What the file is

`infra/projects/<slug>/consumer-handoff.yml` is the machine-readable output of a manifest apply. It tells an app developer or an AI
agent what the platform installed for the project, where it is, how to authenticate, which secret **paths** and environment variable
names to use, the status of every service, and why a service failed. It contains paths, names, ids and endpoints only. It **never**
contains a secret value: no `secret_id`, no database password or connection string, no OIDC client secret, no S3 secret key, no token, no key
material, and not even the `role_id`. The credential files are named by path only.

| Property | Value |
|---|---|
| Location and name | `infra/projects/<slug>/consumer-handoff.yml`, next to the manifest |
| Written by | The apply entry point, and nothing else. `plan`, `status` and the validator never write it. The single exception is `status --update-handoff` and `refresh-credential`, which rewrite named fields of an existing file after validating it. |
| Written when | At the end of every apply that reached the point where the manifest is valid and the slug and VLAN are resolved. That includes a run stopped by `missing_platform_service` (exit 4) or `platform_service_unreachable` (exit 8) and a run that failed part-way (exit 5). It is **not** written, and an existing file is left untouched, when validation fails (exit 1, 2, 3), the slug is not registered (exit 7), or the lock is held (exit 6). |
| Write method | Atomic: a temporary file in the same directory, then a rename. A reader sees the previous complete file or the new complete file. A failed write is reported as `handoff_write_failed` and leaves the previous file intact. |
| Tracked in git | **No.** The path `infra/projects/*/consumer-handoff.yml` is git-ignored, and a test fails if the file is tracked. A fresh checkout has no file. Apply is idempotent and rewrites it. |
| Format | Plain YAML scalars, maps and sequences. No anchors, aliases, tags or multi-document streams. `yaml.safe_load` reads it. The first lines are a comment saying the file is generated, the artefact `schema_version`, and the schema path. |
| Idempotence | Two runs against the same platform state and the same effective manifest give identical files except for the time-derived fields. Key order and list order are fixed by the producer. |

## What a reader may rely on

Read `schema_version` first. If it is higher than the highest version your reader supports, stop with a clear message. The artefact
`schema_version` and the manifest `schema_version` (`manifest.schema_version`) evolve independently.

| You may rely on, within one `schema_version` | You must not rely on |
|---|---|
| The presence and type of every required key. | The order of keys in a mapping. |
| The four statuses and their meaning. | YAML comments. |
| That secret references and `credential` hold paths and names only. | The text of `message`, `text`, `description` and `hint` fields. Match on `code` and `id`. |
| Stable error codes and note ids. | Specific IP addresses or host names. They come from the ledger and can change. |
| Units: `*_seconds` are integers, timestamps are RFC 3339 UTC with `Z`. | The value of time-derived fields: `generated_at`, `issued_at`, `expires_at`, `checked_at`, `waiting_for.observed`. |
| The section order `database`, `sso`, `secrets`, `object_storage`, `workload`, `expose`. | |
| Suggested environment variable names, once published. | |

**Closed and open enumerations.** The status values (`created`, `reused`, `pending`, `failed`) and the `result.status` values are
**closed** within a version, so a reader may switch on them. Error `code`, note `id`, `remedy.kind` and `waiting_for.condition` are **open**:
a later release can add values. Treat an unknown value as the generic case, and for an error use `retryable` and `remedy`. Ignore unknown keys.
The producer's schema rejects unknown keys, so a producer bug fails its own build. The reader contract is to ignore them.
**A value added within version 1.** `services.sso.default_role` can be `false` (releases before this change could not write a handoff for a manifest with `default_role: false`, so no earlier file has it). The artefact `schema_version` stays 1.

---

## Statuses

Each declared block has a section with exactly one status per file.

| Status | Meaning | Evidence in the section |
|---|---|---|
| `created` | This run created at least one resource of the block, or changed one attribute to match the manifest (including an in-place update). | `changes` has at least one entry. |
| `reused` | Every resource already existed and matched. The run changed nothing in the block. | `changes` is empty. |
| `pending` | The platform part is done and a condition that only the app can satisfy is not met yet. Today only `expose` uses it: the route is registered and the app does not answer. | `waiting_for` is present. |
| `failed` | The block could not be provisioned, or the run never tried it. | `error` is present. |

When more than one status could apply the builder picks the first of `failed`, `pending`, `created`, `reused`. A section created in this run that
still waits for the app is `pending`, and its `changes` keep the creation. A `pending` section does not fail the run.

`result.status`: `succeeded` (no section failed), `partial` (at least one failed and at least one did not), `failed` (every declared section failed).
A block the run never attempted, because an earlier block or a dependency check failed, is `failed` with code `not_attempted` and
`context.blocked_by`. Its earlier state is unchanged and unknown to this run. A failing block never rolls back blocks created earlier in the same run.
To observe a status change, run apply again (it is idempotent) or `status`. The file is a snapshot. Nobody edits it.

| Previous file | Next file | Cause |
|---|---|---|
| none | `created`, `reused` | First apply. |
| `created` | `reused` | Re-apply with nothing to change. |
| `created`, `reused` | `created` | Re-apply after the manifest gained an attribute or purpose. |
| `pending` | `reused` | Re-apply after the app came up. |
| `pending` | `pending` | Re-apply and the app still does not answer. |
| `failed` | `created`, `reused` | Re-apply after the cause was fixed. |
| any | `failed` | The run failed in that block, or stopped before it. |

## Error object

Every `failed` section, and every entry of `result.errors`, carries an error object.

| Key | Meaning |
|---|---|
| `code` | Stable code from the catalogue below. |
| `message` | One English sentence, at most 200 characters, produced from a template. |
| `retryable` | `true` when running the same apply again can succeed without a change outside the platform. |
| `remedy` | `{kind, command, description}`. `kind` is `retry`, `install`, `operator` or `none`. `command` is the exact command with placeholders in angle brackets only, or `null` for `operator`. |
| `context` | Non-secret details. The keys depend on the code. At most 200 characters per value. |

| Code | Meaning | `retryable` | `remedy.kind` | `context` keys |
|---|---|---|---|---|
| `missing_platform_service` | A platform service the block needs is not installed. The run stopped before any change. | false | `install` | `service`, `required_by`, `check` |
| `platform_service_unreachable` | The service is installed but did not answer or is unavailable (for example OpenBao is sealed). | true | `retry` | `service`, `check` |
| `provision_failed` | The onboarder for the block failed. | true | `retry` | `step` |
| `secret_write_failed` | An OpenBao write or its read-back failed. Names the path, never a value. | true | `retry` | `path` |
| `credential_stage_failed` | The AppRole files could not be placed on the ready guest. | true | `retry` | `guest` |
| `guest_not_ready` | The workload guest does not meet the ready-guest contract. | true | `retry` | `check` |
| `route_registration_failed` | The Traefik route for `expose` could not be registered. | true | `retry` | `host` |
| `not_attempted` | The run did not try this block. | true | `retry` | `blocked_by` |
| `handoff_write_failed` | Run-level only. The file could not be written or failed its own schema. | true | `retry` | `reason` (`io` or `schema`) |

A fact that could not be captured while the block itself succeeded is reported as a warning `{code: fact_unavailable, path, message}`, and the
field is `null` where the schema allows it. A `failed` section contains no fact that the failure made unknowable.

---

## Field reference

Paths are written from the top of the file. `<section>` stands for any entry of `services`. A name in angle brackets such as `<endpoint>`
is a shared object that several fields use, described once. `[]` marks a list item. **R** marks a required key, **o** an optional one
(the parent object being present).

<!-- schema-fields:start -->

### Top level

| Field | | Meaning |
|---|---|---|
| `schema_version` | R | Integer `1`. Read it first. |
| `generated_at` | R | When the file was written (UTC, RFC 3339 with `Z`). |
| `slug` | R | The project slug. |
| `vlan_id` | R | Project VLAN, 100 to 254, resolved from the registry. Never declared in the manifest. |
| `environment` | R | `dev`, `ci`, `acc` or `prod`: the environment of the cluster that wrote the file. |
| `platform_domain` | R | The platform DNS domain (`PLATFORM_DOMAIN`). |
| `manifest` | R | The manifest this run applied. |
| `manifest.path` | R | Repository-relative path of the manifest. |
| `manifest.schema_version` | R | The manifest's `schema_version`. |
| `manifest.sha256` | R | SHA-256 of the manifest bytes. If it differs from the file on disk, the handoff is stale: apply again. |
| `result` | R | The run summary. |
| `result.status` | R | `succeeded`, `partial` or `failed`. |
| `result.exit_code` | R | The process exit code of the apply. It equals the code the launcher returned. See the [apply reference](CONSUMER-APPLY-REFERENCE.md#exit-codes). |
| `result.counts` | R | Number of sections per status. |
| `result.counts.created` | R | Sections with status `created`. |
| `result.counts.reused` | R | Sections with status `reused`. |
| `result.counts.pending` | R | Sections with status `pending`. |
| `result.counts.failed` | R | Sections with status `failed`. |
| `result.errors` | R | Run-level errors, for example `handoff_write_failed`. Empty when none. |
| `result.errors[]` | R | One `<error>` object. |
| `services` | R | One section per **declared** block, in the order `database`, `sso`, `secrets`, `object_storage`, `workload`, `expose`. A block that is not declared has no key. `enabled: false` counts as not declared. |
| `platform` | R | The five platform-wide services, always all present. |

### Fields every section has

| Field | | Meaning |
|---|---|---|
| `<section>.status` | R | `created`, `reused`, `pending` or `failed`. |
| `<section>.changes` | o | What this run created or updated in the block. |
| `<section>.changes[]` | R | One `<change>`. Required and non-empty when the status is `created`, empty when `reused`. |
| `<section>.warnings` | o | Facts that could not be captured. |
| `<section>.warnings[]` | R | One `<warning>`. |
| `<section>.notes` | o | Consumption notes that apply to the effective manifest. |
| `<section>.notes[]` | R | One `<note>`. |
| `<section>.error` | o | Present exactly when the status is `failed`. One `<error>`. |
| `<section>.waiting_for` | o | Present exactly when the status is `pending`. One `<waitingFor>`. |

### Shared objects

| Field | | Meaning |
|---|---|---|
| `<change>.resource` | R | What changed, for example `bucket proj-example-files-uploads`. |
| `<change>.action` | R | `create` or `update`. |
| `<change>.destructive` | R | `true` only when the update removes or narrows something (the `sso.roles` reconciliation, a route removal). |
| `<warning>.code` | R | `fact_unavailable`. |
| `<warning>.path` | R | RFC 6901 JSON pointer, within the section, of the field that is `null`. |
| `<warning>.message` | R | One sentence, at most 200 characters. |
| `<note>.id` | R | Stable identifier. Match on this, never on the text. See [Note ids](#note-ids). |
| `<note>.text` | R | At most 300 characters. |
| `<error>.code` | R | A code from the [error catalogue](#error-object). |
| `<error>.message` | R | One sentence, at most 200 characters. |
| `<error>.retryable` | R | Whether running the same apply again can succeed. |
| `<error>.remedy` | R | What to do next. |
| `<error>.context` | o | Non-secret details. Keys: `service`, `required_by`, `check`, `step`, `path`, `guest`, `host`, `blocked_by`, `reason`. |
| `<remedy>.kind` | R | `retry`, `install`, `operator` or `none`. |
| `<remedy>.command` | R | The exact command, or `null` for `operator`. For `install` it is the install command of the missing service with the real cluster env file path. |
| `<remedy>.description` | R | What to do, in one or two sentences. |
| `<waitingFor>.condition` | R | `app_health`. Open enumeration. |
| `<waitingFor>.observed` | R | What the probe saw. |
| `<waitingFor>.observed.result` | R | `no_response`, `no_router_or_path` or `backend_not_answering`. |
| `<waitingFor>.observed.http_status` | R | The HTTP status, or `null` when there was no response. |
| `<waitingFor>.checked_at` | R | When the probe ran. |
| `<endpoint>.host` | R | Host name or IPv4 address. |
| `<endpoint>.port` | R | TCP port. |
| `<endpoint>.scope` | R | `internal` (reachable on the project VLAN or a platform VLAN) or `edge` (through the shared Traefik). |
| `<endpoint>.protocol` | R | `https`, `http`, `postgresql` or `mysql`. |
| `<secretRef>.purpose` | R | What the secret is for, for example `database_url`. |
| `<secretRef>.path` | R | OpenBao path in the API form, always `secret/data/<slug>/…` for an app-readable secret. |
| `<secretRef>.field` | R | The field name inside the record. |
| `<secretRef>.env` | o | Suggested environment variable name, or `null`. |
| `<secretRef>.app_readable` | R | `true` when the workload AppRole can read the path. Always `true` in `secret_refs` and `app_secret_refs`. |
| `<secretRef>.state` | R | `present`, `absent` or `not_verified`, from a read-only metadata probe. |
| `<secretRef>.agent_mapping` | o | The `openbao-agent` mapping needed when the secret is not in the agent's default mapping, or `null`. |
| `<secretRef>.agent_mapping.kv_subpath` | R | The sub-path below `secret/data/<slug>/`. |
| `<secretRef>.agent_mapping.kv_field` | R | The field to render. |
| `<secretRef>.agent_mapping.env_key` | R | The environment variable the rendered file defines. |
| `<operatorRef>.path` | R | A secret only the operator can read (the `secret/proj-<slug>/…` source records). |
| `<operatorRef>.fields` | R | Field names in that record. No environment variable is suggested. |
| `<operatorRef>.app_readable` | R | Always `false`. |
| `<publicEnv>.env` | R | Environment variable name. |
| `<publicEnv>.value` | R | A non-secret configuration value. A database URL scheme is rejected here. |

### `services.database` (SVC-01)

| Field | | Meaning |
|---|---|---|
| `services.database` | | Section present when `database` is declared. Also has the [fields every section has](#fields-every-section-has). |
| `services.database.engine` | o | `postgres` or `mariadb`. |
| `services.database.tier` | o | `small` or `medium`. |
| `services.database.endpoint` | o | `<endpoint>` of the database, scope `internal`, port `5432` (`postgresql`) or `3306` (`mysql`), host `10.0.<vlan>.10`. |
| `services.database.database_name` | o | The derived database name (`<sl>`). |
| `services.database.role_name` | o | The derived application role (`<sl>_app`). |
| `services.database.secret_refs` | o | App-readable references. One entry: `secret/data/<slug>/db`, field `database_url`, env `DATABASE_URL`. |
| `services.database.secret_refs[]` | R | One `<secretRef>`. |
| `services.database.operator_refs` | o | The source record `secret/proj-<slug>/postgres`. The app cannot read it. |
| `services.database.operator_refs[]` | R | One `<operatorRef>`. |

### `services.sso` (SVC-06)

| Field | | Meaning |
|---|---|---|
| `services.sso` | | Section present when `sso` is declared. |
| `services.sso.issuer` | o | `https://auth.<platform_domain>`. |
| `services.sso.discovery_url` | o | `<issuer>/.well-known/openid-configuration`. Read `jwks_uri` from that document. It is not in this file. |
| `services.sso.endpoint` | o | `<endpoint>` of the issuer, scope `edge`, port 443. |
| `services.sso.org` | o | The project's ZITADEL organization. |
| `services.sso.org.name` | R | `proj-<slug>`. |
| `services.sso.org.id` | R | The organization id (digits), or `null` with a `fact_unavailable` warning. |
| `services.sso.org.scope` | R | `urn:zitadel:iam:org:id:<id>`, or `null`. Request it so new users land in this organization. |
| `services.sso.project` | o | The ZITADEL project. |
| `services.sso.project.id` | R | The project id (digits), or `null`. |
| `services.sso.applications` | o | One entry per `app_registrations[]` entry. |
| `services.sso.applications[].name` | R | The registration name. |
| `services.sso.applications[].app_type` | R | `public-spa`, `confidential-web` or `api`. |
| `services.sso.applications[].auth_method` | R | `none`, `basic` or `jwt-profile`. |
| `services.sso.applications[].client_id` | R | The OIDC client id, or `null` with a `fact_unavailable` warning. Not a secret. |
| `services.sso.applications[].redirect_uris` | R | The effective, substituted redirect URIs. |
| `services.sso.applications[].has_client_secret` | R | `true` only for `confidential-web`. The secret is then at the `secret_refs` path. |
| `services.sso.roles` | o | The effective role keys. |
| `services.sso.default_role` | o | The default role key; `null` when the manifest does not set one (the platform leaves the default role untouched); `false` when the manifest sets `default_role: false` and the platform-owned grant was removed. A reader must accept all three. |
| `services.sso.project_role_assertion` | o | Whether tokens carry the role claim. |
| `services.sso.token` | o | What a token validator needs. |
| `services.sso.token.scopes` | R | Scopes the app requests, with ids filled in where known. |
| `services.sso.token.roles_claim` | R | `urn:zitadel:iam:org:project:<project_id>:roles`, an object keyed by role key. `null` when `project_role_assertion` is `false` or the project id is unknown. |
| `services.sso.public_env` | o | Non-secret values, for example `OIDC_ISSUER`. |
| `services.sso.public_env[]` | R | One `<publicEnv>`. |
| `services.sso.secret_refs` | o | App-readable secrets: the OIDC client secret of each `confidential-web` app at `secret/data/<slug>/oidc/<app>`. |
| `services.sso.secret_refs[]` | R | One `<secretRef>`. |
| `services.sso.operator_refs` | o | The source records `secret/proj-<slug>/zitadel/oidc/<app>`. |
| `services.sso.operator_refs[]` | R | One `<operatorRef>`. |

### `services.secrets` (SVC-07)

| Field | | Meaning |
|---|---|---|
| `services.secrets` | | Section present when `secrets` is declared. |
| `services.secrets.endpoint` | o | `<endpoint>` of the OpenBao primary, scope `internal`, port 8200. The app does not call it. The sidecar does. |
| `services.secrets.policy` | o | `policy-<slug>`. |
| `services.secrets.approle` | o | The workload AppRole. |
| `services.secrets.approle.mount` | R | `approle`. |
| `services.secrets.approle.role` | R | `<slug>-workload`. |
| `services.secrets.approle.login_path` | R | `auth/approle/login`. |
| `services.secrets.kv` | o | The KV engine of the project. |
| `services.secrets.kv.mount` | R | `secret`. |
| `services.secrets.kv.version` | R | `2`. |
| `services.secrets.kv.prefix` | R | `secret/data/<slug>`, the API form. |
| `services.secrets.ttl` | o | The effective TTLs, after defaults. |
| `services.secrets.ttl.token_ttl_seconds` | R | Workload token TTL. |
| `services.secrets.ttl.token_max_ttl_seconds` | R | Workload token maximum TTL. |
| `services.secrets.ttl.secret_id_ttl_seconds` | R | `secret_id` TTL. |
| `services.secrets.ttl.secret_id_num_uses` | R | `0` means unlimited within the TTL. |
| `services.secrets.credential` | o | How the sidecar gets its first credential. [Details](#the-first-credential). |
| `services.secrets.credential.mode` | R | `approle_staged_files`. |
| `services.secrets.credential.role_id_file` | R | Guest path of the `role_id` file. |
| `services.secrets.credential.secret_id_file` | R | Guest path of the `secret_id` file. |
| `services.secrets.credential.file_mode` | R | `0600`. |
| `services.secrets.credential.staged` | R | `true` when both files exist on the guest after this run. `false` when there is no guest. |
| `services.secrets.credential.consumer` | R | `openbao-agent sidecar`. The app never reads these files. |
| `services.secrets.credential.secret_id` | R | Lifetime of the `secret_id`. |
| `services.secrets.credential.secret_id.ttl_seconds` | R | TTL in seconds. |
| `services.secrets.credential.secret_id.num_uses` | R | `0` means unlimited within the TTL. |
| `services.secrets.credential.secret_id.issued_at` | R | When apply minted it, or `null`. |
| `services.secrets.credential.secret_id.expires_at` | R | `issued_at` plus the TTL, or `null`. |
| `services.secrets.credential.token` | R | Lifetime of the token the sidecar gets. |
| `services.secrets.credential.token.ttl_seconds` | R | Token TTL. |
| `services.secrets.credential.token.max_ttl_seconds` | R | Token maximum TTL. |
| `services.secrets.credential.on_expiry` | R | What an expired credential looks like. |
| `services.secrets.credential.on_expiry.symptom` | R | The observable symptom, in one sentence. |
| `services.secrets.credential.on_expiry.retry_interval_seconds` | R | How often the sidecar retries (default 30). |
| `services.secrets.credential.on_expiry.render_timeout_seconds` | R | How long the workload waits for the rendered file (default 120). |
| `services.secrets.credential.refresh` | R | How to get a new `secret_id` without a human and without the admin token. |
| `services.secrets.credential.refresh.mode` | R | `command`. Other modes may be added later (open). |
| `services.secrets.credential.refresh.command` | R | The command, with `<apply-command>` standing for the apply entry point. See the [apply reference](CONSUMER-APPLY-REFERENCE.md#refresh-credential). |
| `services.secrets.credential.refresh.needs_admin_token` | R | Always `false`. |
| `services.secrets.credential.refresh.scope` | R | What the refresh identity may do: one `update` on one role's `secret-id` endpoint. |
| `services.secrets.credential.refresh.reload` | R | `sidecar_restart` or `file_reread`: how the sidecar picks up the new `secret_id`. |
| `services.secrets.app_secret_refs` | o | **Every** app-readable secret of the project, from all sections. Build the environment from this list. |
| `services.secrets.app_secret_refs[]` | R | One `<secretRef>`, repeated by reference from the section that produced it. |

### `services.object_storage` (SVC-03)

| Field | | Meaning |
|---|---|---|
| `services.object_storage` | | Section present when `object_storage` is declared. |
| `services.object_storage.endpoints` | o | The two S3 endpoints. |
| `services.object_storage.endpoints.edge` | R | `<endpoint>` through Traefik: `s3.<platform_domain>`, port 443, `https`. |
| `services.object_storage.endpoints.internal` | R | `<endpoint>` on the storage guest, port 3900, plain `http`. |
| `services.object_storage.region` | o | `garage`. |
| `services.object_storage.addressing` | o | `path`. Path-style addressing is required. |
| `services.object_storage.key_name` | o | `proj-<slug>-cikey`, the one bucket-scoped key. |
| `services.object_storage.buckets` | o | One entry per purpose. |
| `services.object_storage.buckets[].purpose` | R | The manifest purpose. |
| `services.object_storage.buckets[].name` | R | `proj-<slug>-<purpose>`. |
| `services.object_storage.buckets[].website` | R | `true` when served publicly and anonymously. |
| `services.object_storage.buckets[].website_url` | R | `https://proj-<slug>-<purpose>.web.<platform_domain>/` for a website bucket, else `null`. |
| `services.object_storage.public_env` | o | Non-secret values: region and endpoint. |
| `services.object_storage.public_env[]` | R | One `<publicEnv>`. |
| `services.object_storage.secret_refs` | o | The S3 key at `secret/data/<slug>/s3`: `access_key_id` and `secret_access_key`. |
| `services.object_storage.secret_refs[]` | R | One `<secretRef>`. |
| `services.object_storage.operator_refs` | o | The source record `secret/proj-<slug>/garage`. |
| `services.object_storage.operator_refs[]` | R | One `<operatorRef>`. |

### `services.workload` (the ready guest)

| Field | | Meaning |
|---|---|---|
| `services.workload` | | Section present when `workload.enabled` is true. `created` or `reused` means the guest is **ready**. It is never `pending` because the app is not deployed: deploying is the app developer's step. |
| `services.workload.hostname` | o | `workload-<vlan>-<instance>`. |
| `services.workload.address` | o | The guest address, read from the host-index ledger. |
| `services.workload.tier` | o | `small` or `medium`. |
| `services.workload.count` | o | Number of guests. |
| `services.workload.tags` | o | `proj-<slug>-workload`. |
| `services.workload.vmid` | o | Proxmox VM id (`vlan_id * 1000 + host_index`). |
| `services.workload.ready` | o | `true` when every applicable ready check passed. |
| `services.workload.ready_checks` | o | One entry per applicable check. |
| `services.workload.ready_checks[].id` | R | The check id. See [ready checks](#ready-checks). |
| `services.workload.ready_checks[].passed` | R | Whether it passed. The first failed check is `error.context.check` when the section failed with `guest_not_ready`. |
| `services.workload.access` | o | How the deployer reaches the guest. |
| `services.workload.access.ssh` | R | SSH access. |
| `services.workload.access.ssh.host` | R | The guest address. |
| `services.workload.access.ssh.user` | R | The SSH user, taken from the inventory (`root`). No key is ever in the file. |
| `services.workload.stack_dir` | o | The directory the reference deployer uses. A suggestion, not a requirement. |

### `services.expose` (Traefik route, SVC-09)

| Field | | Meaning |
|---|---|---|
| `services.expose` | | Section present when `expose.enabled` is true. |
| `services.expose.url` | o | `https://<host>.<platform_domain>`. |
| `services.expose.host` | o | The bare host label. |
| `services.expose.endpoint` | o | `<endpoint>` of the exposed URL, scope `edge`, port 443. |
| `services.expose.ingress` | o | The Traefik address that serves the route. |
| `services.expose.ingress.host` | R | The Traefik address. |
| `services.expose.ingress.port` | R | `443`. |
| `services.expose.backend` | o | What the app must meet. It is not how the app is built. |
| `services.expose.backend.port` | R | The port on the workload guest where the app must listen (not on loopback only). |
| `services.expose.backend.tls` | R | `terminate` or `passthrough`. |
| `services.expose.backend.health_path` | R | The path the platform probes and the app must serve. |
| `services.expose.route` | o | The route. |
| `services.expose.route.registered` | R | `true` when the Traefik route is registered. |

### `platform` (reported, never declared)

Each entry is always present. `availability` comes from a bounded read-only probe and **never fails a run**. An `unavailable` entry carries a `remedy` with the install command.

| Field | | Meaning |
|---|---|---|
| `platform.pki` | R | SVC-08 internal PKI. |
| `platform.pki.availability` | R | `available`, `unavailable` or `unknown`. |
| `platform.pki.remedy` | o | A `<remedy>`. Required when `unavailable`. |
| `platform.pki.notes` | o | Notes. |
| `platform.pki.notes[]` | R | One `<note>`, for example `trust_ca_bundle`. |
| `platform.pki.trust_mode` | o | `platform_ca` or `self_signed_dev`. |
| `platform.pki.ca_bundle` | o | Where the CA bundle is, or `null` when no platform CA is published. |
| `platform.pki.ca_bundle.control_node_path` | R | `.pki/platform-root-ca.pem` on the control node. |
| `platform.pki.ca_bundle.guest_path` | R | `/usr/local/share/ca-certificates/platform-root-ca.crt` on the guest. A **container does not see the host trust store**: mount this file into the container and point the app runtime at it. |
| `platform.reverse_proxy` | R | SVC-09 reverse proxy. |
| `platform.reverse_proxy.availability` | R | As above. |
| `platform.reverse_proxy.remedy` | o | As above. |
| `platform.reverse_proxy.notes` | o | Notes. |
| `platform.reverse_proxy.notes[]` | R | One `<note>`. |
| `platform.reverse_proxy.ingress` | o | The Traefik address. |
| `platform.reverse_proxy.ingress.host` | R | The Traefik address. |
| `platform.reverse_proxy.ingress.port` | R | `443`. |
| `platform.reverse_proxy.wildcard` | o | `*.<platform_domain>`. |
| `platform.reverse_proxy.tls` | o | `platform_ca` or `self_signed_dev`. |
| `platform.dns` | R | SVC-10 internal DNS. |
| `platform.dns.availability` | R | As above. |
| `platform.dns.remedy` | o | As above. |
| `platform.dns.notes` | o | Notes. |
| `platform.dns.notes[]` | R | One `<note>`, for example `dns_not_used_by_containers_in_dev`. |
| `platform.dns.resolver` | o | The resolver. |
| `platform.dns.resolver.host` | R | The resolver address. |
| `platform.dns.resolver.port` | R | `53`. |
| `platform.dns.zone` | o | The platform zone. |
| `platform.observability` | R | SVC-17/18 observability. A project has no per-project scrape or log shipping. |
| `platform.observability.availability` | R | As above. |
| `platform.observability.remedy` | o | As above. |
| `platform.observability.notes` | o | Notes. |
| `platform.observability.notes[]` | R | One `<note>`. |
| `platform.observability.grafana` | o | The dashboards. |
| `platform.observability.grafana.url` | R | `https://grafana.<platform_domain>`. |
| `platform.observability.prometheus` | o | `<endpoint>` of Prometheus. |
| `platform.observability.loki` | o | `<endpoint>` of Loki. |
| `platform.mail` | R | The dev mail catcher. Dev only. |
| `platform.mail.availability` | R | As above. |
| `platform.mail.remedy` | o | As above. |
| `platform.mail.notes` | o | Notes. |
| `platform.mail.notes[]` | R | One `<note>`. |
| `platform.mail.smtp` | o | The SMTP listener. |
| `platform.mail.smtp.host` | R | The catcher address. |
| `platform.mail.smtp.port` | R | `1025`. |
| `platform.mail.ui` | o | The web UI. |
| `platform.mail.ui.url` | R | `https://mail.<platform_domain>`. |
| `platform.mail.environments` | o | The environments in which the catcher exists, for example `dev`. |

<!-- schema-fields:end -->

### Ready checks

`services.workload.ready_checks[].id` values the apply specification defines (an open set; a check that does not apply is omitted):

| Check id | Passes when |
|---|---|
| `ssh_reachable` | SSH as the access user succeeds. |
| `container_runtime` | The Docker daemon answers and `docker compose version` succeeds on the guest. |
| `ca_trust` | The platform root CA is in the guest trust store (only when a root is published). |
| `credential_staged` | The credential directory (mode 0700) and both files (mode 0600, non-empty) exist on the guest. |
| `openbao_reachable_from_guest` | OpenBao answers its health endpoint from the guest. |
| `agent_rendered` | The sidecar is healthy and the rendered `secrets.env` is non-empty. |
| `route_registered` | The route fragment exists on the Traefik guest. |

The credential check id is `credential_staged`, in this page, the apply specification and the example handoffs.

### Note ids

`<note>.id` is one of these. The set is open, so ignore an id you do not know. A note appears only when it applies to the effective manifest.

| Id | Section | What it tells you |
|---|---|---|
| `db_credential_not_rotated` | `database` | Apply never rotates the database credential. |
| `database_url_scheme_unverified` | `database` | The bridged URL scheme is `postgresql://`. For `mariadb` it is not verified. |
| `oidc_browser_reachability` | `sso` | The end user's browser must resolve and trust the issuer host and the app host. In dev this needs split DNS and the self-signed trust step. |
| `oidc_server_side_reachability` | `sso` | The app's backend must resolve the issuer and trust its certificate to fetch discovery and JWKS. |
| `roles_claim_unverified_for_user_tokens` | `sso` | The project roles claim was observed for client-credentials tokens. For browser users it is not confirmed. |
| `api_app_key_not_stored` | `sso` | The JWT key of an `api` application is created once and is not stored anywhere by the platform. |
| `self_registration_needs_mail` | `sso` | Self-registration needs the mail catcher (dev) or a real SMTP provider, the org scope, and a `default_role`. |
| `consume_via_rendered_secret_file` | `secrets` | The app reads environment variables from the sidecar-rendered file and never calls OpenBao. |
| `credential_unattended_lifetime` | `secrets` | An unattended app runs for about `secret_id_ttl` after the last mint unless the `secret_id` is refreshed. |
| `openbao_tls_posture` | `secrets` | OpenBao uses a self-signed certificate in dev. With the platform CA it is verified. |
| `s3_path_style_required` | `object_storage` | Use path-style S3 addressing. |
| `s3_key_not_rotated_by_apply` | `object_storage` | A re-run never rotates the key. Rotation is an operator action. |
| `s3_buckets_not_deleted` | `object_storage` | Removing a purpose from the manifest never deletes its bucket. |
| `s3_edge_tls_trust` | `object_storage` | The edge endpoint presents the Traefik certificate. See `platform.pki`. |
| `expose_browser_reachability` | `expose` | Resolve the platform domain through the internal DNS and, in dev, accept the self-signed certificate. |
| `expose_redirect_uri_match` | `expose` | The OIDC redirect URI must equal the exposed URL plus the app's callback path. |
| `trust_ca_bundle` | `platform.pki` | Where the CA bundle is, and that containers must mount it. |
| `dns_not_used_by_containers_in_dev` | `platform.dns` | Containers do not use the platform resolver in dev. |
| `no_per_project_scrape_or_log_shipping` | `platform.observability` | The platform scrapes and ships logs per guest. A project has no scrape or log setting. |

### The first credential

The workload's OpenBao agent sidecar logs in with the project AppRole. Apply stages the two credential files on the ready guest at the paths in
`services.secrets.credential` (directory mode 0700, files mode 0600, owner root). **The app never reads them.** The sidecar does, and renders every
`app_secret_refs` entry into one environment file that the app reads. The file holds the first `secret_id` only. After `secret_id_ttl`, and once the sidecar's
token has reached its maximum, the sidecar can no longer log in: it logs an authentication failure, writes no file, and the workload never becomes healthy.
The fix needs no human and no admin token: run the command in `credential.refresh.command`. It uses a narrowly scoped refresh identity (one `update` on one
role's `secret-id` endpoint) and re-stages the file. The apply specification states that, under the first release's trust model (the agent runs as the operator's
OS user on the control node), the gates are guard rails and not a sandbox. See the [apply reference](CONSUMER-APPLY-REFERENCE.md#trust-model).

### Which secrets the app can read

The workload AppRole is bound to `policy-<slug>`, which grants only `secret/{data,metadata,delete,undelete,destroy}/<slug>/*`. Apply copies every secret the app needs
into that tree, once and without rotating the source: the database URL to `secret/data/<slug>/db`, the S3 key to `secret/data/<slug>/s3`, each OIDC client secret to
`secret/data/<slug>/oidc/<app>`. Those are the `secret_refs` and `app_secret_refs`. The source records under `secret/proj-<slug>/…` are the `operator_refs`: the app cannot read them.
The database path is defined in the [manifest reference](CONSUMER-MANIFEST-REFERENCE.md#workload-readable-db-credential-path-authoritative).

---

## Checking this page

The check below runs offline. It reads the schema and this page and fails if a schema property is missing from the field tables, if a field table lists a property that the schema does not
have, or if a [valid example handoff](examples/consumer-manifests/README.md) does not validate. Shared objects are checked once, under their angle-bracket name. 

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python - <<'PY'
import glob, json, re, sys, yaml
from jsonschema import Draft202012Validator

SCHEMA = "scripts/installer/consumer-handoff.schema.json"
SHARED = {"endpoint", "secretRef", "operatorRef", "publicEnv", "change", "warning", "error", "remedy", "waitingFor", "note"}
schema = json.load(open(SCHEMA))
defs, schema_paths, done = schema["$defs"], set(), set()

def visit(node, prefix):
    if "$ref" in node:
        name = node["$ref"].split("/")[-1]
        if name in SHARED:
            schema_paths.add(prefix)
            if name not in done:
                done.add(name)
                visit(defs[name], f"<{name}>")
            return
        node = {**defs[name], **{k: v for k, v in node.items() if k != "$ref"}}
    for sub in node.get("allOf", []):
        if sub.get("$ref", "").endswith("/sectionBase"):
            if "sectionBase" not in done:
                done.add("sectionBase")
                visit(defs["sectionBase"], "<section>")
        else:
            visit(sub, prefix)
    for key, child in node.get("properties", {}).items():
        path = f"{prefix}.{key}" if prefix else key
        schema_paths.add(path)
        visit(child, path)
    if "items" in node:
        visit(node["items"], prefix + "[]")

visit(schema, "")
text = open("docs/CONSUMER-HANDOFF-REFERENCE.md").read()
region = text.split("<!-- schema-fields:start -->")[1].split("<!-- schema-fields:end -->")[0]
documented = set(re.findall(r"^\| `([^`]+)` \|", region, re.M))
missing = sorted(schema_paths - documented)
extra = sorted(documented - schema_paths)
validator = Draft202012Validator(schema)
bad = [p for p in sorted(glob.glob("docs/examples/consumer-manifests/*.handoff.yml"))
       if list(validator.iter_errors(yaml.safe_load(open(p))))]
print(f"schema paths: {len(schema_paths)}, documented: {len(documented)}")
print("missing from this page:", missing or "none")
print("not in the schema:", extra or "none")
print("example handoffs that fail the schema:", bad or "none")
sys.exit(1 if missing or extra or bad else 0)
PY
```

---

## Related documents

- [AI authoring guide](AI-MANIFEST-AUTHORING.md#read-the-handoff): the task guide and a reader snippet.
- [Consumer apply reference](CONSUMER-APPLY-REFERENCE.md): the command that writes this file, and its exit codes.
- [Consumer manifest reference](CONSUMER-MANIFEST-REFERENCE.md): the input that this file reports on.
- [ADR-0033](../.kiro/decisions/0033-handoff-artefact-contract.md): why the file is YAML, versioned, secret-free and has four statuses.
