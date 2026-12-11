# Consumer apply — command reference

| | |
|---|---|
| **Document type** | Reference (actions, arguments, exit codes, the result document, locking, registration, limits). The walkthrough is the [Consumer Journey](CONSUMER-JOURNEY.md). The agent's task guide is the [AI authoring guide](AI-MANIFEST-AUTHORING.md). |
| **Audience** | AI agents, app developers and the platform operator who run or review `apply`. |
| **Authoritative source** | `scripts/installer/consumer-apply-result.schema.json` for the `apply` result (`consumer-plan-result.schema.json` is created with `plan` and `status`). [`.kiro/specs/manifest-apply-entrypoint/requirements.md`](../.kiro/specs/manifest-apply-entrypoint/requirements.md) for everything else, until the code exists. |
| **Owner** | Platform operator (repository owner). |
| **Review trigger** | A new action, flag, exit code, error code, probe or dependency node. |

> **Unreleased (agent-skill):** the manifest may live outside the clone, for example in the app's repository ([The manifest outside the clone](#the-manifest-outside-the-clone)), and the `deploy` action ships the app's own Compose project to its workload guest ([`deploy`](#deploy)). The [Agent Skill](../skills/thepudding/SKILL.md) uses both.

> **`apply`, `plan`, `status`, `register` and `refresh-credential`, from v0.19.0.** The launcher is `scripts/installer/consumer_apply.py`.
> It is tested offline and was run on a throwaway cluster by the operator and by an AI agent (the end-to-end scenario AT-LV-15). Which live
> checks ran is in `.kiro/specs/manifest-apply-entrypoint/validation.md` section 6. The older way, running the
> [orchestrator playbook](CONSUMER-JOURNEY.md#step-5--apply-the-manifest) by hand with `-e` flags, still works; it does not hold the
> apply lock for its duration. The command:
<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_apply.py apply \
  --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env cluster.dev.env --format json
```
> `plan` and `status` run preflight and the read-only readers of `consumer_status`, never take the lock, never write
> (`applied: false`), and report a resource they cannot read as `unknown`, never as absent. `status --update-handoff` takes the lock and
> rewrites only the `expose` status of an existing, non-stale handoff (`handoff_stale`, exit 2, when the manifest changed).
> The ZITADEL organization is read with one org search (the operator's provisioning token, read from OpenBao) and each declared bucket with `garage bucket info` on an SVC-03 guest. A denied or failed read is `unknown`, never `absent`.
> `register` opens a merge request from `onboard/<slug>` through the GitLab API (`CI_API_V4_URL`, `CI_PROJECT_ID`, `GITLAB_TOKEN`) and
> never merges it. **Who may register:** any caller that holds a token able to open a merge request, up to `registration.max_per_day` of
> the policy file (default 10 per UTC day). Such a caller can use the remaining VLAN space up to that limit. The `registry:gate` CI job
> checks the merge request and is required. A scheduled job on `main` (`registry:merge`, protected `REGISTRY_MERGE_TOKEN`) merges a request
> that passes the gate again there; without that schedule a person merges registration requests. The live test AT-LV-08 passed on a throwaway project. Without `--wait`, `register` exits 10 (`registration_pending`).
> `refresh-credential` mints a new `secret_id` with the project's refresh token only (never `OPENBAO_ADMIN_TOKEN`, which the launcher
> removes from the child's environment), replaces the staged file on the guest, recreates the platform-owned sidecar and renews the
> refresh token. Apply creates that token when the `secrets` block is applied, but only if the platform-admin policy carries the two
> `refresh-*` grants: an OpenBao bootstrapped before slice S16 does not, so apply records `refresh_unavailable` and `refresh-credential`
> exits 5 with `credential_refresh_unavailable` and an operator remedy. The refresh token sits on the control node beside the AppRole
> files; under the single-user model the agent can read it.
> Limits stated plainly: the lock covers one control node only (two control nodes pointing at one cluster are not protected), and under the
> single-user model the agent runs as the operator's OS user, so it can read the cluster env file; the policy gates are guard rails against bad
> manifests, not a sandbox against the agent.

## What it is

One command surface turns an approved manifest into a provisioned project and a [handoff file](CONSUMER-HANDOFF-REFERENCE.md), with no human step.
The launcher is a thin Python wrapper around the one orchestrator playbook
[`project-consumer-bootstrap.yml`](../ansible/playbooks/project-consumer-bootstrap.yml) ([ADR-0020](../.kiro/decisions/0020-manifest-driven-consumer-onboarding-orchestrator.md)).
It holds no orchestration logic. It validates offline, takes a lock, runs the playbook with a fixed argument list, reads the result the playbook wrote, prints it,
and returns the exit code. Everything that provisions stays in the playbook and its roles.

```mermaid
---
config:
  layout: elk
---
flowchart LR
  M["manifest + cluster env"] --> V["validate offline"]
  V -->|exit 1, 2, 3| X1["stop, nothing changed"]
  V --> L["take the lock"]
  L -->|exit 6| X2["stop, nothing changed"]
  L --> R["registry check"]
  R -->|exit 7| X3["stop: run register"]
  R --> D["dependency closure and probes"]
  D -->|exit 4 or 8| X4["stop, handoff written, nothing changed"]
  D --> A["converge: onboarders, ready guest, route"]
  A --> H["write the handoff"]
  H -->|exit 0 or 5| OUT["result printed"]
```

## Local mode and GitLab mode

The cluster env key `REGISTRATION_MODE` (`local` when absent, or `gitlab`) decides how a slug is registered and whether apply may
install platform services. Every result states it as `registration_mode`. The design is in
[`.kiro/specs/consumer-local-mode/`](../.kiro/specs/consumer-local-mode/) and the ADR-0032 amendment.

| | `local` (one developer, one workstation) | `gitlab` (a team sharing the cluster) |
|---|---|---|
| A new slug | `apply` (and `register`) write the registry row, the host-index rows and the `_TEMPLATE/` copy into this clone, uncommitted. The VLAN id is above every id in the registry and every project VNet on the cluster. | `register` opens a merge request checked by `registry:gate`; apply exits 7 until it merges. |
| Missing host-index rows | `apply` adds them to the ledger. | exit 7 `ledger_rows_missing`; `register` opens a `ledger/<slug>` merge request. |
| A missing platform service | `apply --install-missing` installs it (see below); without the flag exit 4, remedy `--install-missing`. | exit 4 with the install commands; `--install-missing` is refused (exit 2). |
| A VLAN that holds another slug's guests | exit 2 `vlan_in_use` before anything is written (the clone's registry is behind the cluster). | not checked (the gate allocates against `main`). |

**`apply --install-missing`** runs under the apply lock, before the apply playbook:

1. The platform prerequisites, when `PROXMOX_API_TOKEN` is absent or the cluster has no VNet `p20`: `platform-bootstrap.yml` with
   `bootstrap_scope=all`, the PVE identity only when the token is absent (minted with `pveum` over root SSH, no admin password; a token of that id that exists on the host is rotated), and
   one `10.0.0.0/16` workstation route via the Proxmox host (added when `sudo` works without a password, or asked for in a terminal).
2. The workstation route to VLAN 20 and to the project VLAN: missing and not addable gives exit 2 `workstation_route_missing` with the
   `sudo ip route add` command to run once.
3. The local registration and the VLAN check.
4. Every missing service of the closure, plus DNS (SVC-10) and PKI (SVC-08) when the manifest declares `expose` or `sso`, and SVC-09
   for `sso`, in the proven order (prerequisites, SVC-07, SVC-10, SVC-08, SVC-09, SVC-06, SVC-03). After SVC-08, the installed
   SVC-07, SVC-09 and SVC-17/18 run again so they trust the new CA. Each command comes from the dependency graph; a dev stand-in
   flag is left out once the real service is installed (SVC-06 gets no edge stand-ins when SVC-09 is present).

Each install has a time limit (`--install-timeout`, default 2700 s); on expiry the install gets SIGTERM, never SIGKILL. A failed or
timed-out install exits 5 with `context.reason: install_failed` or `install_timeout` and `context.service`; the apply playbook does not
run, and the same command resumes (installed services are skipped by their evidence: the generated inventory in this clone, or the
API token and VNet `p20` for the prerequisites). A command that holds a placeholder (`<address>` for SVC-09 in `acc` and `prod`) is
never run: exit 4 with that command. The result lists every install in `installs` (`service`, `command`, `outcome`, `seconds`), and
`registration` gains `registered_locally` and `paths`. `plan` in local mode adds `local.registration` and `local.installs`, read-only.

## Actions

All actions take `--manifest PATH` and `--cluster-env PATH`, and nothing else is required. `--format text|json` defaults to `text`.
There is no `-e` flag, no environment override and no policy-path override on any action.

| Action | What it does | Mutates | Writes the handoff |
|---|---|---|---|
| `apply` | Validates, locks, checks the registry and dependencies, converges every declared block, registers the `expose` route, delivers a ready workload guest, writes the handoff. | yes | yes |
| `plan` | Validates, reads the current platform state, and lists what `apply` would create, update, remove or leave. Read-only. | no | no |
| `status` | Reports per block `converged`, `drifted`, `absent`, `pending` or `unknown`. Read-only. Exits 0 whenever it produced a result. | no | no, except `--update-handoff` |
| `register` | Registers a new slug: opens a merge request with the registry row, the derived host-index rows, the manifest and the `_TEMPLATE/` copy. Does not call Terraform, Proxmox, OpenBao or ZITADEL. | the checkout, after the merge | no |
| `refresh-credential` | Mints a new `secret_id` for the workload AppRole with a narrow refresh identity, and re-stages it. Does not read the admin token. | yes | rewrites three fields |
| `deploy` | Copies the app's own Compose project to the ready workload guest, adds the platform's values in an override, starts it, waits for the health path and updates `expose`. See [`deploy`](#deploy). | the workload guest | `expose` only |

<!-- doctest: display-only -->
```bash
# <launcher> is: ~/venv/devinfra/bin/python scripts/installer/consumer_apply.py
<launcher> plan   --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --format json
<launcher> apply  --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --format json [--lock-timeout 900] \
                  [--install-missing [--install-timeout 2700]]   # --install-missing: local mode only
<launcher> status --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --format json [--update-handoff]
<launcher> register --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> [--wait 1800]
<launcher> refresh-credential --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file>
<launcher> deploy --manifest <manifest> --cluster-env <cluster-env-file> --compose <compose file> --format json
```

### The manifest outside the clone

Inside the clone the manifest must be at `infra/projects/<slug>/consumer-manifest.yml`; a directory name that differs from `slug` stops with `slug_path_mismatch` (exit 2). **Outside the clone** (an app repository, for example `thepudding/consumer-manifest.yml`) any directory works. The clone stays the owner of the registry, the Terraform roots and the state.

| Action | With a manifest outside the clone |
|---|---|
| `apply` | After validation and under the lock, writes the manifest into the clone at `infra/projects/<slug>/consumer-manifest.yml` (after a local registration, which needs that directory absent), runs on that copy, and writes the handoff in the clone **and** as `consumer-handoff.yml` beside the manifest. If the clone's copy was changed after the last apply (it differs from the manifest and from the handoff's `manifest.sha256`) it stops with `manifest_source_conflict` (exit 2) and writes nothing. In GitLab mode an unregistered slug is exit 7 before the copy is written. |
| `plan`, `status`, `refresh-credential` | Run the playbook on a private snapshot under `.apply-state/manifests/` (removed after the run) and never touch the clone's copy. `status --update-handoff` compares the handoff with the manifest you passed and copies the updated handoff beside it. |
| `register` | Reads the manifest you passed (GitLab mode: commits its content as `infra/projects/<slug>/consumer-manifest.yml`). |

Relative `--manifest` and `--cluster-env` resolve against the working directory when the file is there, else against the clone, so existing command lines keep working. For a manifest outside the clone, every command in a result names the launcher, the manifest and the cluster env file by absolute paths (the home directory as `~`), so it runs from any directory; those paths may hold only letters, digits and `_ . / -` (`manifest_path_unsupported`, exit 2).

### What is derived, so no `-e` flag is needed

| Today you pass | Derived from |
|---|---|
| `-e project_slug=<slug>` | the manifest `slug` |
| `-e cluster_env_file=<file>` | `--cluster-env`, resolved to an absolute path once |
| `-e consumer_manifest_path=<path>` | `--manifest` |
| `-e consumer_platform_domain=<domain>` | `PLATFORM_DOMAIN` in the cluster env file. Absent or invalid is `platform_domain_missing` or `platform_domain_invalid` (exit 2). The placeholder domain is never used. |
| `-e hello_workload_platform_domain=<domain>` | not needed: apply registers the route and already has the domain |
| the environment | `PLATFORM_ENVIRONMENT` in the cluster env file, default `prod`. No command-line override. |
| `-e clean_slate=…` | never. The launcher always passes `clean_slate=false`. |

Apply reads the **effective manifest** (defaults, derivations, substitutions applied once by the validator), not the raw file.

---

## Exit codes

Codes 0 to 3 keep the meaning they have in the validator. The `outcome` string is the stable machine name. The table is read by a test.

| Exit | `outcome` | Meaning | Mutation | Handoff written | Actions |
|---|---|---|---|---|---|
| 0 | `succeeded` | Every declared block is `created`, `reused` or `pending`. A `pending` section does not fail a run. | possibly | yes (`apply`) | all, `deploy` |
| 1 | `invalid_manifest` | At least one non-policy validation error. | no | no | all |
| 2 | `cannot_run` | The run could not start: unreadable manifest, bad arguments, cluster env file missing or invalid, `platform_domain_missing`, `slug_path_mismatch`, `manifest_source_conflict`, `manifest_path_unsupported`, `policy_unavailable`, an unknown environment name. Local mode: `vlan_in_use`, `workstation_route_missing`. `deploy`: its preconditions (see [`deploy`](#deploy)). | no | no | all, `deploy` |
| 3 | `policy_denied` | Every validation error is policy-class, or a `register` request is denied by the registration gate. | no | no | all |
| 4 | `missing_platform_service` | A platform service in the closure is not installed. | no | **yes** | `apply`, `plan` |
| 5 | `run_failed` | A step failed after mutation could have started. `result.status` is `partial` or `failed`. A host lost over SSH ends the play without its rescue: then there is no new handoff and the error carries `context.reason: host_unreachable`. A failed `--install-missing` install: `context.reason: install_failed` or `install_timeout`. | possibly | **yes** | `apply`, `refresh-credential`, `deploy` |
| 6 | `lock_held` | The lock was not obtained (`lock_held` or `lock_timeout`). | no | no | `apply`, `refresh-credential`, `register`, `deploy` |
| 7 | `slug_not_registered` | The slug is absent from the registry, or `decommissioned`. | no | no | `apply`, `plan`, `status`, `refresh-credential` |
| 8 | `platform_service_unreachable` | A platform service is installed but a bounded probe failed. `retryable: true`. | no | **yes** | `apply`, `plan` |
| 9 | `internal_error` | The launcher or the playbook ended without a readable result, or the result failed its own schema. | unknown | best effort | all |
| 10 | `registration_pending` | `register --wait` ended before the merge request merged, or the checkout is not current. | no (the request exists) | no | `register` |

Exit 3 is used only when **every** error is policy-class. A mix of structure and policy errors exits 1. `status` returns 0 whenever it produced a result
(drift is data) and returns 1, 2, 3, 7 and 9 for its own failures. When the handoff was written, `result.exit_code` in the file equals the process exit code. A run that is interrupted
(SIGINT, SIGTERM) forwards the signal to the playbook, keeps the lock until the playbook has exited, and exits 5 if the playbook had passed preflight, otherwise 9.
The launcher checks in this order: 1, 2, 3, then 6, then 7, then 4, 8, then 5.

## The result

With `--format json` the launcher writes exactly one JSON document to stdout and nothing else. With `--format text` it prints one summary line per section and finding and a last line
`OUTCOME: <outcome> (exit <n>)`. Both come from the same data. The result contains no secret value, no environment variable and no file content other than the manifest.

<!-- doctest: display-only -->
```json
{ "result_schema_version": 1, "action": "apply", "slug": "example", "environment": "dev",
  "exit_code": 4, "outcome": "missing_platform_service", "mutated": false,
  "validation": { "valid": true, "errors": [], "warnings": [] },
  "closure": { "required": ["SVC-03", "SVC-07"],
               "missing": [ { "service": "SVC-03", "required_by": ["object_storage"],
                              "remedy": { "kind": "install", "command": "<install command>" } } ] },
  "result": { "status": "failed", "exit_code": 4, "counts": {"created": 0, "reused": 0, "pending": 0, "failed": 1}, "errors": [] },
  "handoff": { "path": "infra/projects/example/consumer-handoff.yml", "written": true },
  "errors": [] }
```

`result` is the run summary of the handoff verbatim, and is `null` unless `handoff.written` is true. `errors` holds run-level errors that belong to no section. Every error has
`code`, `message`, `retryable`, `remedy` and `context`, as in the [handoff error object](CONSUMER-HANDOFF-REFERENCE.md#error-object).
`plan` and `status` use the envelope in the [manifest-v2 design](../.kiro/specs/manifest-v2-contract/design.md): `changes[]` with `{block, resource, action, destructive, path}` and `orphaned[]`
for `plan`, `blocks[]` with `{block, state, detail}` for `status`.

### Error codes added by apply

| Code | Meaning |
|---|---|
| `slug_path_mismatch` | The manifest is inside the clone and its directory name differs from `slug`. |
| `manifest_source_conflict` | Exit 2. A manifest outside the clone, and the clone's copy was changed after the last apply. Merge the change or delete the clone's copy. |
| `manifest_path_unsupported` | Exit 2. A manifest outside the clone, or its cluster env file, has a path with characters a command cannot carry. |
| `platform_domain_missing`, `platform_domain_invalid` | `PLATFORM_DOMAIN` is absent or not a DNS name. |
| `lock_held`, `lock_timeout` | The lock is held by the same slug (at once), or by another slug past `--lock-timeout`. |
| `slug_not_registered` | The slug is not in the registry. The remedy is the `register` command. |
| `platform_service_unreachable` | An installed service did not answer a bounded probe. |
| `ledger_rows_missing` | Exit 7. The slug is registered but the ledger lacks host-index rows the manifest now needs. The remedy is `register`, which opens a `ledger/<slug>` merge request with only those rows and the manifest. |
| `registration_pending`, `registration_denied`, `registry_exhausted` | `register` outcomes: not merged yet, denied by the gate or the daily limit, or no VLAN left. |
| `project_root_missing` | A registered slug has no Terraform root under `infra/projects/<slug>/`. |
| `checkout_not_current` | The merge request is merged but the local checkout is behind. |
| `credential_refresh_unavailable` | The refresh identity is absent or denied. The remedy is an operator action. |
| `internal_error` | No readable result, or a result that failed its schema. |

The validation codes are in the [AI guide](AI-MANIFEST-AUTHORING.md#error-codes-and-how-to-fix-each) and the section-level codes in the
[handoff reference](CONSUMER-HANDOFF-REFERENCE.md#error-object). Codes are stable once released.

---

## Dependencies fail closed

Apply computes the **closure** of platform services the declared blocks need, before any change, and reports every missing service, not only the first.
In GitLab mode it never installs a missing platform service: a missing service gives exit 4 and the exact install command, in install order. In local mode `apply --install-missing` installs them ([Local mode and GitLab mode](#local-mode-and-gitlab-mode)).

| Class | Meaning | Exit | `retryable` |
|---|---|---|---|
| Installed evidence absent | The service was never installed: `missing_platform_service`, `remedy.kind: install`, `remedy.command` is the install command with the real `--cluster-env` path. | 4 | false |
| Evidence present, probe failed | The service is installed but did not answer (for example OpenBao sealed): `platform_service_unreachable`. | 8 | true |
| Internal dependency | Something a service installs for itself: the per-project database guest, the project network slice, ZITADEL's backing database. Resolved silently, never an error. | n/a | n/a |

The graph, the install command of each service and its environment filters are in the
[dependency-graph appendix](../.kiro/specs/manifest-apply-entrypoint/dependency-graph.md) and, once created, `scripts/installer/consumer-dependency-graph.yaml`. A test fails when the two disagree.
The services that count are the platform foundation, SVC-07 (OpenBao), SVC-09 (Traefik), SVC-06 (ZITADEL) and SVC-03 (Garage). SVC-08, SVC-10, SVC-17/18 and the mail catcher are reported
in the handoff `platform` section and never fail a run.

Every probe is bounded and read-only, with a per-attempt timeout of 30 s and 5 attempts 3 s apart, and runs only when a declared block needs the service.

| Service | Needed by | Installed evidence | Probe |
|---|---|---|---|
| Platform foundation | `database`, `workload`, `expose` | VNet `p20` | Proxmox `GET /version` |
| SVC-07 OpenBao | `database`, `secrets`, `sso`, `object_storage` | the generated SVC-07 inventory | `bao status`, unsealed |
| SVC-09 Traefik | `expose`, and `website` buckets | the generated SVC-09 inventory | SSH to the Traefik guest and TCP to port 443 |
| SVC-06 ZITADEL | `sso` | the generated SVC-06 inventory | `GET https://auth.<platform_domain>/debug/healthz`, 200. The control node must resolve the edge host. |
| SVC-03 Garage | `object_storage` | the generated SVC-03 inventory | a live read through the channel the bucket onboarder uses |

## The ready guest

When `workload.enabled` is true, apply delivers a **ready workload guest** and stops there. The app belongs to the app developer
([ADR-0031](../.kiro/decisions/0031-platform-app-boundary-ready-guest-and-handoff.md)). The manifest never describes the app.

| The platform delivers (apply) | The app developer or agent does (after apply, from the handoff) |
|---|---|
| A reachable Debian guest on the project VLAN, with the operator's SSH key | Chooses the image, Compose file, build and deploy tool |
| Docker CE and the Compose plugin | Writes and starts the app's own Compose project |
| The platform CA in the guest trust store, when a root is published | Mounts the CA bundle into the container and points the runtime at it |
| The credential directory and the two AppRole files | Never reads these files |
| An OpenBao agent sidecar that renders every app-readable secret into one file, `secrets.env` | Reads that file as `env_file`, and waits for it |
| The Traefik route to `<workload address>:<expose.port>` | Makes the app listen on that address and port, not on loopback only, and serve `expose.health_path` |
| The bridged secret paths and the handoff naming them | Builds the app environment from `app_secret_refs` and `public_env` |

The ready checks and what each proves are in the [handoff reference](CONSUMER-HANDOFF-REFERENCE.md#ready-checks). The sidecar is a separate Compose project on the guest
(`<slug>-openbao-agent`) so that the platform never needs the app image. The rendered file is
`/opt/compose/<slug>-openbao-agent/rendered/secrets.env` (seen on the live L1 run).

### `expose` at apply

Apply registers the Traefik route (the file-provider route of [ADR-0018](../.kiro/decisions/0018-traefik-cross-guest-ingress-via-file-provider-static-routes.md)) and probes it once. The `expose`
section is `pending` while the app does not answer (no response, 404, 502, 503 or 504), and a pending section never changes the exit code. When the app is up, `status` reports `converged`, and
`status --update-handoff` rewrites only `services.expose`, `generated_at` and the run summary of the existing file (it refuses with `handoff_stale` when `manifest.sha256` no longer matches).
Without that flag only the next `apply` changes the file. An explicit `expose.enabled: false` removes the route and `plan` shows it as `reconcile-remove`, `destructive: true`.

### `refresh-credential`

<!-- doctest: display-only -->
```bash
<launcher> refresh-credential --manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file>
```

It authenticates with the per-slug refresh token (policy `refresh-<slug>`, one `update` on `auth/approle/role/<slug>-workload/secret-id`, created by apply, mode 0600 beside the other credential
files), never with the admin token. It mints, replaces the guest file atomically, recreates the sidecar, renews the refresh token, and updates only `credential.secret_id.issued_at`, `expires_at`
and `generated_at`. If the token is absent or denied it exits 5 with `credential_refresh_unavailable` and an operator remedy. Apply itself mints a new `secret_id` only when the guest has no
staged file, the staged file is older than half of `secret_id_ttl`, or the action is `refresh-credential`. Otherwise the credential is `reused`.

The handoff's `services.secrets.credential.refresh.command` gives the same command as a template, `<apply-command> refresh-credential --manifest <manifest> --cluster-env <cluster-env-file>`: replace `<apply-command>` with the launcher and the two placeholders with the paths you pass to `apply`. (Handoffs written before this release name `--slug <slug>`, which the launcher never accepted; use the command above.)

## `deploy`

<!-- doctest: display-only -->
```bash
<launcher> deploy --manifest <manifest> --cluster-env <cluster-env-file> --compose <compose file> [--service <name>] \
                  [--context <dir>] [--no-git] [--max-context-mb 200] [--health-timeout 300] [--ssh-user <user>] \
                  [--ssh-option <option>] [--lock-timeout 900] --format json
```

It ships the app's **own** Compose project to the project's workload guest: the step after apply, on the platform side of
[the ready guest](#the-ready-guest) boundary. Code: `scripts/installer/consumer_deploy.py`. The result follows
`scripts/installer/consumer-deploy-result.schema.json`.

1. **Preconditions, before any change:** the manifest validates; the handoff exists and its `manifest.sha256` equals the manifest
   (else `handoff_stale`: run apply); `workload` is `created` or `reused` and `ready`; an SSH user (the handoff's, or `--ssh-user`); the
   Compose file parses and lies inside the context; one service publishes `expose.port` (or `--service`; without `expose`, the only
   service); with `secrets`, the rendered file exists and is not empty on the guest (`test -s`; deploy never reads it).
2. **The override `compose.pudding.yaml`**, from the handoff only, for that service: the rendered secrets file as `env_file`; the
   `public_env` values, `OIDC_CLIENT_ID` and `OIDC_REDIRECT_URI` (one application), `S3_BUCKET_<PURPOSE>` and `S3_BUCKET` (one bucket),
   `SSL_CERT_FILE` and `PUDDING_SECRETS_FILE`; the CA at `/etc/pudding/ca.pem` and the rendered file at `/run/pudding/secrets.env`; the
   platform resolver as `dns`. A key the app's service sets is left out, so the app's file wins. The table is in the
   [AI guide](AI-MANIFEST-AUTHORING.md#deploy-your-app).
3. **What is copied:** the context (`--context`, default the Compose file's directory). In a git work tree only tracked and untracked,
   not ignored files (`git ls-files --cached --others --exclude-standard`), so `.env` stays on the workstation; outside git only with
   `--no-git`. The handoff copy is never sent. Above `--max-context-mb`: `context_too_large`.
4. **Ship and start** under the apply lock: one tar stream over SSH into `<stack_dir>`, the new copy swapped in as `src/`, then
   `docker compose -p <slug>-app -f src/<compose> -f compose.pudding.yaml up -d --build --remove-orphans`. On failure the previous copy
   is restored and started again, and deploy exits 5 `deploy_failed` with the last output lines.
5. **Health:** with `expose`, `backend.health_path` through the platform ingress with the platform CA, every 10 s up to
   `--health-timeout`. Then the `status --update-handoff` step (`expose` becomes `created`; the handoff copy beside an outside manifest
   is updated too). A second deploy with nothing changed exits 0.

No secret value passes through deploy: the override names file paths only, and every output line that contains the name of a rendered
secret variable (`app_secret_refs[].env`) is dropped from the result.

| Code | Exit | Meaning |
|---|---|---|
| `invalid_manifest` | 1 | The manifest does not validate. |
| `handoff_missing`, `handoff_stale` | 2 | No handoff, or the manifest changed after the last apply. |
| `workload_not_ready`, `ssh_user_unknown` | 2 | No ready workload guest, or no SSH user for it. |
| `compose_invalid`, `compose_outside_context`, `compose_service_missing` | 2 | The Compose file cannot be used; `context.candidates` lists the services. |
| `context_not_git`, `context_too_large` | 2 | The context is not a git work tree (use `--no-git`), or above the size limit. |
| `secrets_not_rendered` | 2 | The sidecar has not rendered `secrets.env` yet. `retryable: true`. |
| `ingress_unreachable` | 2 | No HTTP answer from the ingress during the whole wait: the workstation does not reach `10.0.0.0/16` through the Proxmox host. |
| `deploy_failed` | 5 | Copying, building or starting failed; `context.output` has the last lines. |
| `health_timeout` | 5 | The app answered but never 200; `context.output` has `docker compose ps` and the service's last log lines. |
| `status_update_failed` | 5 | The app answers; the handoff update failed. `commands.status` repeats it. |
| `lock_held`, `lock_timeout` | 6 | Another run holds the lock. |

---

## Locking

Every mutating action holds one cluster-wide mutation lock, per control node, for its whole run. It is an advisory `flock` held by the launcher, so a crash or `kill -9` leaves no stale lock.

| Caller | Result |
|---|---|
| A second caller for the **same** slug | Exits at once with `lock_held` (exit 6). A second apply of one slug is redundant. |
| A second caller for a **different** slug | Waits up to `--lock-timeout` (default 900 s), then `lock_timeout` (exit 6). |
| `deploy` | Holds the lock for the copy, start and health wait, then releases it for the `status --update-handoff` step, which takes it again. |
| `plan`, `status`, the validator | Take no lock. They warn `apply_in_progress` when the lock is held, because the state they read may be changing. |

`lock_held` and `lock_timeout` carry `context = {holder_slug, holder_action, since}` and nothing else. The lock is taken after offline validation and before the registry is read.

**Limit: one control node.** The lock does not protect two control nodes pointed at one cluster, and there is no cross-node protection except the GitLab HTTP backend's Terraform state lock,
which applies when the CI variables are set. For OpenBao, ZITADEL, Garage and Proxmox there is none. NFS or a shared home directory for the lock directory is not supported.
Running the playbook directly (the legacy operator command) stays possible. Preflight then makes one non-blocking attempt on the same lock and fails with `lock_held`, and prints a warning that the direct run does not hold the lock.
Run the consumer clean-slate only when no apply is running.

## Registration

In local mode apply registers the slug itself ([Local mode and GitLab mode](#local-mode-and-gitlab-mode)). The rest of this section is GitLab mode.
An unregistered slug stops `apply`, `plan`, `status` and `refresh-credential` with exit 7 before any change. The remedy is `register --wait`.

1. `register` validates the manifest offline, checks the slug against the reserved list, derives the ledger rows, allocates the next VLAN id, and opens one merge request through the GitLab API (it never edits or pushes from your working tree).
2. The request contains exactly: one appended row in `infra/platform-foundation/projects.yaml`, the derived rows appended to `infra/platform-foundation/host-indices.yaml`, `infra/projects/<slug>/consumer-manifest.yml`, and a byte-for-byte copy of `infra/projects/_TEMPLATE/`.
3. A CI job merges it without a human only if **all** the gate rules hold: only those paths changed; the two registry files are append-only with exactly one registry row added; the slug is canonical, not reserved and never used before; the VLAN id is unique, greater than every existing one and at most 254; the ledger rows equal the derived rows; the manifest passes the validator with the policy (environment-gated rules are evaluated at apply instead); every `.tf` and `.hcl` file is identical to `_TEMPLATE/`; the request touches neither the policy file, the CI file, the gate's own script nor `_TEMPLATE/`; and the daily limit holds.
4. With `--wait`, `register` then brings the local checkout current with `git fetch` and `git merge --ff-only`, only while holding the lock and only if the working tree is clean. Otherwise it exits 10 with `checkout_not_current` and the command to run.

**Who may register.** Any caller that holds a token able to open a merge request. The policy of who may register is exactly that token's distribution plus the gate. A caller that holds the token can use the
whole remaining VLAN space (100 to 254, never reused) up to the daily limit `registration.max_per_day` in the policy file (initial value 10). There is no per-requester limit and no approval step. A slug that is registered and never applied keeps its VLAN id; `status`
reports `applied: false` for it. The bot credential that merges is a protected CI variable and is never on the control node.

## Idempotency, partial failure and reset

- Applying an unchanged effective manifest to an unchanged platform reports every section `reused`, mints no new `secret_id`, and `plan` afterwards returns only `none`. Never repeated on a re-run: the database credential, the S3 key, and a bridged record that is already correct.
- A failing step does not roll back earlier steps. The run exits 5 with `result.status` `partial` (or `failed`), later sections are `not_attempted`, and every error names the retry command, which is the same launcher command. A retry is safe at every step.
- `plan` never runs Terraform. It decides infrastructure resources by read-only reads (create or none), and attribute-level changes where the platform service has a read path. Where there is none, the block is `unknown` with the reason. `plan` does not guess.
- There is **no destroy action**. The consumer clean-slate stays an operator command, outside the unattended path. After a clean-slate, `apply` works without `register`: the registry row, the ledger rows and the project network slice are kept.

## Trust model

The only required inputs are the manifest and the cluster env file. That file holds the OpenBao admin token and the Proxmox token. **In the first release the agent runs as the operator's own OS user on the control node, so it can read that file.**
The gates (validator, policy, lock, closure, registration gate) stop mistakes and prompt-injected manifests. **They are guard rails, not a sandbox against an agent that bypasses the launcher.**
A dedicated OS user with a `sudo` rule for exactly the launcher's actions, or a network service, would give a real boundary and are later options.
**Installing platform services** (`apply --install-missing`) is allowed only in local mode: one developer on their own workstation and cluster, who already holds the root SSH access and the tokens it uses. It runs under the apply lock, in the proven order, with a time limit per install, and lists every install in the result. It adds no boundary of its own. In GitLab mode, where a cluster is shared, apply refuses the flag and only reports the install commands for the operator.

## Known limits

- One control node per cluster (see Locking).
- A non-operator SSH deployer has no defined user or key yet. `services.workload.access.ssh.user` may be `null` with a warning. Under the first release's trust model the deployer is the operator's OS user.
- `database.engine: mariadb` is rejected for the database bridge until the URL scheme is fixed.
- The Garage admin port may not be reachable from the control node. Whether the Garage probe works from there is verified in the live check.
- Concurrent writes to OpenBao, ZITADEL and Garage for different slugs are serialised by the lock because their isolation is not verified.
