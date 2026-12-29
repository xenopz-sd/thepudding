# Authoring a Consumer_Manifest and using the result — guide for an AI agent

| | |
|---|---|
| **Document type** | How-to guide with embedded reference tables. It is written to be the **only context** an agent needs. |
| **Audience** | A generative-AI agent that writes a consumer manifest, applies it with The Pudding, reads the handoff file and deploys its own application. A human reviewer can read it too. |
| **Authoritative sources** | Fields: `scripts/installer/consumer-manifest.schema.json`. Error codes: `scripts/installer/consumer-validation-result.schema.json`. Exit codes and commands: the [apply reference](CONSUMER-APPLY-REFERENCE.md). The handoff file: the [handoff reference](CONSUMER-HANDOFF-REFERENCE.md) and `scripts/installer/consumer-handoff.schema.json`. **This guide repeats the facts an agent needs, so it can be read alone. If a copy here differs from its source, the source wins and this guide is wrong.** Tests keep them equal. |
| **Owner** | Platform operator (repository owner). |
| **Review trigger** | A new or changed manifest field, error code, exit code, handoff field or note id. |

> **From v0.19.0, verified end to end.** The v2 manifest contract (`consumer_manifest.py`) and the apply entry point
> `scripts/installer/consumer_apply.py` (`register`, `plan`, `apply`, `status`, `refresh-credential`) are tested offline, and an AI agent given only
> this guide and the manifest schema wrote a manifest, applied it, read the handoff and deployed an app on a throwaway cluster (AT-LV-15). Commands that need a
> cluster are marked `requires-infra`. Treat a result that contradicts this guide as a platform defect and report it.
>
> **An agent that builds an app in its own repository** should use the [Agent Skill](../skills/thepudding/SKILL.md): the same rules, the manifest in the app repository, and `deploy`. Its reference files are generated from the sections of this guide marked `<!-- skill:... -->`.

## Rules for the agent

1. **Use only the documented commands.** `<launcher>` below stands for `~/venv/devinfra/bin/python scripts/installer/consumer_apply.py` and `<validator>` for `~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py`.
2. **Never open the cluster env file** (`<cluster-env-file>`). The operator gives you its path. You pass the path to the commands and never read it. It holds admin tokens.
3. **Never open `$HOME/.openbao-workload/`**, and never run `bao`, `terraform`, `pct`, `qm` or raw `docker` against a platform guest. You may use `ssh` only to **your own workload guest**, at the address the handoff gives.
4. **Never edit `consumer-handoff.yml`** or `infra/platform-foundation/consumer-policy.yaml`, and never change a file outside your manifest's directory and your own app directory. With the manifest outside the clone, change nothing in the clone.
5. **Never write a secret value anywhere**: not in the manifest, not in a log, not in a message to the user. The manifest has no field for one.
6. **Match on `code` and `path`, never on `message` or `hint` text.** Read `context` for the exact value to use.
7. **Do not set the environment yourself.** The cluster env file decides it. If a flag is denied, remove it and tell the user. Do not look for a way around the policy.
8. **Install platform services only through `apply --install-missing`, and only in local mode.** Every apply result states `registration_mode`. In `local` mode, when apply exits 4, run the same apply with `--install-missing`. Never run a per-service install command from an error yourself. In `gitlab` mode, do not install anything: report the commands to the operator (see [Dependencies fail closed](#dependencies-fail-closed)).

## The loop

```mermaid
---
config:
  layout: elk
---
flowchart TD
  W["1 write the manifest"] --> V["2 validate"]
  V -->|errors| F["fix from code, path, context"] --> V
  V -->|valid| P["3 plan"]
  P --> A["4 apply (local mode: --install-missing)"]
  A -->|exit 7, gitlab mode| REG["register --wait"] --> A
  A -->|exit 4, local mode| A
  A -->|exit 4 gitlab mode, or 8| STOP["stop, report to the operator"]
  A -->|exit 5, retryable| A
  A -->|exit 0| H["6 read the handoff"]
  H --> D["7 write your Compose file, then deploy"]
  D --> S["8 status, then status --update-handoff"]
```

---

## Step 1 — Write the minimal manifest

The smallest valid manifest is two lines. It validates and provisions nothing.

<!-- doctest: display-only -->
```yaml
# yaml-language-server: $schema=../../../scripts/installer/consumer-manifest.schema.json
schema_version: 2
slug: example-minimal
```

- **File:** in the app's own repository, for example `thepudding/consumer-manifest.yml` (any directory outside the clone), or in the
  clone at `infra/projects/<slug>/consumer-manifest.yml`, where the directory name must equal `slug`. Outside the clone, apply copies the
  manifest into the clone and writes `consumer-handoff.yml` beside yours; pass your path as `--manifest` to every command. The commands
  below show the clone path.
- **Schema:** `scripts/installer/consumer-manifest.schema.json` (JSON Schema, draft 2020-12). Read it as the field reference: every property has a `description`, every object is closed (`additionalProperties: false`), and defaults are in the schema. The comment on the first line makes editors load it. The validator ignores it.
- **`slug`:** lowercase letters and digits, single hyphens between them, at most 20 characters (`^[a-z0-9]+(-[a-z0-9]+)*$`). It must already be registered (Step 3), and it must not be a [reserved name](#limits-you-can-hit).
- **`schema_version`:** write `2`. Without it the manifest is treated as version `1` with the warning `schema_version_missing`.
- **Every block is optional.** Add only what the project needs. An empty block is valid where the schema has no required field: `database: {}`, `secrets: {}`.
- **Never write:** a secret value, a VLAN id, an IP address, an image name, a Compose file or a deploy step. The manifest says **what the project needs**, never how the app is built.

<!-- skill:manifest -->
### What the platform derives (leave these fields out)

If you write one of these it must equal the derived value, otherwise the error is `derived_value_mismatch`. Leave them out.

| Field | Derived value |
|---|---|
| `database.db_name` | the slug with `-` replaced by `_` |
| `database.db_role` | `<db_name>_app` |
| `sso.org_name` | `proj-<slug>` |
| `sso.app_registrations[].auth_method` | `public-spa` → `none`, `confidential-web` → `basic`, `api` → `jwt-profile` |
| `secrets.policy` | `policy-<slug>` |
| `secrets.path` | `secret/data/<slug>` (the API form, with `data/`) |
| `expose.host` | `<slug>` |

**Defaults you can leave out:** `database.engine` `postgres`; `database.tier` `small`; `workload.enabled` `false`, `workload.tier` `small`, `workload.count` `1`; `expose.enabled` `false`, `expose.port` `8080`, `expose.tls` `terminate`, `expose.health_path` `/`;
`secrets.workload_token_ttl` `3600`, `workload_token_max_ttl` `86400`, `secret_id_ttl` `86400`, `secret_id_num_uses` `0`; `sso.roles` `admin`, `member`, `viewer`; `sso.project_role_assertion` `true`.

### Substitution in redirect URIs

In `sso.app_registrations[].redirect_uris[]` **only**, a string may contain `${slug}`, `${platform_domain}` and `${expose.host}`. `$${` is a literal `${`. Nothing else is recognised.
`${platform_domain}` is supplied by the cluster env file through the validator. You never write the domain. `${expose.host}` works only when `expose.enabled` is `true`.
Use `https://${expose.host}.${platform_domain}/<callback path>`, so the registered URI always equals the exposed URL. Quote a YAML string that contains `${`.

### What to write for what the project needs

| The project needs | Write | Notes |
|---|---|---|
| A relational database | `database: {}` | PostgreSQL, small. Add `tier: medium` or `engine: mariadb` only if required. MariaDB is not usable through the bridge yet. |
| Sign-in for a browser app (public client, PKCE, no server secret) | `sso.app_registrations: [{name, app_type: public-spa, redirect_uris}]` | `redirect_uris` is required. |
| Sign-in for a server-rendered app with a server-side secret | `app_type: confidential-web`, with `redirect_uris` | The client secret is bridged for the app. See the handoff. |
| A machine client that calls your API | `app_type: api` | No `redirect_uris`. |
| Project-specific roles | `sso.roles: [editor, reader]` and optionally `default_role` | This makes the role set **exactly** this list and **removes** `admin`, `member` and `viewer`. `plan` marks it destructive. `default_role` must be one of the roles. |
| Secrets for the app | `secrets: {}` | Required whenever `workload` is enabled. |
| Private file storage | `object_storage: {buckets: [attachments]}` | One bucket `proj-<slug>-<purpose>` per purpose. A purpose is letters and digits only (no hyphen). |
| A public static website bucket | `object_storage: {buckets: [site], website: [site]}` | `website` entries must be in `buckets`. The bucket is public and anonymous. |
| A server to run the app on | `workload: {enabled: true}` and `secrets: {}` | The platform delivers a **ready guest**. You deploy the app on it. |
| A public HTTPS address | `expose: {enabled: true, port: 8080, health_path: /healthz}` with `workload.enabled: true` | The host defaults to the slug. The app must listen on `port` and answer `health_path`. |

**Worked examples** (each validates and has an expected handoff in [`docs/examples/consumer-manifests/`](examples/consumer-manifests/README.md)):

<!-- doctest: display-only -->
```yaml
# Example: sso-spa.yml. An SPA with its own roles. org_name and auth_method are derived.
schema_version: 2
slug: example-spa
sso:
  app_registrations:
    - name: example-spa-web
      app_type: public-spa
      redirect_uris:
        - "https://${slug}.${platform_domain}/oauth/callback"
  roles:
    - owner
    - collaborator
    - key: observer
      display_name: Observer
  default_role: observer
```

<!-- doctest: display-only -->
```yaml
# Example: workload-expose.yml. A guest published at https://example-shop.<platform domain>.
# expose needs workload, and workload needs secrets. The redirect URI follows the exposed host.
schema_version: 2
slug: example-web
sso:
  app_registrations:
    - name: example-web-ui
      app_type: public-spa
      redirect_uris:
        - "https://${expose.host}.${platform_domain}/oauth/callback"
secrets: {}
workload:
  enabled: true
  tier: small
expose:
  enabled: true
  host: example-shop
  port: 8080
  tls: terminate
  health_path: /healthz
```

<!-- doctest: display-only -->
```yaml
# Example: object-storage-website.yml. Two buckets, one of them a public website.
schema_version: 2
slug: example-site
object_storage:
  buckets:
    - assets
    - docs
  website:
    - docs
```

<!-- doctest: display-only -->
```yaml
# Example: api-and-secrets.yml. An api client and a secrets block that overrides two TTLs.
# There is no workload block, so no guest exists and no credential is staged.
schema_version: 2
slug: example-api
sso:
  app_registrations:
    - name: example-api-svc
      app_type: api
      auth_method: jwt-profile
secrets:
  workload_token_ttl: 1800
  workload_token_max_ttl: 14400
```

More: `minimal`, `database-only`, `database-only-explicit`, `object-storage`, `dev-flags` and `full-acmefleet` (all six blocks) are in the examples directory.

### Limits you can hit

These are the **initial** limits. The operator can change them, so read `context.limit` in the error and do not hard-code numbers.

| Limit | Initial value |
|---|---|
| Reserved names (not a `slug`, not an `expose.host`, not a redirect host label) | `auth`, `zitadel`, `openbao`, `traefik`, `grafana`, `s3`, `mail`, `web` |
| `database.tier`, `workload.tier` | `small` or `medium` |
| `workload.count` | 1 |
| Buckets | 10 |
| `sso` app registrations | 5 |
| `sso.roles` | 20 |
| Redirect URIs per app | 5 |
| `secrets.workload_token_max_ttl` | 86400 seconds |
| `secrets.secret_id_ttl` | 604800 seconds |
| `sso.app_registrations[].dev_mode: true`, `sso.login_policy.allow_register: true` | **Denied** outside a `dev` environment. A flag set to `false` is not denied. |
| `expose.host`, redirect hosts | Must be unique across all projects. |
<!-- /skill -->

---

## Step 2 — Validate

Run it after every edit. It is offline and changes nothing. It reports **every** error in one run.

What runs today (slices S1 to S3) checks structure, derived values, substitution, the cross-field rules and the policy of the manifest reference:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py --check docs/examples/consumer-manifests/sso-spa.yml --platform-domain platform.example.test --format json
```

The full command, with the cluster env file for the platform domain and the environment, is below. It is `display-only` until slices S2 and S3 land:

<!-- doctest: display-only -->
```bash
<validator> --check infra/projects/<slug>/consumer-manifest.yml --format json --cluster-env-file <cluster-env-file>
```

With `--format json` stdout is exactly one JSON document:

<!-- doctest: display-only -->
```json
{ "result_schema_version": 1, "valid": false, "manifest_schema_version": 2, "environment": "prod",
  "errors": [ { "code": "expose_requires_workload", "severity": "error", "path": "/expose/enabled",
                "message": "expose.enabled is true but no workload is enabled to receive the traffic.",
                "hint": "set workload.enabled: true or expose.enabled: false" } ],
  "warnings": [] }
```

`valid: true` adds `effective`, the manifest with every default, derivation and substitution applied. That is what apply reads. `path` is an RFC 6901 JSON pointer into your manifest. Output is byte-identical for identical input.

<!-- skill:validation-errors -->
| Validator exit | Meaning | What you do |
|---|---|---|
| 0 | Valid. Warnings may exist. | Go on. Read the warnings. |
| 1 | At least one structure or rule error. | Fix each error from `code`, `path` and `context`, then validate again. |
| 2 | The validation could not run: file unreadable, bad arguments, policy missing or invalid. | Check the path and arguments. If `policy_unavailable`, stop and tell the user. |
| 3 | Denied by policy: every error is a policy error. | You cannot fix this by retrying. Remove the denied item, or stop and ask the user. |

Fix all the errors of one run before validating again, and do not guess when `context` names the value. Stop and report if the same error stays after three honest fixes.

### Error codes and how to fix each

Match on `code`. `Fix` is what to do. Severity is `error` unless stated.

| Code | Meaning | Fix |
|---|---|---|
| `file_unreadable` | The manifest file cannot be read. | Check the manifest path you passed. |
| `usage_error` | Bad command-line arguments. | Re-read the command above. |
| `yaml_syntax` | The YAML does not parse. `context.line` and `context.column` locate it. | Fix indentation or quoting. Quote any string that contains `${`. |
| `not_a_mapping` | The top level is not a mapping of keys. | Start with `schema_version:` and `slug:` as keys. |
| `duplicate_key` | A key appears twice in one mapping. `context.first` points to the first. | Remove one of them. |
| `schema_version_missing` | Warning. No `schema_version`. | Add `schema_version: 2`. |
| `schema_version_unsupported` | The version is not supported. `context.supported` lists the supported ones. | Use one of them. |
| `unknown_key` | A key that is not in the schema. `path` is that key and `context.allowed` lists the allowed ones. | Remove it, or fix the spelling. |
| `required_missing` | A required key is absent. `context.key` names it. | Add it. |
| `type_mismatch` | Wrong type, for example `"3600"` where an integer is needed. `context.expected` gives the type. | Use the expected type. |
| `enum_violation` | The value is not allowed. `context.allowed` lists the values. | Use one of them. |
| `pattern_violation` | The value does not match its pattern. `context.pattern` gives it. | Use only the allowed characters: slug and names are lowercase letters, digits and single hyphens; a bucket purpose has no hyphen. |
| `range_violation` | A number is out of range. `context.limit` gives the bound. | Use a value within it. |
| `length_violation` | A string or list is too short or too long. `context.limit` gives the bound. | Fix the length. |
| `duplicate_value` | A list has a repeated entry (role keys, app names, bucket purposes, website entries). | Remove the repeat. |
| `derived_value_mismatch` | A derivable field differs from its derived value. `context.expected` gives it. | Remove the field, or set it to `context.expected`. For `secrets.path` use `secret/data/<slug>`. |
| `undefined_variable` | A `${…}` name is not defined. `context.variable` names it. | Use only `slug`, `platform_domain`, `expose.host`. `expose.host` needs `expose.enabled: true`. If `platform_domain` is undefined, tell the operator the cluster env file lacks `PLATFORM_DOMAIN`. |
| `substitution_not_allowed` | `${` appears outside `redirect_uris`, or the manifest is `schema_version: 1`. | Remove it, write `$${` for a literal, or set `schema_version: 2`. |
| `expose_requires_workload` | `expose.enabled` is true and no workload is enabled. | Set `workload.enabled: true`, or `expose.enabled: false`. |
| `workload_requires_secrets` | `workload.enabled` is true and there is no `secrets` block. | Add `secrets: {}`. |
| `default_role_not_in_roles` | `default_role` is not one of `sso.roles`. `context.allowed` lists them. | Add the role to `roles`, or choose one of them. `false` is allowed. |
| `redirect_uris_required` | A `public-spa` or `confidential-web` app has no redirect URI. | Add at least one `https` redirect URI. |
| `redirect_uris_not_applicable` | An `api` app has `redirect_uris`. | Remove them. |
| `redirect_uri_invalid` | A redirect URI is not an absolute `https` URL, or has a fragment, userinfo or a wildcard. `context.resolved` gives the substituted value. | Use `https://host/path` with none of those. |
| `redirect_uri_insecure_scheme` | A redirect URI uses `http`. | Use `https`. `http` needs `dev_mode: true` **and** a `dev` environment, which you cannot choose. |
| `auth_method_mismatch` | `auth_method` does not match `app_type`. `context.expected` gives it. | Remove `auth_method`, or use the expected value. |
| `token_ttl_order` | `workload_token_ttl` is greater than `workload_token_max_ttl`, after defaults. | Lower the first or raise the second (within the limit). |
| `website_not_in_buckets` | A `website` entry is not in `buckets`. | Add it to `buckets`. |
| `bucket_name_too_long` | `proj-<slug>-<purpose>` is longer than 63 characters. | Shorten the purpose. |
| `roles_not_asserted` | Warning. `project_role_assertion: false` while roles are declared. The roles never reach a token. | Set `project_role_assertion: true`, or drop the role fields. |
| `reserved_name` | A `slug`, `expose.host` or redirect host label is reserved. `context.reserved` lists the names. | Choose another name. Exit 3. |
| `host_collision` | Another project owns this `expose.host`. `context.conflicts_with` names it. | Choose another host, or remove `host` to use the slug. Exit 3. |
| `redirect_host_collision` | A redirect host belongs to another project. | Use a host that belongs to this project. Exit 3. |
| `quota_exceeded` | A limit is exceeded. `context.limit`, `context.actual`, `context.quota` say which. | Reduce to the limit, or ask the operator to raise the quota. Exit 3. |
| `dev_flag_denied` | `dev_mode` or `allow_register` is true in an environment that denies it. | Remove the flag and tell the user. Do not look for a workaround. Exit 3. |
| `policy_unavailable` | The policy file is missing or invalid, or the environment is unknown. | Stop. The operator must fix it. Exit 2. |
| `slug_not_registered` | Reserved for apply: the slug is not in the registry. | Run `register` (Step 3). |
| `missing_platform_service` | Reserved for apply: a platform service is not installed. | Stop and report. See [Dependencies fail closed](#dependencies-fail-closed). |
<!-- /skill -->

**Loop example.** `expose-without-workload.invalid.yml` is `schema_version: 2`, `slug: example-noworkload`, `expose: {enabled: true}`. The validator returns one error, `expose_requires_workload` at `/expose/enabled`.
Add `secrets: {}` and `workload: {enabled: true}` (the guide's `workload-expose` example), validate again, and it is valid. Three independent mistakes give three errors in one run, so fix all three before you validate again.

---

## Step 3 — Register the slug, plan, apply

**Local mode** (`registration_mode: local` in the result, the default): you do not register anything. Apply records the slug in the
clone itself (a VLAN above every one in the registry and on the cluster, the host-index rows, the `_TEMPLATE/` copy) and adds the
host-index rows a new `database` or workload needs. `apply --install-missing` also installs the platform services the manifest
needs, in order, and lists them in `installs`. Go straight to plan and apply below. `vlan_in_use` (exit 2) means the VLAN this clone
would use already holds another project's guests: stop and report it, because the clone's registry is behind the cluster.

**GitLab mode** (`registration_mode: gitlab`): apply needs a registered slug (a VLAN assigned to it). If `plan` or `apply` exits 7 with `slug_not_registered`, register the slug. The host-index rows for the database guest and the workload guest are derived from the `database` and `workload` blocks. Registering with the manifest the project will need adds them in one step. If you add a `database` or a `workload` later, `apply` exits 7 with `ledger_rows_missing`; run `register --wait` again and it opens a small `ledger/<slug>` merge request that holds only the missing rows and the manifest. After the merge, apply again:

<!-- doctest: display-only -->
```bash
<launcher> register --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --wait 1800
```

It opens one merge request, waits for the merge, and brings the checkout current (the manifest you wrote is replaced by the merged, identical one; any other local change makes it stop with `checkout_not_current`). If another registration takes the same VLAN id first, `register` picks the next id and updates its request, which costs a second pipeline; when `--wait` ends first you get exit 10 `registration_pending`, and running the same command again is the fix. The `registry:gate` job is required. A scheduled job on `main` (`registry:merge`) merges a request that passed the gate; it exists only when the operator has set up the schedule and the merge token. **Without it a human merges the request**: exit 10 with `registration_pending` is then the expected result, and the remedy is to ask the operator to merge it. Exit 3 means the request was denied (`registration_denied`, for example the daily limit). Exit 10 means it is not merged yet or the checkout is behind: follow the command in the error.

Then plan (read-only, shows what apply would do), and apply:

<!-- doctest: display-only -->
```bash
<launcher> plan  --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --format json
<launcher> apply --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --format json --install-missing
```
Leave out `--install-missing` in GitLab mode: apply refuses it there (exit 2, `usage_error`). In local mode, `plan` also shows
`local.registration` (`would_register`, `vlan_id`) and `local.installs` (what apply would install, in order).

Read the `changes` of `plan`. `destructive: true` marks the two removals: unlisted `sso.roles`, and `expose.enabled: false`. Apply **converges up** and never deletes anything else. Removing a block, a bucket purpose or an app from the manifest leaves it in place.
Apply is idempotent: run it again after an edit or a failure and it completes the rest.

<!-- skill:apply-exits -->
### Exit codes of `register`, `plan` and `apply`

The JSON result has `exit_code`, `outcome`, `errors` and, when the handoff was written, `handoff.path`. Match on `outcome` or the code.

| Exit | `outcome` | Meaning | What you do |
|---|---|---|---|
| 0 | `succeeded` | Every block is `created`, `reused` or `pending`. | Read the handoff (Step 4). `pending` is normal for `expose` until your app answers. |
| 1 | `invalid_manifest` | Validation errors. | Go back to Step 2. |
| 2 | `cannot_run` | Missing or invalid cluster env file, `platform_domain_missing`, `platform_index_mismatch` (the installed platform's shared-services subnet is not `10.<N>.20.0/24` for the cluster env file's `PLATFORM_INDEX`: set the index the platform was installed with; changing it is a reinstall), `slug_path_mismatch`, `policy_unavailable`. Local mode: `vlan_in_use` (the clone's registry is behind the cluster), `registry_unreadable` (the clone's `projects.yaml` or `host-indices.yaml` is not valid YAML or has the wrong shape; nothing was changed), `workstation_route_missing` (the workstation does not reach the platform network), `workstation_route_unreachable` (`PLATFORM_ROUTE_MODE=external`: the platform's first guest does not answer through the VPN or router that routes `10.<N>.0.0/16`; tell the user, with `remedy.description`), `workstation_route_not_applied` (NetworkManager took the route but did not apply it within 30 s; the remedy lists read-only diagnosis commands, then apply again), `workstation_dns_missing` (the platform answers through its ingress, but the workstation does not resolve its domain), `workstation_collections_missing` (an Ansible collection is missing or too old in the platform's venv; give the user `remedy.command`, do not install it yourself), `workstation_dns_not_routed` (`PLATFORM_DNS_MODE=external`: the public DNS answers the platform domain on this workstation; tell the user, with `remedy.description`: route it to the platform DNS through the VPN or router, per domain), `workstation_dns_unresolved` (`PLATFORM_DNS_MODE=external`: `auth.<domain>` does not resolve to the platform's ingress `10.<N>.20.12` through the workstation's normal resolver; tell the user, with `remedy.description`: route the platform domain to the platform DNS through your VPN or router). | Fix the argument or tell the operator. For `workstation_route_missing` and `workstation_dns_missing` give the user the `remedy.command` (it needs sudo, once; for the route it is the one-time workstation setup, once per workstation). Do not retry blindly. |
| 3 | `policy_denied` | Only policy errors, or `register` was denied. | Remove the denied item, or ask the user. |
| 4 | `missing_platform_service` | A platform service is not installed. Nothing changed. | Local mode: run the same apply with `--install-missing`. GitLab mode: stop, give the operator the install command of each missing service. |
| 5 | `run_failed` | A step failed part-way. Earlier steps stay. `context.reason: host_unreachable` means a guest could not be reached over SSH; `install_failed` or `install_timeout` (with `context.service`) means a platform install of `--install-missing` failed; `ssh_agent_refused` means the SSH agent refused to sign during that install (it was locked, or asked for a confirmation that nobody gave): tell the user `remedy.description`, to unlock or approve the agent for the whole run, then run the same command. | If the error has `retryable: true`, run the same command again, up to three times. Otherwise stop and report the code and `context.step` (or `context.reason`). |
| 6 | `lock_held` | Another apply holds the lock. | Wait and run the same command again. A second apply for the same slug fails at once. |
| 7 | `slug_not_registered` | The slug is not registered, or (`errors[0].code: ledger_rows_missing`) it is registered but the manifest needs host-index rows (a `database` or a workload) that the ledger lacks. | Run `register --wait` (for missing rows it opens a ledger merge request), then the command again. |
| 8 | `platform_service_unreachable` | A service is installed but silent (for example OpenBao is sealed). `retryable: true`. `platform_service_unadoptable`: a service of an earlier release fails its health check, so apply does not adopt it and never reinstalls it; tell the operator (the remedy's command reinstalls it knowingly). `platform_index_unverified`: the Proxmox API did not answer the platform index check; nothing was changed. | Wait a minute and retry. If it stays, report it to the operator. |
| 9 | `internal_error` | No readable result. | Stop and report. Do not trust the handoff. |
| 10 | `registration_pending` | `register --wait` ended before the merge, or the checkout is behind. | Run the command in the error, then `register` again. |

### Dependencies fail closed

Apply checks, before it changes anything, that every platform service your blocks need is installed (the platform foundation, OpenBao, Traefik, ZITADEL, Garage as needed). If one is not, apply **stops with exit 4**,
changes nothing, and gives one error `missing_platform_service` per missing service in install order. Each error has `context.service`, `context.required_by` (the block), and `remedy.command`: the exact install command.
**Local mode:** run the same apply with `--install-missing`. It installs every missing service in the proven order (also DNS and PKI when the manifest has `expose` or `sso`), under the apply lock and with a time limit per install, and lists each one in `installs`. If an install fails (exit 5, `install_failed`), run the same command again: installed services are skipped. Never run a per-service command from an error yourself.

**GitLab mode:** you do not install platform services. Installing needs operator credentials that you must not hold. Give the user the list of commands, in order, and wait. After the operator has run them, run apply again.
Things a service installs for itself (the project's database guest, its network slice, ZITADEL's backing database) are never an error. A service that is installed but not answering is exit 8, not 4.
<!-- /skill -->

---

### When the credential expires

The sidecar logs an authentication failure and writes no `secrets.env`, and your app never becomes healthy. Do not touch the files under
`/etc/openbao-workload/<slug>/` or `$HOME/.openbao-workload/`. Run:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_apply.py refresh-credential \
  --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env cluster.dev.env --format json
```

Exit 0: a new credential is staged and the sidecar restarted. Exit 5 with `credential_refresh_unavailable`: stop and report to the operator.

## Read the handoff

After apply, `infra/projects/<slug>/consumer-handoff.yml` says what was installed and how to use it. It holds **paths and names, never secret values**. It is written even when apply exits 4, 5 or 8, and is not touched on exit 1, 2, 3, 6 or 7.
Do not edit it. To refresh it, run `apply` (or `status --update-handoff` for the `expose` section).

**Reading rules.**
1. Read `schema_version` first. If it is higher than the version your reader supports (`1`), stop and say so.
2. Ignore keys you do not know. Do not rely on key order, comments, or the text of `message`, `text`, `description`.
3. Use only these four section statuses: `created`, `reused`, `pending`, `failed`. `pending` means the platform part is done and the app must act. `failed` has an `error` with `retryable` and `remedy`.
4. Compare `manifest.sha256` with the SHA-256 of the manifest. If they differ, the file is stale: run apply again.
5. Treat an unknown error `code` or note `id` as generic. Decide from `retryable` and `remedy.kind` (`retry`, `install`, `operator`, `none`).

A reader that follows these rules (a test extracts and runs it):

<!-- doctest: offline -->
```python
import hashlib
import yaml

MAX_SUPPORTED_VERSION = 1
SECTION_ORDER = ["database", "sso", "secrets", "object_storage", "workload", "expose"]


class HandoffError(Exception):
    """The file cannot be read safely. Stop and report the message."""


def load_handoff(path):
    """Read schema_version first. Ignore keys you do not know."""
    with open(path, encoding="utf-8") as handle:
        doc = yaml.safe_load(handle)
    version = doc.get("schema_version") if isinstance(doc, dict) else None
    if not isinstance(version, int) or isinstance(version, bool):
        raise HandoffError("the handoff has no integer schema_version")
    if version > MAX_SUPPORTED_VERSION:
        raise HandoffError(f"handoff schema_version {version} is newer than this guide supports "
                           f"({MAX_SUPPORTED_VERSION}); stop and report it")
    return doc


def is_stale(doc, manifest_path):
    """True when the manifest changed after the handoff was written: apply again."""
    with open(manifest_path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest() != doc["manifest"]["sha256"]


def next_step(error):
    """Decide from retryable and remedy.kind only. Never from the code or the message."""
    remedy = error.get("remedy") or {}
    kind = remedy.get("kind")
    if kind == "install":
        return ("report_to_operator", remedy.get("command"))   # a platform service is missing
    if kind == "operator":
        return ("report_to_operator", None)
    if error.get("retryable") and kind == "retry":
        return ("retry", remedy.get("command"))
    return ("stop_and_report", remedy.get("command"))


def problems(doc):
    """[(section, error)] for every failed section, in the canonical order, plus run-level errors."""
    found = [("result", e) for e in doc["result"].get("errors", [])]
    services = doc.get("services") or {}
    for name in SECTION_ORDER:
        section = services.get(name)
        if section and section.get("status") == "failed":
            found.append((name, section["error"]))
    return found


def app_environment(doc):
    """(secret_refs, public_env): what to wire into the app. Values of secrets are never in the file."""
    services = doc.get("services") or {}
    secret_refs = (services.get("secrets") or {}).get("app_secret_refs") or []
    public_env = {}
    for name in SECTION_ORDER:
        for item in (services.get(name) or {}).get("public_env") or []:
            public_env[item["env"]] = item["value"]
    return secret_refs, public_env
```

<!-- skill:handoff -->
### Where to find what

| You need | Read |
|---|---|
| Did the run work? | `result.status` (`succeeded`, `partial`, `failed`), `result.exit_code`, `result.errors`. |
| Which block failed and why | `services.<block>.status` and `services.<block>.error`. A block never tried is `failed` with code `not_attempted` and `context.blocked_by`. |
| Every secret the app may read | `services.secrets.app_secret_refs[]`: each has `path`, `field`, `env` (suggested variable name), `state`. **These are the only secrets the app can read.** |
| Non-secret configuration with variable names | `services.sso.public_env[]`, `services.object_storage.public_env[]`: `env` and `value`. |
| Database host and port | `services.database.endpoint` (internal). The URL with the password is a secret: it is the `DATABASE_URL` reference in `app_secret_refs`. |
| Sign-in | `services.sso.issuer`, `discovery_url` (read `jwks_uri` from it), `org.scope`, `project.id`, `applications[].client_id`, `applications[].redirect_uris`, `token.scopes`, `token.roles_claim`. |
| Object storage | `services.object_storage.endpoints.edge` and `.internal`, `region` (`garage`), `addressing` (`path`), `buckets[].name`. Use **path-style** addressing. |
| Where to deploy | `services.workload.address`, `access.ssh.host` and `.user`, `ready`, `ready_checks`, `stack_dir`. |
| What the app must meet | `services.expose.url`, `backend.port`, `backend.health_path`, `backend.tls`. |
| The CA bundle | `platform.pki.ca_bundle.guest_path` (null when no platform CA is published), `platform.pki.trust_mode`. |
| Notes | `services.<block>.notes[]`: match on `id`. |

A section that is `pending` is not an error. `expose` is `pending` until your app answers on `backend.port` at `backend.health_path`.

### Build the app's environment from the handoff

For every entry of `app_secret_refs` the platform's sidecar renders one line `<env>=<value>` into a file on the guest. You do not call OpenBao and never need a token. Add the `public_env` values yourself.
A secret reference with `state: absent` or `not_verified` was not confirmed present: check the run for a warning before you start the app.

Typical names: `DATABASE_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `OIDC_CLIENT_SECRET` (secrets); `AWS_ENDPOINT_URL_S3`, `AWS_REGION`, `OIDC_ISSUER` (public). They are suggestions, and the handoff is the source.
<!-- /skill -->

## The first credential (secret zero)

You never fetch the first credential. Apply puts it where the platform's sidecar needs it: two files on the ready guest, at `services.secrets.credential.role_id_file` and `.secret_id_file` (directory mode 0700, files mode 0600, owner root).
**The app never reads these files.** The OpenBao agent sidecar, which the platform runs on the guest, logs in with them and renders `app_secret_refs` into the environment file.

- Check that it works: `services.workload.ready_checks` has `credential_staged` and `agent_rendered` passed, and the rendered file exists on the guest and is not empty.
- The `secret_id` is valid for `credential.secret_id.ttl_seconds` and expires at `expires_at`. After that, and once the sidecar's token has reached its maximum, the sidecar cannot log in. The symptom (`credential.on_expiry.symptom`): an authentication error in the sidecar log, **no rendered file**, and the app never becomes healthy.
- **To refresh, with no human and no admin token:** run the apply entry point's `refresh-credential` action. The handoff's `credential.refresh.command` names it, with `<apply-command>` standing for `<launcher>`:

<!-- doctest: display-only -->
```bash
<launcher> refresh-credential --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file>
```

  It exits 5 with `credential_refresh_unavailable` when the refresh identity is absent or denied. Then report it: only the operator can fix it. Run it **before** `expires_at` for a long-running app.
- Under the first release the agent runs as the operator's own OS user. The gates in this guide are guard rails, not a sandbox, so follow the rules at the top even though nothing stops you from reading more.

## Where the platform stops and you start

<!-- skill:boundary -->
| The platform delivers (apply, then deploy) | You do |
|---|---|
| A reachable Debian guest on the project VLAN, with Docker CE and the Compose plugin. | Write the app, its `Dockerfile` and **its own Compose file**. The manifest never describes the app. |
| `deploy` copies your project to the guest and starts it with Docker Compose, adding the platform's values in an override file (table below). | Run `deploy` from your repository. Commit what the guest needs; ignored files (`.env`) stay on your workstation. |
| The credential files and the sidecar, which renders `secrets.env`. `deploy` passes it as `env_file` and mounts it at `/run/pudding/secrets.env`. | Read your secrets from the environment. **Wait for `/run/pudding/secrets.env` to exist** before you start (it is created by a separate Compose project). Never read the credential files. |
| The platform CA, mounted at `/etc/pudding/ca.pem` with `SSL_CERT_FILE` pointing at it, when one is published. | Trust the platform CA only through `SSL_CERT_FILE` (or your runtime's equivalent). |
| The Traefik route to `<workload address>:<expose.port>`, and the TLS on the edge. | Listen on `0.0.0.0:<backend.port>`, publish `"<port>:<port>"` on your service, and answer `backend.health_path` with 200. |
| The bridged secret paths. | Use only what `app_secret_refs` lists. |
| The OIDC application and its roles. | Request `openid` and, for the project roles in the token, `urn:zitadel:iam:org:projects:roles` (the roles arrive in the claim whose name ends in `:roles`; verified with a browser user on the live L1 run). Register nothing else. Make the callback path equal the path in `redirect_uris`. |

### Deploy your app

<!-- doctest: display-only -->
```bash
<launcher> deploy --manifest <manifest> --cluster-env <cluster-env-file> --compose <your compose file> --format json
```

Run it after apply exited 0, and again after every change to the app. It needs a ready `workload` in the handoff and the handoff of
the current manifest (else `handoff_stale`: run apply first). It changes only your workload guest.

- **Which service:** the only one that publishes `expose.port`, or `--service <name>`. Without `expose`, the only service.
- **What is copied:** the directory of the Compose file (`--context <dir>` for another one). In a git work tree only the files git
  tracks or that are untracked and not ignored; outside git it refuses unless you pass `--no-git`. At most 200 MB (`--max-context-mb`).
- **On the guest:** the files go to `<stack_dir>/src` and Compose runs as project `<slug>-app` with
  `up -d --build --remove-orphans`. If the start fails, the previous copy is put back and started again.
- **Then:** with `expose`, it waits up to 300 s (`--health-timeout`) for `backend.health_path` through the platform ingress, and updates
  the handoff (`expose` becomes `created`). A second deploy with nothing changed exits 0.

The override `compose.pudding.yaml` sets these on your service, **except a key your service already sets**: your file wins.

| Key | Value |
|---|---|
| `env_file` | `/opt/compose/<slug>-openbao-agent/rendered/secrets.env` (with `secrets`): one `NAME=value` line per entry of `app_secret_refs`. |
| `environment` | Every `public_env` of `sso` and `object_storage`; `OIDC_CLIENT_ID` and `OIDC_REDIRECT_URI` when there is exactly one application; `S3_BUCKET_<PURPOSE>` per bucket (upper case) and `S3_BUCKET` when there is one bucket; `SSL_CERT_FILE=/etc/pudding/ca.pem` when a CA is published; `PUDDING_SECRETS_FILE=/run/pudding/secrets.env` with `secrets`. |
| `volumes` | The CA at `/etc/pudding/ca.pem` and the rendered file at `/run/pudding/secrets.env`, both read-only. |
| `dns` | `platform.dns.resolver.host`, so the app resolves `auth.<domain>` and `s3.<domain>`. |

The result is one JSON document: `exit_code`, `outcome`, `app_url`, `service`, `files` (`count`, `bytes`), `health` (`healthy`,
`unhealthy`, `unreachable`, `skipped`), `handoff.updated`, `errors`, and `commands.retry` and `commands.status`. Every command it gives
names absolute paths. No secret value is in it: output lines that name a secret variable are dropped.
<!-- /skill -->

<!-- skill:deploy-errors -->
### Exit and error codes of `deploy`

| Exit | Code | Meaning | What you do |
|---|---|---|---|
| 1 | `invalid_manifest` | The manifest does not validate. | Validate it (Step 2). |
| 2 | `handoff_missing`, `handoff_stale` | No handoff, or the manifest changed after the last apply. | Run apply, then deploy. |
| 2 | `workload_not_ready` | No ready workload guest. | Add `workload: {enabled: true}` and `secrets: {}`, apply until `workload.ready` is true. |
| 2 | `ssh_user_unknown` | The handoff gives no SSH user. | Ask the user for the account and pass `--ssh-user`. |
| 2 | `compose_invalid`, `compose_outside_context`, `compose_service_missing` | The Compose file does not parse, is outside `--context`, or no single service publishes the port (`context.candidates`). | Fix the file, or pass `--context` or `--service`. |
| 2 | `context_not_git`, `context_too_large` | The directory is not a git work tree, or is above the size limit. | Deploy from your repository (or `--no-git`); ignore build output in `.gitignore`. |
| 2 | `secrets_not_rendered` | The sidecar has not rendered `secrets.env` yet. `retryable: true`. | Wait a minute and run the same deploy. If it stays, run apply; if the credential expired, `refresh-credential`. |
| 2 | `ingress_unreachable` | Your workstation does not reach the platform ingress. | Tell the user: the workstation must reach `10.<N>.0.0/16` (the platform's block, `PLATFORM_INDEX` N) through the Proxmox host, with no VPN over that range. |
| 5 | `deploy_failed` | Copying, building or starting failed. `context.output` holds the last lines. | Fix the cause (your `Dockerfile` or Compose file), then run `commands.retry`. |
| 5 | `health_timeout` | The app never answered 200. `context.output` holds `docker compose ps` and the service's last log lines. | Fix the app: it must listen on `0.0.0.0:<port>` and answer the health path. Then deploy again. |
| 5 | `status_update_failed` | The app answers, the handoff was not updated. | Run `commands.status`. |
| 6 | `lock_held` | Another apply holds the lock. | Wait and run the same command. |

Retry a `retryable` error up to three times. Stop and report anything else that stays after three honest fixes.
<!-- /skill -->

**Without `deploy`** (another tool ships your app): the rendered file's location is not in the handoff schema. It is
`/opt/compose/<slug>-openbao-agent/rendered/secrets.env` (mode 0600, owner root, one `NAME=value` line per entry of `app_secret_refs`).
A container that runs as a non-root user cannot read it; Compose reads `env_file` on the host, so that is the way to pass it. Mount
`platform.pki.ca_bundle.guest_path` into the container for the CA, and set `dns:` to `platform.dns.resolver.host`. Copy your project to
the guest over `ssh <user>@<access.ssh.host>`, start it, then run `status --update-handoff`.

## After deploying: status and refresh

<!-- doctest: display-only -->
```bash
<launcher> status --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --format json
<launcher> status --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --format json --update-handoff
```

`status` is read-only and exits 0 whenever it produced a result. Per block it returns `converged`, `drifted`, `absent`, `pending` or `unknown` (a reader failed, with the reason). When the app answers, `expose` becomes `converged`.
`--update-handoff` rewrites only `services.expose`, `generated_at` and the run summary of the file, and refuses with `handoff_stale` if the manifest changed since the handoff was written. A second `apply` after success must exit 0 with every section `reused` and an empty `plan`.

## What is not available

- **Auto-install of platform services in GitLab mode.** A missing service is reported with its command (local mode: `--install-missing`, rule 8).
- **Pruning.** Removing something from the manifest never deletes it. Only the operator's consumer clean-slate deletes.
- **MariaDB through the bridge.** The database URL scheme is fixed to `postgresql://`. Use `postgres`.
- **A non-operator SSH user.** `access.ssh.user` can be `null`. Ask the user.
- **Other platform services as manifest blocks.** SVC-08, SVC-10, SVC-17/18 and the mail catcher are only reported under `platform`. SVC-02, 11, 13, 14, 21, 23, 28 and 32 are not released.

## Related documents (for a human reviewer)

[Manifest reference](CONSUMER-MANIFEST-REFERENCE.md) · [Handoff reference](CONSUMER-HANDOFF-REFERENCE.md) · [Apply reference](CONSUMER-APPLY-REFERENCE.md) · [Consumer journey](CONSUMER-JOURNEY.md) · [Examples](examples/consumer-manifests/README.md)
