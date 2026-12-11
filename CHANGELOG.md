# Changelog

All notable changes to the Developer Services Platform are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]
## [0.21.0] — 2026-12-11
A coding agent can now build an app in its own repository and deploy it on The Pudding: the manifest lives in the app's repository,
the new `deploy` action ships the app's own Compose project to its guest with the platform's values wired in, and the Agent Skill
`skills/thepudding/` teaches an agent the whole loop. Verified live from a bare cluster with every command run from a separate app
repository (`.kiro/specs/agent-skill/validation.md`); the skill has not yet been tried by a fresh agent.
### Upgrade notes
- **The handoff's refresh command changed.** `services.secrets.credential.refresh.command` is now `<apply-command> refresh-credential
  --manifest <manifest> --cluster-env <cluster-env-file>`. A handoff written by an earlier release still names `--slug <slug>`, which
  never worked; run apply once to rewrite it, or use the new form.
- Nothing else changes for a manifest inside the clone. To move a manifest to the app's repository, pass its new path to every
  command; the first apply from there replaces the clone's copy when the clone's copy is unchanged since the last apply.
- To use the skill, copy or link `skills/thepudding/` into the agent's skills directory and export `PUDDING_HOME` and
  `PUDDING_CLUSTER_ENV`.
### Known issues
- The first apply reports `secrets` as `reused` although it created them (WS-C78).
- The consumer clean-slate cannot finish once the platform services are gone; tear projects down before the platform (WS-C81).
- The workstation reaches the platform over `10.0.0.0/16`; a VPN or other route over that range makes the platform unreachable
  (`deploy` reports `ingress_unreachable`).
- `deploy` creates no app users: an app that needs sign-in needs a user created in its organisation (the notes app's `deploy.py`
  does this for `demo`).
### Coding agents: build and deploy an app from its own repository (agent-skill, WS-C82)
- **The manifest may live outside the clone**, for example `thepudding/consumer-manifest.yml` in the app's repository. `apply` copies
  it into the clone (the clone keeps the registry, the Terraform roots and the state) and writes `consumer-handoff.yml` beside it;
  `plan`, `status` and `refresh-credential` run on a private snapshot and never touch the clone's copy. A clone copy edited after the
  last apply stops apply with `manifest_source_conflict` (exit 2). Commands in results name absolute paths for such a manifest. A
  manifest inside the clone behaves as before.
- **New action `consumer_apply.py deploy --compose <file>`**: copies the app's own Compose project to the workload guest (only files git
  tracks or does not ignore), adds the platform's values in an override (`compose.pudding.yaml`: the rendered secrets file, the public
  sign-in and bucket values, the CA, the platform DNS; the app's own file wins on every key), starts it with Docker Compose, restores
  the previous copy if the start fails, waits for the health path through the ingress, and updates the handoff. Result schema
  `scripts/installer/consumer-deploy-result.schema.json`, its own error codes, no secret value in its output.
- The notes app's `deploy.py` now uses `deploy` with `examples/notes-app/compose.yaml`; the quick start command is unchanged.
- **Agent Skill `skills/thepudding/`** in the open Agent Skills format: the loop from the app's repository (manifest, validate, plan,
  apply, handoff, Compose file, deploy, status), with reference files generated from the AI guide by `scripts/docs/skill_refs.py`. A
  test checks that every command, flag, exit code and code it names exists.
- **`AGENTS.md`** at the root for agents that work on The Pudding itself: setup, the CI's checks, how changes are made, the live-run rules.
- Fix: the AI end-to-end harness gave the agent under test the whole `examples/notes-app/` (with the finished manifest and deploy
  tool); it now gives only `app.py` and `Dockerfile`, as decision TM-10 states.
- Fix found live: with an outside manifest the playbooks got the cluster env file as an absolute path and the prerequisites failed;
  they now get it relative to the clone.
- **Fix: the handoff's refresh command.** `services.secrets.credential.refresh.command` was `<apply-command> refresh-credential --slug
  <slug>`, which the launcher never accepted (exit 2). It is now `<apply-command> refresh-credential --manifest <manifest>
  --cluster-env <cluster-env-file>`; a test runs it through the launcher's parser. The apply reference's trust model now describes
  `--install-missing` as it works (local mode only, under the lock, bounded), and its stale "spec conflict" note is gone.
- Verified live on a throwaway cluster from a bare host, every command run from a separate app repository: apply exit 0 (eight
  installs), `deploy` exit 0 (healthy; an ignored `.env` stayed on the workstation), a second deploy and a second apply changed
  nothing, `status` all `converged`, the app's database and bucket checks and a browser sign-in passed, the conflict guard refused an
  edited clone copy (`.kiro/specs/agent-skill/validation.md`). Not verified live: a fresh agent using only the skill (later), GitLab
  mode with an outside manifest, and deploy's failure paths.
## [0.20.0] — 2026-12-10
One developer on one workstation now goes from a bare Proxmox host to a running, signed-in example app with three commands: the
discovery wizard, `apply --install-missing` and the notes app's deploy tool. Local mode (the new default) registers the project in the
clone and installs the platform services the manifest needs; GitLab mode keeps the v0.19.0 team flow. Verified live on a throwaway
cluster from a bare host in a fresh clone (`.kiro/specs/quick-start-simplification/validation.md`).
### Upgrade notes
- **A cluster env file without `REGISTRATION_MODE` is now local mode.** A cluster shared by a team must set `REGISTRATION_MODE=gitlab`
  before the next apply, or apply registers projects in the clone instead of through a merge request.
- **The first local-mode apply on a file without an API token replaces the host's token of that name.** Every other clone or env file
  that used the old token must copy the new `PROXMOX_API_TOKEN` line.
- The platform prerequisites no longer need `PROXMOX_ADMIN_PASSWORD` (they use root SSH); you can remove it from cluster env files.
- The sample app moved from `tests/e2e/sample-app` to `examples/notes-app/`.
### Known issues
- The first apply reports `secrets` as `reused` although it created them (WS-C78).
- The consumer clean-slate cannot finish once the platform services are gone; tear projects down before the platform (WS-C81).
- The workstation reaches the platform over `10.0.0.0/16`; a VPN or other route over that range makes the platform unreachable.
### Local mode: one apply from a bare Proxmox host (consumer-local-mode, ADR-0032 amendment)
- New cluster env key `REGISTRATION_MODE`: `local` (default, one developer and one workstation) or `gitlab` (a team; the v0.19.0
  behaviour, unchanged).
- In local mode `apply` registers a new slug in the clone (registry row, host-index rows, `_TEMPLATE/` copy, uncommitted) with a VLAN
  above every id in the registry and every project VNet on the cluster, and adds missing host-index rows. A VLAN whose guests belong to
  another slug stops the run (`vlan_in_use`, exit 2) before anything is written. `register` does the same locally.
- `apply --install-missing` installs what the manifest needs first: the platform prerequisites (the PVE identity only without an API
  token; one `10.0.0.0/16` workstation route), then the missing services in the proven order, plus DNS and PKI for `expose` or `sso`,
  with SVC-08's re-runs. Time limit per install (`--install-timeout`, 2700 s), resume by running the same command, `installs[]` in the
  result. `plan` in local mode lists what apply would register and install.
- Verified live from a bare cluster in a fresh clone: one `apply --install-missing` for `database`, `secrets`, `workload` and `expose`
  installed six times and applied the project in 774 s; a second run installed nothing (`.kiro/specs/consumer-local-mode/validation.md`).
  The first run without an API token and `sso` and `object_storage` through it were verified later by the quick-start run below. Not
  verified live: adding the workstation route.
- **Behaviour change:** a cluster env file without `REGISTRATION_MODE` is now local mode. A team cluster sets `REGISTRATION_MODE=gitlab`.
- The AI guide allows an agent to use `--install-missing` in local mode.
### Quick start: from a bare Proxmox host to a signed-in user (quick-start-simplification)
- `cluster_env_wizard.py --discover --host <ip> --domain <domain>` reads the Proxmox instance over root SSH and writes a complete
  local-mode cluster env file without questions. It asks for the root password once only when the host does not accept your SSH key,
  installs the key with it and keeps nothing. `ADMIN_SOURCE_CIDR` is the workstation's /32. It downloads the newest Debian 12 standard
  template when the host has none (`--no-template-download` stops instead).
- The platform prerequisites need no admin password: the PVE identity is created with `pveum` over root SSH. In local mode, a file
  without an API token gets a new one. **This replaces the host's existing token of that name**, so other clones must copy it.
- The notes app moved from `tests/e2e/sample-app` to `examples/notes-app/` (slug `notes`: database, secrets, sso, object storage,
  workload, expose). `examples/notes-app/deploy.py` deploys it to its guest, waits until it answers, creates the user `demo` with role
  `editor` and updates the handoff.
- Fixes found live: the platform preflight and the throwaway guard no longer stop on a cluster env file without an API token.
- README quick start rewritten: clone, tooling, wizard, the notes manifest, `apply --install-missing`, deploy, use. Verified live from a
  bare cluster in a fresh clone: apply exit 0 in 1215 s (eight installs), deploy rc 0 in 63 s, `/db-check` and `/bucket-check` 200,
  browser sign-in as `demo` with role `editor` (`.kiro/specs/quick-start-simplification/validation.md`).

## [0.19.0] — 2026-12-08
A consumer project is now one manifest and one command. The v2 manifest contract, the apply entry point
`scripts/installer/consumer_apply.py` (`register`, `plan`, `apply`, `status`, `refresh-credential`), the machine-readable handoff file
and the registration gate let an AI agent write a manifest, apply it and deploy its app without a human. An AI agent given only the
AI guide and the manifest schema did the whole scenario on a throwaway cluster (AT-LV-15), and the registration gate passed its live
merge test on a throwaway GitLab project (AT-LV-08). Many other live rows are only partly covered and six were not run (AT-LV-03, 04,
05, 07, 14; HT-LV-PLT): see section 6 of `.kiro/specs/manifest-apply-entrypoint/validation.md` and section 7 of
`.kiro/specs/consumer-handoff-artifact/validation.md`.

### Upgrade notes
- **The validator rejects manifests it accepted before**, with or without `schema_version` (`infra/projects/dronefleet/consumer-manifest.yml` stays
  valid). Check each project manifest with `consumer_manifest.py --check` before the next apply. New error codes: `unknown_key` (inside any block),
  `duplicate_key` (any depth), `pattern_violation`, `duplicate_value`, `type_mismatch` (a float for an integer), `expose_requires_workload`,
  `redirect_uris_required`, `redirect_uris_not_applicable`, `redirect_uri_invalid`, `redirect_uri_insecure_scheme`, `auth_method_mismatch`,
  `token_ttl_order`, `derived_value_mismatch` (including `secret/<slug>` for `secrets.path`), `reserved_name`, `host_collision`,
  `redirect_host_collision`, `quota_exceeded`, `dev_flag_denied`, `policy_unavailable`; v2 only: `workload_requires_secrets` and the warning
  `roles_not_asserted`. The numeric and length rules that already existed now report `range_violation` and `length_violation`. Limits and reserved names: [manifest reference, Part C](docs/CONSUMER-MANIFEST-REFERENCE.md#part-c--policy-reserved-names-quotas-environment-gating).
- **New cluster env key `PLATFORM_ENVIRONMENT`** (`dev`, `ci`, `acc`, `prod`; absent means `prod`). A cluster that applies manifests with
  `dev_mode` or `allow_register` must set `dev`, otherwise they fail with `dev_flag_denied`.
- **Re-apply the OpenBao platform-admin policy** on an OpenBao bootstrapped before this release. The template gains two grants,
  `auth/token/roles/refresh-*` and `auth/token/create/refresh-*` (no `sudo`). Until then apply reports `refresh_unavailable` and
  `refresh-credential` exits 5 `credential_refresh_unavailable`.
- **`hello-workload-deploy.yml` no longer runs `common`, copies the credential, writes the route or probes it.** Apply does all four. Run `apply`
  (or the orchestrator playbook) before the deploy; the deploy fails with the remedy when the credential is not staged.
- **Unattended registration needs setup on the GitLab project:** a pipeline schedule on `main` and a protected, masked CI/CD variable
  `REGISTRY_MERGE_TOKEN` holding a bot token that can merge; `onboard/*` and `ledger/*` stay unprotected. Without it the required `registry:gate`
  job still checks each registration and a person merges it.
- **New git-ignored paths:** `infra/projects/*/consumer-handoff.yml` and `.apply-state/`. `jsonschema` is a declared requirement (`requirements.txt`).
- **Behaviour changes on apply:** a `confidential-web` apply writes `secret/data/<slug>/oidc/<app>`, an `object_storage` apply writes
  `secret/data/<slug>/s3`, a second apply no longer mints a new `secret_id` while the staged one is younger than half its TTL, and the consumer
  clean-slate removes the project org, its OIDC records and every OpenBao record of the slug, so the next apply creates a new org and new client ids.

### Added
- **Manifest v2** (`scripts/installer/consumer_manifest.py`, `consumer-manifest.schema.json`, `consumer-validation-result.schema.json`): every error in one
  run with a stable code and a JSON pointer, `--format json`, derived defaults, `${slug}`, `${platform_domain}` and `${expose.host}`, cross-field rules,
  and the policy file `infra/platform-foundation/consumer-policy.yaml` (exit 3 for a policy denial; `--environment`, `--policy`, `--projects-dir`,
  `--cluster-env-file`). The roles read the effective manifest.
- **The apply entry point** `consumer_apply.py`: one command with no `-e` flag, eleven exit codes (0 to 10) and one result document
  (`consumer-apply-result.schema.json`); a per-slug `flock` lock (`consumer_apply_lock.py`); the dependency closure (`consumer-dependency-graph.yaml`,
  `consumer_closure.py`) that stops before any change with `missing_platform_service` and the exact install command, or `platform_service_unreachable`.
- **`plan` and `status`** (`consumer_plan.py`, `consumer-plan-result.schema.json`): read-only, no lock, one state per block (`converged`, `drifted`, `absent`,
  `pending`, `unknown`), `orphaned` records; the ZITADEL org and the Garage buckets are read; `status --update-handoff` rewrites only the `expose` status.
- **The handoff file** `infra/projects/<slug>/consumer-handoff.yml` (`consumer-handoff.schema.json`, `consumer_handoff.py`, `consumer_handoff_facts.py`):
  written atomically after every run, also for exit 4 and 8, with the status of each block, endpoints, secret paths (never values) and the `platform` section.
- **The ready guest** (`consumer-workload-ready.yml`, role `consumer_ready_guest`): `common`, the staged AppRole files, an OpenBao agent sidecar that renders
  every mapped secret into `secrets.env`, and the ready checks. **`expose` at apply** (role `consumer_expose`): apply is the only writer of the route and probes it once.
- **`register`** (`consumer_register.py`): allocates the next VLAN id and opens one merge request with the registry row, the host-index rows, the manifest and
  the `_TEMPLATE/` copy; re-allocates when a concurrent registration wins; enforces `registration.max_per_day`; fast-forwards a clean checkout after the merge.
  On a registered slug whose manifest needs host-index rows the ledger lacks, it opens a `ledger/<slug>` merge request with only those rows
  (`registration.ledger_rows_added`); apply exits 7 `ledger_rows_missing` until it merges.
- **The registration gate** (`consumer_registry_gate.py`, CI job `registry:gate`, required): nine rules for `onboard/*`, its own rules for `ledger/*`, checked
  against the merge of the request into the current target. The scheduled job `registry:merge` (`scripts/ci/registry_merge.py`) re-runs the gate from
  `main`'s own code and merges with the gated sha; the merge token never reaches a merge-request pipeline.
- **`refresh-credential`** (security change): a per-slug refresh policy, token role and periodic token let the action mint and stage a new `secret_id`
  without the admin token. Clean-slate revokes them.
- **Clean per-slug reset:** teardowns for `zitadel-org-provision`, `openbao_project_onboard` and `openbao_workload_approle`, composed by the consumer
  clean-slate with an OpenBao residue gate (about 75 s, no platform rebuild).
- **The end-to-end AI scenario harness** (`tests/e2e/`): the sample app, `e2e_run.py` driving a `kiro-cli` agent fixed to one model, the agent guard and
  transcript audit, the headless-browser sign-in, the secret scan and the `e2e-result.json` schema. Three counted runs with `claude-sonnet-5.5`
  passed (one after a reviewed audit false positive), and two more after the per-slug reset.

### Changed
- `onboard_project.py` no longer accepts a slug that ends in a newline.
- A converged re-apply reports every block `reused`. An unreachable host is a retryable `run_failed` (exit 5, `context.reason: host_unreachable`).
- `--format json` writes only the result document to stdout; the playbook stream goes to stderr.
- The registry tests no longer pin the live `projects.yaml`, so a registration merge request can pass CI.

### Fixed
Found by the live runs (L1 to L6):
- Each `confidential-web` client secret went to the literal path `.../oidc/{app_name}`; the handoff now carries the live ZITADEL client id (bare digits).
- The OpenBao agent kept only the last mapped secret in `secrets.env`; the `agent_rendered` check passed on an empty file.
- A new guest did not trust the platform root before the ready check.
- The route writer, its check and the clean-slate route removal ran on the control node instead of the Traefik guest.
- A project's app role could not create tables (`USAGE, CREATE` on `public`, PostgreSQL 15+).
- `registry:merge` never merged (the list endpoint has no `head_pipeline`); scheduled pipelines ran every test suite; the gate refused any branch made
  from an older `main`; `register --wait` never brought a clean checkout current because the untracked manifest blocked the fast-forward.

### Documentation
- **New:** the [AI manifest authoring guide](docs/AI-MANIFEST-AUTHORING.md) (an agent's only context), the [consumer apply reference](docs/CONSUMER-APPLY-REFERENCE.md),
  the [consumer handoff reference](docs/CONSUMER-HANDOFF-REFERENCE.md) and [worked manifest examples](docs/examples/consumer-manifests/README.md) with expected handoffs and errors.
- **Rewritten:** the [manifest reference](docs/CONSUMER-MANIFEST-REFERENCE.md) around v2, and the [consumer journey](docs/CONSUMER-JOURNEY.md) as declare, validate,
  register, plan, apply, read the handoff, deploy. The v1 form stays documented.
- `register --wait` is documented as 1800 s; a registration that loses a VLAN race needs a second pipeline and may exit 10, and running it again finishes it.

### Decisions
- ADR-0030 (the consumer manifest is the platform contract), ADR-0032 (fail-closed platform dependencies) and ADR-0033 (handoff artefact contract): Accepted.
- ADR-0031 (platform and app boundary) and ADR-0034 (the apply entry point and lock): still Proposed.

### Known limitations
- The agent runs as the operator's OS user, so the gates are guard rails, not a sandbox. Under that model the agent can read the cluster env file.
- Apply never installs a missing platform service. Prune is not specified: apply converges up and never deletes.
- `database.engine: mariadb` is refused at apply (the credential bridge would hand out a `postgresql://` URL).
- Live rows not run: a missing service per dependency (AT-LV-03), an installed but silent service (AT-LV-04, no sanctioned fault), concurrent applies and
  `kill -9` (AT-LV-05), a host collision at apply (AT-LV-07), MariaDB (AT-LV-14), the `platform` section per service (HT-LV-PLT). A re-apply shows
  `changed=3` in the play recap, not `changed=0`.
- The agent token on GitLab can approve merge requests; that grants nothing while no approval is required.

## [0.18.0] — 2026-11-25
A maintenance release from live acceptance on a throwaway cluster. A route check stops installers early when the
control node cannot reach a platform VLAN the right way. Each SVC-01 instance keeps its own generated inventory.
A published consumer workload now gets its route from the manifest's `expose` block and is checked where it is
deployed. The documented manual gateway command works again. The SVC-07 debug re-run captures a failing primary
bootstrap. Validated by full platform teardowns and from-scratch rebuilds on 2026-11-24 and 2026-11-25.

### Upgrade notes
- **Route check:** every service preflight now stops when the control node's route to a platform VLAN does not go via
  the Proxmox host. If a VPN claims `10.0.0.0/16`, add per-VLAN `/24` routes (`docs/TESTING.md`).
- **SVC-01 generated inventories are per instance** (`svc-01-<slug>.generated.yml`). Re-run `svc-06-bootstrap.yml`
  and each project's onboarding so every instance writes its own file, then re-run SVC-10 and SVC-17/18.
- **Published workloads (`expose`):** re-run `hello-workload-deploy.yml` so the route uses
  `https://<expose.host>.<PLATFORM_DOMAIN>`. The deploy step now checks the route at `expose.health_path` (default
  `/`) and fails closed on 404 or 502–504, so set `health_path` to a path the workload serves. Onboarding no longer
  checks the route; its variables `consumer_traefik_ingress_host` and `consumer_expose_route_validate_certs` are
  replaced by `hello_workload_traefik_ingress_host` and `hello_workload_route_validate_certs`.
- **Manual gateway command:** pass `--ansible-vars` to `registry_status.py` when feeding its output to
  `sdn-gateway.yml` with `--extra-vars @<file>`.

### Added
- **Route check in every service preflight** (WS-C64): installers stop within seconds, before changing anything,
  when the control node's route to a platform VLAN does not go via the Proxmox host (for example a VPN claiming
  `10.0.0.0/16`), naming the interface and the per-VLAN `/24` remedy.
- **`expose.health_path`** in the consumer manifest (optional, default `/`): the path the deploy step requests
  through Traefik to prove a published workload's route.
- **`registry_status.py --ansible-vars`**: names the keys after the `sdn_gateway` role's inputs, for the manual
  `sdn-gateway.yml --extra-vars @<file>` command. The default output is unchanged.

### Changed
- **Operator docs describe SVC-08 (the OpenBao PKI engine) as the platform CA** in the SVC-01, SVC-07, SVC-09 and
  SVC-17/18 runbooks and the OpenBao role READMEs; the self-signed mocks remain as opt-ins for a cluster without
  SVC-08 or for isolating a TLS fault.

### Fixed
- **SVC-07: the debug re-run now captures a failing primary bootstrap.** With `-e svc07_debug_instrumentation=true`,
  a failing Task 8.4 child no longer skips the capture: the 0600 `.svc07-task84-child.log` is written and the run then fails
  with the child's exit code. Before, the pointer printed on a Phase-3 failure sent operators to a re-run that never
  wrote the log.
- **A published workload's route now uses the `expose` host** (`fix-consumer-expose-route-and-gateway-docs`).
  `hello-workload-deploy.yml` reads `expose` from the manifest and renders `https://<expose.host>.<PLATFORM_DOMAIN>`
  on `expose.port`; before, the route kept the default `<slug>-workload.example.test` host because the values set
  by onboarding never reached the deploy run. The end-to-end route check moved from the onboarding handoff (which
  runs before the workload exists and probed `/`) to the deploy step, at `expose.health_path`.
- **The documented manual gateway command serves opted-in project VLANs.** It fed the emitter's keys straight to
  `sdn-gateway.yml`, where the role did not read them and refused every opted-in project VLAN as "NOT in the
  registry-active set ([])". The `sdn-gateway.yml` header and `docs/TESTING.md` now pass `--ansible-vars`.
- **Each SVC-01 instance writes its own generated inventory** (`svc-01-<slug>.generated.yml`, WS-C63). The shared
  file was last-writer-wins, so after a project database the ZITADEL backing database lost its DNS record, its
  monitoring and its trust of the platform root.

## [0.17.0] — 2026-11-19

Three new shared services, live-validated together by a full platform teardown and from-scratch rebuild on a
throwaway cluster: SVC-03 object storage (Garage), SVC-10 internal DNS (PowerDNS) and SVC-08 internal PKI (the
OpenBao PKI engine). With SVC-08, internal TLS is verified end to end: Traefik serves CA-issued certificates by ACME,
OpenBao and its Agents verify against the platform root, and every guest trusts it. SVC-17/18 now observes every
guest (host and container metrics, logs). Read "Upgrade notes" before upgrading an existing cluster.

### Upgrade notes

- **Install order** (`docs/TESTING.md`, "Dependency order"): platform, SVC-07, SVC-10, SVC-08, SVC-07 again, SVC-09,
  SVC-06, mail catcher, SVC-03, SVC-17/18, SVC-10 again, then projects, then SVC-10 and SVC-17/18 once more. Adding
  SVC-08 to an existing platform: run `svc-08-bootstrap.yml`, then re-run SVC-07, SVC-09 and SVC-17/18.
- **Dev TLS skips are no longer defaults.** The consumer path no longer defaults to skipping OpenBao TLS verification
  (WS-C13). With SVC-08 installed, remove `OPENBAO_TLS_SELF_SIGNED=true` from the cluster env file. Without SVC-08,
  keep it (dev clusters on the self-signed mock). Passing a TLS mock flag (`traefik_tls_self_signed`,
  `obs_tls_self_signed`) while the platform root is published now fails closed.
- **`PLATFORM_DOMAIN`** in the cluster env file is now the platform domain for every installer (SVC-10).
- **cAdvisor moved from host port 8080 to 9338** on every guest; external scrape configs must follow. Re-run
  SVC-17/18 after adding or removing a service or project.
- **`platform-admin` OpenBao policy** gains PKI and `pki-issue` token-role grants (ADR-0029); SVC-08 appends them on a
  running cluster.
- **Do not keep an exported `OPENBAO_ADMIN_TOKEN` across a SVC-07 rebuild**: the process environment wins over the
  cluster env file, so a stale exported token is used and every OpenBao call is denied.
- **SVC-03 bucket purposes** can no longer contain hyphens.

### Added
- **Every guest is observed (WS-C58)**: SVC-17/18 deploys node_exporter, cAdvisor (now host port 9338) and Promtail on
  every guest in the generated inventories and generates one node and one cAdvisor scrape target per guest, with
  `project` labels from the project registry. Re-run SVC-17/18 after adding or removing a service. Before this,
  Prometheus scraped no host or container metrics and only the observability guests shipped logs.
- **SVC-08 remaining consumers (WS-C60)**: the OpenBao Agent sidecars verify the primary with the platform root
  (`ca_cert`); in-container `bao` calls on the primary verify (`127.0.0.1` SAN + `BAO_CACERT`); the consumer path
  follows the WS-C6 TLS resolution order instead of a committed skip (closes WS-C13); every guest trusts the root
  through the `common` role.
- **SVC-08 internal PKI (OpenBao PKI engine, ADR-0028, ADR-0029), CA live-validated**: `svc-08-bootstrap.yml` configures a root
  and an issuing CA on SVC-07, per-service issuance roles and policies, ACME on the issuing mount, a published public
  root, trust-store installation (`pki-trust.yml`), the shared `pki_issue` role (idempotent, scoped child token,
  verify-before-write, expiry metric) and a clean-slate with a platform catalog row.
- **Internal CA consumers (WS-C59)**: OpenBao listeners serve CA certificates and the primary's transit seal client
  verifies the unsealer; Traefik's `internal` resolver obtains a wildcard for the platform domain by ACME DNS-01
  through the SVC-10 PowerDNS API (key delivered by the installer, 0600); Grafana selects the real-CA path; new
  alerts `PlatformCertExpiringSoon` and `PlatformCertExpired`. All selected only when the platform root is published.
- **SVC-03 object storage (Garage v2.5.0)**: a three-node Garage cluster (replication factor 3) on three VLAN-20
  LXCs with dedicated data volumes, installed by `ansible/playbooks/svc-03-bootstrap.yml` (four phases, clean-slate,
  platform clean-slate row). S3 through Traefik at `s3.<domain>`; cluster secrets generated once into OpenBao at
  `secret/proj-shared-garage/garage`; Prometheus scrapes each node. `ansible/playbooks/garage-bucket-provision.yml`
  gives a project buckets `proj-<slug>-<purpose>` and one bucket-scoped key stored at `secret/proj-<slug>/garage`
  (idempotent, never rotates on a re-run). Live-validated on the throwaway cluster, including bucket isolation and
  node loss. Static website hosting, manifest integration, alerts, admin-API firewalling, the MinIO fallback check and
  key rotation are backlog WS-C50..C55.
- **Object storage in the consumer manifest** (WS-C50): `object_storage: {buckets: [...]}` makes
  `project-consumer-bootstrap.yml` create the project's Garage buckets and scoped key (stored at
  `secret/proj-<slug>/garage`, printed by path in the handoff); the consumer clean-slate removes buckets (with their
  objects), key and OpenBao entry through the new `garage_bp_action=teardown` of `garage-bucket-provision.yml`.
  `s3_smoke.py` can empty a bucket and reach the Traefik S3 route by IP with TLS verification.
- **Garage alerts** (WS-C52): six rules in the SVC-17/18 baseline (node down, quorum lost, under-replicated, data
  volume over 80 %, resync errors, S3 5xx rate), unit-tested with `promtool test rules` and checked live.

- **SVC-03 project key rotation** (WS-C55): `garage-bucket-provision.yml -e garage_bp_action=rotate` replaces a
  project's key with the same bucket grants and revokes the old one; `garage_bp_rotate_min_age_days` makes it safe to
  schedule for the 180-day cadence.

- **SVC-03 static website hosting** (WS-C51): a bucket listed in `website_purposes` (manifest
  `object_storage.website`) is served publicly at `https://<bucket>.web.<platform-domain>/` through Traefik; every run
  reconciles the other buckets back to private.

- **SVC-10 internal DNS (PowerDNS)** (WS-C57): `ansible/playbooks/svc-10-bootstrap.yml` installs a PowerDNS authoritative server and recursor on one VLAN-20 LXC (`10.0.20.25`). The zone is `PLATFORM_DOMAIN`: `*.<domain>` and `*.web.<domain>` point to Traefik, and one A record per guest is synced from the generated inventories on every run (stale records deleted). Guests keep their own resolver, so a DNS outage cannot break package installs; developer machines use split DNS (the installer prints the commands). The API key is generated once into OpenBao at `secret/proj-shared-dns/pdns`; the API and metrics ports are firewalled in the guest. Prometheus scrapes both servers; new alerts `DnsRecursorDown` and `DnsRecursorServfailRate`. Live-validated on the throwaway cluster.
### Changed
- **One platform domain for every installer** (SVC-10): set `PLATFORM_DOMAIN=<domain>` in the cluster env file and every bootstrap (SVC-03/06/07/09/17-18, the mail catcher, the consumer orchestrator) uses it as its platform domain. An explicit `-e <service>_platform_domain=…` still wins; without the key the placeholder `platform.example.test` stays. Re-running an installer after setting it moves that service's names (for ZITADEL, the issuer URL) to the new domain.
- **SVC-03 fallback is now Scality CloudServer** (WS-C54), replacing MinIO, whose Community Edition was archived
  upstream; the S3 client contract was validated against the pinned CloudServer image.
- **SVC-03 admin API reachable only from Prometheus** (WS-C53): an in-guest firewall on each Garage node admits only
  `garage_admin_allowed_sources` (default `10.0.20.18`) to port 3903; the installer's health check now runs on the
  guests. Hosts that called `http://10.0.20.2x:3903` directly must be added to the allow list.

### Fixed
- Installers reported a multi-host child run as unchanged when any one host was unchanged (39 call sites).
- Exporter roles skipped their deploy for an already-pinned image, so configuration changes never reached running
  containers.
- **Platform clean-slate stopped at SVC-08** when OpenBao was already gone: SVC-08's clean-slate now probes the
  OpenBao guest and skips its OpenBao steps when it is gone.
- **SVC-06 installer read the OpenBao admin token from the process environment only**, so ZITADEL's OpenBao reads
  failed inside a hidden child run unless the token was exported. It now falls back to the cluster env file like
  every other installer, and `TESTING.md` no longer needs an export.
- SVC-10's OpenBao read failure names the token source and the stale-export remedy.
- Consumer onboarding passed no platform domain to ZITADEL org provisioning, so with a real `PLATFORM_DOMAIN` it
  targeted the placeholder host and failed silently.
- **Two projects could share a bucket name** (`proj-a-b-x` from slug `a` + purpose `b-x` and slug `a-b` + purpose
  `x`), and the second project's provisioning would have granted its key on the first project's bucket. Bucket
  purposes no longer allow hyphens.

## [0.16.0] — 2026-11-14

> Operator-visible defects found by live acceptance on a throwaway cluster and fixed test-first, consumer
> onboarding that works from scratch with one command, truthful re-runs (`changed=0`) for every installer, and
> consumer documentation an external project can follow. One behaviour change needs attention when upgrading:
> see "Upgrade notes".

### Upgrade notes
- **SVC-17/18 now wires OpenBao by default** (`obs_openbao_addr=10.0.20.10`). The installer seeds and reads the
  Grafana admin password from `secret/observability/grafana-admin`. For a deliberate offline run pass
  `-e obs_openbao_addr=""` and an explicit `observability_grafana_admin_password_override`. A Grafana that already
  initialised with `admin`/`admin` keeps it until a clean-slate (Grafana applies the password only at first start).
- **OpenBao metrics are now named `openbao_*`** (were `vault_*`). Dashboards or queries outside this repository that
  used `vault_*` names must be updated.
- **Consumer DB VMIDs are computed for new projects** (`vlan_id * 1000 + host_index`). A standing project DB keeps
  the VMID recorded in its generated inventory; pass `-e consumer_svc01_vmid=<n>` if that file is gone.

### Fixed
- **Grafana could start with `admin`/`admin`** when the documented install command ran without OpenBao; an empty or
  default admin password now stops the install (WS-C37).
- **Alerts never reached Alertmanager** (Prometheus targeted `localhost:9093` from its own container) (WS-C37).
- **The OpenBaoSealed alerts could never fire**: OpenBao exported `vault_*` metrics; the expression now also ignores
  the stale sealed series OpenBao keeps after an unseal (WS-C36).
- **From-scratch consumer onboarding failed** until the platform gateway was re-run by hand; the consumer now
  converges the gateway for its own VLAN (WS-C44).
- **The consumer flow needed `OPENBAO_ADMIN_TOKEN` exported** in the shell; it now reads the cluster env file too and
  stops at preflight when the token is missing (onboarding and clean-slate) (WS-C45, WS-C42).
- **An SVC-07 re-run halted** on the missing seal token; it now reads it from the primary's own `config.hcl` and
  keeps the existing admin token (ADR-0027, WS-C41). `openbao_project_onboard` / `openbao_workload_approle` no longer
  fail on ansible-core 2.21 without a delegate host.
- **Re-runs were never `changed=0`**: SVC-01 rewrote its OpenBao credential and DB roles every run (WS-C34), and every
  installer reported `terraform init`, inventory generation and known_hosts as changed (WS-C39, new shared
  `known_hosts_refresh` role).
- **Every consumer DB defaulted to VMID `1101`**, so a second project's DB collided (WS-C48).
- **Platform clean-slate** now detects an SDN zone the foundation state does not track and tolerates exactly the two
  standing isolation DENY rules (WS-C33, WS-C14).
- **Stale generated inventories** survived teardowns and fed SVC-17 discovery; every clean-slate now removes its own
  (WS-C42, new shared `generated_inventory_cleanup` role).

### Changed
- `ansible-playbook --check` is documented as unsupported for the consumer orchestrator; idempotency is a plain
  second run (WS-C43).
- SVC-07 Req 5.6 corrected to the log message OpenBao really prints when its Transit seal fails (WS-C40).
- Mailpit pinned to `v1.33.1` (WS-C28); the onboarding summary prints the ZITADEL org id and the scope to request
  (WS-C27).
- Tests: every run names failed tests (`-rf`) and Hypothesis has no per-example deadline (WS-C46); the SVC-07 live
  tier gained per-guest docker endpoints, and its two destructive auto-unseal arms are opt-in
  (`OPENBAO_TEST_ALLOW_SEAL`) (WS-C40).

### Documentation
- README "Use the platform from your project"; consumer journey Step 0 (who does what, required services, cluster
  env keys, VMIDs), exact OIDC secret path and issuer, inline teardown; manifest reference covers `sso.roles`,
  `sso.project_role_assertion` and `expose` (WS-C49). CONTRIBUTING explains how to get involved.

### Decisions
- ADR-0024 (live-shape capture CLI) and ADR-0026 (oauth2-proxy forward-auth, flagged non-EU exception; implementation
  is backlog WS-C31) Accepted; ADR-0027 (SVC-07 re-run seal-token source) Accepted. WS-C47: no Shamir key persistence
  on throwaway clusters.
## [0.15.0] — 2026-11-08

> A shared dev mail catcher, five operator-feedback fixes from v0.14.0, five backlog streams closed
> (each test-first and live-verified on a throwaway cluster where it touches the cluster), and a
> set of methodology guards that now run in the offline gate. All additions are default-off or
> default-inert; no breaking changes.

### Added
- **Shared dev mail catcher (Mailpit) + ZITADEL SMTP switch** (spec `dev-mail-catcher`, **ADR-0025**, Mock 7): a
  non-catalog guest (`role_code: mailcatcher`, VLAN 20, `10.0.20.21`) installed by `mailcatcher-bootstrap.yml` (4-phase,
  clean-slate, platform teardown catalog row), with the UI behind native basic auth (generated credential) or an explicit
  acknowledgement; `zitadel-smtp.yml` points ZITADEL's instance SMTP at it (opt-in, refuses to overwrite a real
  provider, read-back gate). Image pinned by tag and digest. Live-validated, including real hosted self-registration with
  the code read from the catcher.
- **Manifest `sso.login_policy.allow_register`** and **`sso.app_registrations[].dev_mode`** (optional, reconciled).
- **Manifest `sso.default_role`** (WS-C18, spec `fix-zitadel-default-role-on-registration`): a role key (or `false`) granted
  to every user created in the project org, via one platform-owned ZITADEL Actions v1 action on the Post Creation trigger;
  preserves other actions, read-back gate. Live: real registrations got the role; re-runs `changed=0`.
- **`traefik_route` forwardAuth** (WS-C23, ADR-0018 addendum): optional, default-inert `route_forward_auth_address` /
  `route_forward_auth_response_headers`. Unset renders byte-identically for all five consumers (golden-hash guard); malformed
  values are refused. Live: 401 / 200 / 500 with the auth server down. No service adopts it yet (WS-C29).
- **Platform clean-slate SDN apply before reboot** (WS-C25, ADR-0011 addendum): applies the cluster SDN config
  (`pvesh set /cluster/sdn`) and re-probes before offering a host reboot; `platform_clean_slate_sdn_apply=false` skips it.
- **Mailpit advisory guard** (WS-C22): a dated table of all 15 published Mailpit advisories and a test that fails if the pin
  falls below the highest fix; the pinned `v1.33.0` is not affected by any. Bump routine in the runbook.
- **Consumer docs**: which ZITADEL org a new user lands in (the `urn:zitadel:iam:org:id:<id>` scope) and the self-registration
  prerequisites (WS-C21).
- **Methodology guards** (now in the offline gate): runtime-wiring contract tests (WS-M1), teardown-parity contract
  (WS-M2), live-acceptance lifecycle gate (WS-M3), design-time live-shape fixtures and capture ADR-0024 (WS-M4),
  platform runtime-patterns catalogue (WS-M5), spec-completeness guard (WS-M6), bugfix skill and spec hook.
- **SVC-06 interactive-login MFA live proof** (WS-A2) and the user-provisioning grant model (WS-C4).

### Changed
- **Consumer onboarding**: a manifest needs a project network slice only if it declares a guest (`database` or an enabled
  `workload`); an SSO-only or secrets-only manifest no longer fails on, or creates, a VNet (WS-C24). The Registry slug is
  still resolved.
- **Platform bring-up** (`platform-bootstrap.yml`): project VLANs whose SDN bridge is not realized are skipped with a visible
  warning instead of ending the run in a fail-closed stop after VLAN 20 is configured; an explicit `sdn-gateway.yml` run stays
  fail-closed and VLAN 20 is never skipped (WS-C26).
- **OIDC apps are reconciled on re-run** (`redirectUris`, `devMode`, `loginVersion`, all redirect URIs passed) with a read-back gate.
- `sdn_gateway` logs the parsed served-VLAN set (INFO).

### Fixed
- `sdn_gateway` wrote the persistent `sdn-gw-<vlan>.cfg` before asserting the bridge exists, leaving a dangling stanza when the
  run then failed closed (WS-C20).
- The mail catcher no longer accepts a forward-auth setting that nothing enforced (fail-open dressed as a control); a real
  mechanism now exists (WS-C23).
- A real-provider refusal in `zitadel-smtp.yml` was shown as a censored templating error; it now shows the helper's message.
- A login-policy-only change in `zitadel-org-provision` was reported as `changed=0`.
- Platform clean-slate now discovers SVC-06 and SVC-09 (WS-C2) and destroys the consumer workload guest (WS-C3); fabric destroy
  handles SDN zone occupants the state does not own; composed services are pre-checked against a narrow live-authorized scope
  (WS-C11); a bounded retry for the consumer preflight ZITADEL probe (WS-C8); the consumer DB flow goes through the `db/`
  wrapper (WS-C9); openbao-agent dev-TLS default wiring (WS-C6) and drift-gated recovery after an aborted run (WS-C5); the
  VNet-realized assertion moved into preflight (WS-C10).

### Known limitations
- The default-role grant covers hosted self-registration; users created in the console or API were not tested. Anyone who can
  register receives the role, so use a least-privilege one.
- The platform clean-slate reboot fallback (after a failed SDN apply) is covered offline only.
- Database/workload manifests were not re-run live for the network-slice change (logic unchanged, covered by tests).
- Backlog: WS-C27 (print the org id in the onboarding handoff), WS-C28 (bump Mailpit to v1.33.1 after soak), WS-C29 (an
  authorization endpoint so a service can adopt forward-auth).

## [0.14.0] — 2026-11-04

> Eight v0.13.0 deployment bugfixes, each on its own branch with offline +
> live verification; plus the SVC-06 Login-V1 fix closing AC-3 (external apps
> can now complete an interactive browser login through the IdP).


### Added
- **SVC-06 provision-token re-mint — opt-in OpenBao-wipe recovery** (spec
  `svc06-provision-token-remint`, **ADR-0023**, extends ADR-0016): an additive,
  default-OFF `svc06_remint_provision_token` path on `svc-06-bootstrap.yml` that
  restores the ZITADEL `provision-sa` provisioning PAT in OpenBao after an OpenBao
  clean-slate that wiped it while ZITADEL stayed initialized — **without
  re-initializing ZITADEL**. It mints a fresh bounded PAT for the EXISTING
  `provision-sa` identity (no new identity, no scope change) via a new additive
  `remint` subcommand on `scripts/installer/zitadel_provision.py`, stores it at the
  existing `secret/proj-shared-zitadel/zitadel` → `provision_token` field via the
  stdin `bao kv patch` + read-back pattern, and optionally (non-fatally) revokes the
  replaced PAT. The bootstrap `IAM_OWNER` credential is read only from the
  never-committed env var `ZITADEL_REMINT_BOOTSTRAP_TOKEN` (fail-closed when absent;
  never argv, never a committed file, every handling task `no_log`). A default run
  (flag OFF) is byte-identical to before. Live-validated on the throwaway cluster via
  a full teardown → from-scratch bring-up → re-mint with **no human-minted token**
  (the auto-minted first-init `provision_token` is used in-memory as the bootstrap
  credential).
- **ADR-0023**
  (`.kiro/decisions/0023-svc06-provision-token-remint-bootstrap-auth.md`) + a
  project-constitution Decision Log row: the re-mint bootstrap-authentication design
  (operator-supplied one-shot `IAM_OWNER` token; Option A), extending — not changing
  — ADR-0016.

### Fixed
- **SVC-06 §6b re-mint delegation/become/HOME wiring** (surfaced by the live
  Task-11.1 acceptance): (1) a `delegate_to`-before-`when` reference to an
  undefined fact crashed a NORMAL (re-mint-OFF) ZITADEL bring-up — fixed with
  `| default(false)`; (2) the §6b production mint/revoke tasks lacked
  `delegate_to: localhost` (the play is `hosts: zitadel`), so the control-node
  venv/repo helper ran on the guest — fixed; (3) `become`/`HOME` leakage on those
  localhost-delegated tasks — fixed with `become: false` + a control-node
  `lookup('env','HOME')`.
- **§6-vs-§6b obtain-once ordering** (spec
  `fix-svc06-remint-obtain-once-fail-fast-ordering`): the §6 obtain-once fail-fast
  pre-empted the §6b re-mint block in exactly the OpenBao-wipe recovery state;
  the §6 fail-fast + emit-wait now yield to §6b when the opt-in re-mint is ON.

### Known limitations
- OpenBao-wipe recovery is **not zero-touch**: the re-mint requires an existing
  `IAM_OWNER`-capable bootstrap credential (ADR-0023). A from-scratch
  teardown→rebuild avoids the recovery path entirely (first-init auto-mints the
  token). Automating the bootstrap credential (a durable OpenBao-stored machinekey)
  is a deliberate future posture decision, not done here.
- Two out-of-scope follow-ups recorded in
  `.kiro/specs/svc06-provision-token-remint/DEFERRED-FOLLOWUPS.md`: the SVC-06
  clean-slate `provision_token` residue (`bao kv patch` errors when the KV entry is
  absent post-wipe; spec `fix-svc06-clean-slate-provision-token-residue`), and
  `zitadel-org-provision` having no delete/reversal entry point (throwaway org/app
  left behind; needs its own spec).
### Fixed (v0.13.0 deployment feedback)

- **§1 `fix-pg-hba-hostssl-vs-ssl-off`:** `postgres_ssl_enabled` var + `pg_hba.conf.j2`
  conditional `host`/`hostssl` so the default posture (`ssl=off`) uses `host` and the
  app role can connect. Fail-closed assert rejects unknown combinations.
- **§2 `fix-consumer-onboarding-prerequisites`:** Phase-1 VNet presence + manifest-derived
  ledger-row checks (fail-closed, side-effect-free). Phase-2 network-slice auto-create
  as the first provision step (Terraform backend swap-gate like the workload block).
- **§3 `fix-sdn-gateway-project-vlan-noop`:** served-set computation now keeps opted-in
  project VLANs (removed the silent `intersect(active)` that made opt-in a no-op);
  fail-closed `p<vlan>` bridge precondition; opt-in-vs-active validation with
  `sdn_gateway_require_active_optin` (default true, fail-closed).
- **§4 `fix-zitadel-onboarding-role-keys-assertion`:** `zitadel_provision.py` reconciles
  the project's role-key set to the manifest-declared vocabulary (create missing + delete
  ZITADEL defaults), sets `projectRoleAssertion`, and a fail-loud read-back gate refuses
  to report success unless both match. Decision-log entry (reconcile-to-exact).
- **§5a `fix-workload-datastore-autodetect`:** shared `datastore_select.py` helper +
  `consumer_preflight` resolution threaded identically to both the DB and workload applies.
- **§5b `fix-openbao-agent-reload-on-config-change`:** notify handler on `agent.hcl`
  render change forces a `docker_compose_v2 recreate: always` of the openbao-agent sidecar.
- **§5c `fix-svc07-empty-transit-token-handoff`:** STEP-6 retry loop (`until`/`retries`/
  `delay`) on the Transit-token mint, STEP-6b non-empty assert, STEP-7 non-empty gate
  so the Handoff_File is never written empty.
- **§6 `fix-consumer-ingress-browser-reachable-oidc`:** opt-in `expose` manifest block +
  ADR-0018 Traefik Route_Fragment wiring + cross-VLAN L3 preflight (Phase 2) + end-to-end
  route check through Traefik (Phase 4, fail-closed on -1/404/502-504) + dev browser-
  reachability recipe. Live-caught: Phase-2 preflight was probing the not-yet-deployed app
  port; fixed to probe L3 (sshd) in Phase 2, app route in Phase 4.
- **§3 served-set test pin** corrected: the pre-existing `test_served_set_computation_
  consumes_normalized_active_fact` asserted the old `intersect(active)` behavior that §3
  removes; updated to assert the new contract.

### Fixed (SVC-06 AC-3 — external apps can log in)

- **`fix-svc06-login-v1-ac3` (reopened SVC-06 to close AC-3):** Login V1 (the built-in
  `/ui/login` hosted UI) is the platform default. ZITADEL v4 routes OIDC logins to the
  undeployed Login-V2 container by default; a real browser login dead-ended at
  `/ui/v2/login` → `{"code":5}`. Root cause (live-corrected): the INSTANCE `loginV2`
  feature (not per-app `loginVersion`) is the deciding lever. Fix: `zitadel_provision.py`
  pins each OIDC app to V1 AND disables the instance `loginV2` feature (idempotent);
  `zitadel-org-provision` role threads `--login-version` (default v1). FR-9 added
  (interactive login requirement). Full scripted Auth-Code+PKCE round-trip confirmed live
  (authorize → V1 login → password → MFA-skip → callback with auth code). Decision-log
  row recorded (Login V1 the platform default, V2 deferred to `svc06-login-v2`).

### Backlog (noted, not implemented)

- **Operator-provisioned user path** for SVC-06: "how an external application adds
  login users" is an explicit scope exclusion in the SVC-06 requirements. A supported
  operator-provisioned path is a backlog item, not for this release.
- **§5b handler-flush-on-abort:** the openbao-agent recreate handler cannot fire when
  the compose reconcile fails before handler flush (play abort); a stale crash-looping
  sidecar survives re-runs.
- **Openbao-agent dev-TLS default wiring:** the consumer workload-deploy path doesn't
  wire `openbao_primary_tls_skip_verify` from the dev self-signed posture by default.

## [0.13.0] - 2026-11-03

Adds the **deterministic, collision-free `proxmox-compute` VMID** feature
(**ADR-0022**) and lands the **consumer last-mile hello-workload** correctness
chain surfaced by that feature's live acceptance, plus documentation
release-readiness fixes. Minor version bump: the VMID computation is additive
(every already-provisioned guest keeps its live VMID via a grandfather override;
only a guest with no override gets the computed value) and every other change is a
fix or docs — no breaking changes. The full four-root offline suite is green.
This release does **not** include the SVC-06 provision-token re-mint feature
(ADR-0023) — that remains under **[Unreleased]** pending its own merge.

### Added
- **Deterministic, collision-free VMID in `proxmox-compute`** (spec
  `proxmox-compute-deterministic-vmid`, **ADR-0022**, builds on ADR-0015/ADR-0021):
  the shared module now COMPUTES each guest's Proxmox VMID from the same two stable
  inputs as its IP — `vmid = vlan_id * 1000 + host_index` — instead of an
  operator-chosen id. Collision-free by construction (each VLAN owns a disjoint
  1000-wide band), reversible by inspection, and legal within Proxmox's id range. A
  defensive module precondition asserts the computed VMID is in-band, and a pure
  Python mirror (`netfoundation.proxmox_vmid`/`parse_vmid`) is cross-checked against
  the HCL by a golden `terraform plan` test + Hypothesis property tests.
  **Migration = grandfather, not force-migrate:** each root keeps an operator VMID
  override that WINS when supplied (sentinel `0` = "use computed"), so every
  already-provisioned guest keeps its live VMID and is never force-replaced; only a
  guest with no override (the per-project consumer `workload` guest) gets the
  computed value. Fixes the live `1102` collision between the consumer workload
  guest and the ZITADEL backing DB (workload now `100001`).

### Fixed
- **hello-workload cold-boot RSF race** (spec
  `fix-consumer-hello-workload-cold-boot-rsf-race`): `/healthz` presence is now
  derived from the live mounted rendered-secret file rather than a boot-time marker,
  so a cold boot no longer reports healthy before the secret is actually rendered.
- **hello-workload `/healthz` CGI secret visibility**: presence is signalled via a
  boot-time marker without exposing the secret value to the CGI surface.
- **openbao-agent workload RSF wiring**: the workload mounts the shared
  rendered-secret-file directory so the agent-rendered secret resolves; the Compose
  `env_file` references the HOST RSF path (Compose reads `env_file` host-side); and
  cross-guest `edge` ingress is wired for dedicated workload guests.
- **consumer DB-bridge KV path**: dropped the doubled `data/` infix from the
  consumer DB-bridge KV-v2 paths.
- **workload AppRole creds staging/scope** (two fixes): the creds are staged onto
  the guest in `hello_workload_deploy`, and the creds DEST-path variable scope is
  corrected.
- **SVC-06 ZITADEL compose reconcile decoupled from the image-version gate** (spec
  `fix-svc06-zitadel-compose-ingress-version-gate-decoupling`): the
  `docker-compose-app` reconcile is declarative every run, so the mock→real ingress
  flip is applied even when the image is already at the pinned version (the former
  gate left Traefik returning 502 once pinned).

### Changed
- **Documentation release-readiness** (spec `svc06-login-v2` requirements authored
  separately; this is the docs pass): the root `CHANGELOG.md` gained an
  `[Unreleased]` section and its link-reference block was rebuilt so every version
  header resolves (13 previously had no compare-link definition and rendered as
  broken links). The live hello-workload acceptance (happy + fail-closed) was
  recorded with two follow-ups.

## [0.12.0] - 2026-11-01

The **consumer last-mile** feature release. It closes the gap between a consumer
onboarding run reporting `failed=0` and a project workload that can actually boot
and pass a health check — the "onboarded ≠ deployable" story from the expanded
`v0.11.0` deployment feedback. `v0.11.2`/`v0.11.3` removed the credential-path and
banner-honesty footguns underneath this; this release makes the last mile **real
and proven** end to end. Additive and backward compatible: a manifest with no
`workload` block validates and provisions exactly as before. The full four-root
offline suite is green; the `requires-infra` live hello-workload smoke is the
standing orchestrator-owned follow-up (deselected by default, throwaway cluster
under `AGENT_LIVE_AUTHORIZED`).

### Added

- **Optional `workload` block in the Consumer_Manifest** (spec
  `consumer-last-mile-hello-workload` §B): a project may declare an optional
  `workload: {enabled, tier, count}` block. The validator grows by exactly
  `workload` (new `WORKLOAD_TIERS` + `_validate_workload`); unknown/duplicate
  top-level keys are still rejected, and a manifest with no `workload` block is a
  strict no-op. Documented in `CONSUMER-MANIFEST-REFERENCE.md`.
- **Optional per-project workload guest** (§B): a `count`-gated LXC on the
  project's own VLAN (within the project's existing per-project Terraform
  root/state, `_TEMPLATE` + `dronefleet`), ledgered per ADR-0015, IP computed via
  the NET-00 formula — never hand-chosen. Threaded through `consumer_provision`
  (enabled from the manifest, inventory regenerated), torn down with the project
  (non-anchor, one-state-per-service).
- **Reference "hello-workload" + end-to-end smoke** (§A): a stock-busybox
  `/healthz` server that returns 200 only once the agent-rendered `DATABASE_URL`
  is present, stood up via the existing `openbao-agent` role through additive
  optional inputs (no new agent wiring). The smoke is the onboarding
  definition-of-done — happy path plus the fail-closed swap-gate (sealed Primary
  ⇒ no rendered secret ⇒ sidecar never healthy ⇒ workload never starts). The
  live walkthrough is Part 5 of the dronefleet install runbook.
- **Agent runtime-contract + dev issuer-reachability documentation** (§C/§D):
  the `openbao-agent` root posture / writable-dir / `required:false` swap-gate
  contract; and a dev-only ZITADEL issuer-reachability recipe (`extra_hosts`
  alias + self-signed JWKS posture) with the SVC-08/EJBCA production path stated.
- **Supported workload topologies** documented in `CONSUMER-JOURNEY.md`: dedicated
  guest / co-locate on the DB guest / bring-your-own, with their Docker +
  reachability prerequisites.

### Changed

- **`proxmox-compute` gains a first-class, validated non-catalog guest identity**
  (**ADR-0021**): the shared module now accepts exactly one of `svc_code`
  (catalog `svcNN`, unchanged) or a non-catalog `role_code` (e.g. `workload`).
  The hostname build and the plan-time guards accept the role-code form; a new
  guard enforces exactly-one-of. `svc_code` keeps its single "stable catalog slot"
  meaning — it is never overloaded. This replaces the feature's original
  self-contradictory `svc_code: workload` design (which the module would have
  rejected at plan time). Additive: every existing catalog caller is unchanged.
- **`consumer_preflight` now carries the throwaway-cluster guard consult** for the
  whole consumer run, since `consumer_provision` gained a direct destructive-live
  `terraform apply` for the workload guest (mirrors the `svc01_preflight`
  upstream-guard convention). Ordinary operator runs (`AGENT_LIVE_AUTHORIZED`
  unset) are byte-for-byte unaffected.

### Known limitations

- The `requires-infra` live hello-workload smoke (happy + fail-closed) is the
  standing orchestrator-owned follow-up — authored as the install-runbook
  walkthrough, deselected by default, run only under `AGENT_LIVE_AUTHORIZED` on a
  throwaway cluster, never in CI/acceptance/production.
- `workload.count > 1` is schema-accepted but not the validated path; a
  single-guest bring-up is the validated path (reserved for a later increment).

## [0.11.3] - 2026-10-29

A second **operator-ergonomics** patch acting on the expanded `v0.11.0` deployment
feedback. Where `v0.11.2` fixed the SVC-07 bring-up footguns (§1–§3), this release
fixes the three **consumer-flow defects** the feedback flagged as genuine — they
reproduce on a clean `failed=0` run and block a cleanly-onboarded project from
actually starting (the documented consumer→deploy Step 6). Each is a spec'd
bugfix, test-before-fix and offline-verified; no secret-hygiene control is removed
or weakened. The fixes compose: §6 makes the DB credential reliably exist, §5 makes
it reachable by the workload, §7 makes the handoff banner tell the truth about both.

### Fixed

- **Consumer DB credential written where the workload cannot read it** (feedback
  §5; spec `fix-consumer-db-secret-workload-path-mismatch`): `postgres-server`
  writes the DB credential to `secret/proj-<slug>/postgres`, but the
  `<slug>-workload` policy and the `openbao-agent` template only grant/read
  `secret/data/<slug>/*` — so a correctly-onboarded workload AppRole was **denied**
  its own DB password, blocking Step 6. A new idempotent, `no_log`, never-rotate
  **bridge step** in `consumer_bootstrap` composes a `DATABASE_URL` from the
  authoritative source record and `bao kv put`s it into the already-granted
  `secret/data/<slug>/db` (field `database_url`), with a default agent mapping
  `{db, database_url, DATABASE_URL}` wiring the sidecar. `policy-<slug>` is
  **unchanged** (the fix writes inside the existing least-privilege boundary), and
  the agreed path is now documented in `CONSUMER-MANIFEST-REFERENCE.md`. A wired run
  whose source is absent fails loud (the §5↔§6 seam).
- **DB-credential OpenBao write coupled to the install/version gate** (feedback §6;
  spec `fix-svc01-openbao-credential-write-version-gate-decoupling`): the
  `postgres-server` `bao kv put` was gated on BOTH `not
  postgres_already_at_pinned_version` AND an OpenBao address. A first run with an
  empty `openbao_addr` skipped the write; every later re-run skipped it permanently
  (the container was already at the pinned image), so the credential **never landed
  in OpenBao** — unrecoverable without a clean-slate. The version-gate condition is
  removed from the write (the address gate stays); read→reuse→ensure makes a wired
  re-run self-healing and never rotating. The consumer orchestrator now defaults
  `openbao_addr` to the deterministic primary `10.0.20.10` (NET-00 host_index 0,
  mirroring SVC-06) so a standard bring-up wires the handoff by default — `-e
  openbao_addr=` still opts out for dev/offline. A wired-but-not-persisted write now
  fails loudly instead of proceeding silently. (The MariaDB engine, a skeleton with
  no OpenBao write, is deferred — see notes.)
- **Handoff banners asserted OpenBao paths that were never written** (feedback §7;
  spec `fix-handoff-banner-openbao-path-honesty`): both completion banners printed
  `secret/proj-<slug>/...` paths unconditionally as delivered artifacts.
  `svc01_handoff` and `consumer_handoff` now read back each path with a bounded,
  **read-only** `bao kv metadata get` presence probe and report its verified state
  (`present` / `not written` / `not verified (OpenBao unwired)`). The
  `consumer_handoff` SSO line is now **per-app**: a new
  `consumer_oidc_app_type_has_secret` predicate (confidential-web only — mirroring
  ZITADEL's `client_secret` gate) reports a stored path for secret-bearing clients
  and `not applicable (public/JWT client — no client secret)` for secret-less SPA /
  JWT clients, which legitimately have no stored secret. The probes never mutate
  OpenBao, decide state from the rc only, never echo a value, and never fail the
  handoff on a dev/offline run.

### Notes — deferred operator-feedback items (tracked, not in this release)

- **Feedback §4 — "deploy from a non-pristine host" story** remains deferred to its
  own **feature** spec (empty-state adoption / reconcile-reality), unchanged from the
  `v0.11.2` notes.
- **Feedback §8 smaller items** remain as recorded in `v0.11.2`: §8.1 (one env
  source) and §8.2 (from-scratch preflight) are substantially covered; §8.3
  (`INJECT_FACTS_AS_VARS` migration) is deferred to its own spec.
- **MariaDB OpenBao persistence (within §6):** the `mariadb-server` engine is a
  skeleton that writes no credential to OpenBao, so there was no symmetric
  version-gated write to decouple. Adding OpenBao persistence to the MariaDB engine
  is net-new feature work, deferred to that engine's completion; for now a
  `db_engine=mariadb` consumer honestly reports `not written` in the handoff banner.

## [0.11.2] - 2026-10-29

An **operator-ergonomics** patch acting on third-party deployment feedback for
`v0.11.0` (gathered deploying an external project against thepudding on a throwaway
Proxmox instance). Three SVC-07 bring-up footguns that cost an outside operator a
long investigation — without changing SVC-07's functional behavior — are fixed as
spec'd bugfixes, each test-before-fix and offline-verified. The single
highest-leverage fix is the first: a `no_log` that blanketed the whole
orchestration wrapper hid the one secret-free error the operator needed. No secret
is ever surfaced, and no `no_log` / secret-hygiene control is removed or weakened —
the diagnostic is a static, secret-free pointer and the only new values threaded
are non-secret. Patch bump: diagnostics + ergonomics + docs, no change to the
provisioned OpenBao topology.

### Fixed

- **`no_log` hid the real error on orchestrated Phase-3 failures** (feedback §1;
  spec `fix-svc07-bootstrap-failure-diagnostics`): the orchestrator's Phase-3
  rescue only showed `{"censored": "...no_log: true..."}` and a generic "Phase 3
  failed", double-censoring the (secret-free) child error an operator needed. The
  single `fail` message now folds in a **static, secret-free pointer** — re-run
  with `-e svc07_debug_instrumentation=true` to capture the underlying child error
  to a `0600` `.svc07-task84-child.log`, and check `docker logs openbao-openbao-1`
  on the primary guest. Folded into the one play-level `fail` (not a separate
  `debug` task) to honor the thin-orchestrator invariant; full child detail stays
  behind the off-by-default `0600` instrumentation log, never raw child stdout
  (which can carry a token).
- **External-copy removal failed closed on the clean from-scratch path** (feedback
  §2; spec `fix-svc07-external-copy-removal-fresh-mint`): a genuine fresh-mint run
  (Bootstrap_Transit_Token minted **in-memory**, no external copy to remove)
  hard-failed at primary-bootstrap STEP-7 even though OpenBao was already healthy
  and the token already rotated into KV. A new role var
  `openbao_bootstrap_external_copy_expected` (default `true`) gates the outcome: a
  **success no-op** when no external copy exists (in-memory mint), the preserved
  **fail-loud** when a copy was actually supplied and can't be removed. The
  orchestrator sets the signal off the in-memory-mint discriminator and threads the
  dotenv path from the operator's single `cluster_env_file` — removing the hidden
  second `{{ playbook_dir }}/../../.env`. The "external copy must not outlive the
  KV copy" security invariant is fully preserved for the supplied-copy case.
- **Clean-slate needed an undocumented `-e svc07_proxmox_host=`** (feedback §3;
  spec `fix-svc07-clean-slate-proxmox-host-default`): the `svc07_clean_slate`
  branch hard-failed without an argument that appeared only in the error text, even
  though the Proxmox host LAN IP is already in the cluster env as
  `PROXMOX_HOST_LAN_IP`. The host is now **auto-defaulted** from the resolved
  cluster env (`TF_VAR_proxmox_host_lan_ip`) via a `no_log`
  `svc07_cluster_env_proxmox_host` bind folded into `svc07_effective_proxmox_host`
  (an explicit `-e svc07_proxmox_host=` override still wins when supplied; the
  fail-fast assert fires only when **both** sources are empty, naming both
  remedies). `INSTALL-RUNBOOK.md` §A.4 drops the now-optional argument and documents
  the residue reality — `pct destroy <vmid> --purge` already purges the OpenBao
  Raft/audit named volumes inside the LXC, and the SDN zone is a
  `platform-foundation` resource the platform clean-slate owns.

### Notes — deferred operator-feedback items (tracked, not in this release)

- **Feedback §4 — "deploy from a non-pristine host" story** is deferred to its own
  **feature** spec (not a bugfix): a fresh checkout has empty Terraform state and
  cannot see/adopt a host's pre-existing guests + SDN resources. A documented,
  idempotent "reset to from-nothing whatever the current state" / reconcile-reality
  entry point is a larger capability and will be specced separately.
- **Feedback §5 — smaller items:** §5.1 (one source of env truth) is substantially
  resolved by the §2 fix (orchestrated runs now use the single `cluster_env_file`;
  the repo-root `.env` remains only as a deliberate standalone-run fallback). §5.2
  (from-scratch preflight) is substantially met by the existing `svc07_preflight`
  role, which already fails fast before creating any guest on a missing/invalid env
  + token, Proxmox unreachable/auth failure, absent `p20` bridge, no resolvable
  datastore, and missing local prerequisites. §5.3 (ansible-core 2.21
  `INJECT_FACTS_AS_VARS` deprecation noise) is **deferred**: the clean config toggle
  would break 156 bare injected-fact references across 83 files, so silencing it
  properly is a whole-Ansible-tree `ansible_facts.*` migration warranting its own
  spec with full-suite verification — not an ergonomics patch.

## [0.11.1] - 2026-10-30

A CI offline-gate hardening patch (spec `ci-offline-gate-hardening`, an evolution
of `ci-offline-test-pipeline`). **Fixes a real coverage gap**: the
`terraform:fmt-validate` job validated a hand-maintained hardcoded roots list that
had silently never `validate`-checked three roots —
`infra/projects/svc-17-18-observability` (since v0.10.0),
`infra/projects/dronefleet` and `infra/projects/dronefleet/db` (v0.11.0). Replaced
the list with automatic **Root_Discovery** so every root (and any future root) is
validated with no pipeline edit; the first green run surfaced latent
`terraform validate` warnings in `dronefleet/db` that CI had never shown. Also adds
a documented, drift-guarded set of local **Test_Slices** for `infra/tests` so the
64-file tree can be run offline within the routine command budget. Patch bump:
additive CI/verification hardening + docs, no runtime or service behavior change.

### Fixed
- **CI `terraform validate` coverage gap** (spec `ci-offline-gate-hardening`,
  Problem 1): `.gitlab-ci.yml`'s `terraform:fmt-validate` validated a hardcoded
  six-root list, silently skipping `svc-17-18-observability`, `dronefleet`, and
  `dronefleet/db`. A new pure-stdlib `scripts/ci/discover_tf_roots.py` discovers
  every Terraform root under `infra/` by the committed `backend`-block marker
  (comment-robust, nested roots kept, fail-loud on zero roots); a new
  `discover:tf-roots` CI job emits the stable-sorted list as an artifact and
  `terraform:fmt-validate` (`needs:` it) validates each discovered root. A
  newly-added root is now `validate`-checked with no `.gitlab-ci.yml` edit. The
  per-root `init -backend=false -input=false`, `fmt -check -recursive`, and the
  accumulate-don't-stop-at-first-failure loop are unchanged. CI-verified: the gate
  now logs `--- terraform validate <root> ---` for all nine roots, surfacing
  previously-hidden `dronefleet/db` validation warnings.

### Added
- **Local `infra/tests` Test_Slices** (spec `ci-offline-gate-hardening`,
  Problem 2): `infra/tests/slices.py` defines a drift-guarded partition of the
  `infra/tests` tree into named slices, each runnable offline within the ~120s
  routine command budget (the single inherently-slow
  `test_offline_plan_preservation.py` is isolated in its own `plan-preservation`
  slice). `infra/tests/test_slice_completeness.py` enforces the invariant that the
  slice union equals exactly the on-disk `test_*.py` set (no file unassigned, no
  stale entry, no empty slice), so adding a test without slotting it fails offline.
  CI is unchanged — the `pytest:infra` job still runs the whole tree in one
  invocation; the slices are a local-only convenience. Documented in
  `docs/TESTING.md` ("Local slices for `infra/tests`").

### Changed
- **`testing-strategy.md`** — "Offline gate — how CI runs it" now states CI
  `terraform validate` coverage is **Root_Discovery**-driven (not a hardcoded
  list); the runtime-signal note points at the documented Test_Slice mechanism as
  the reproducible within-budget way to run `infra/tests` offline. Cross-references
  `ci-offline-test-pipeline` and the new `ci-offline-gate-hardening` spec.

## [0.11.0] - 2026-10-30

The **per-project consumer path** lands and is proven end-to-end on the throwaway
cluster: a project declares the catalog services it consumes in a
`consumer-manifest.yml`, and the manifest-driven `project-consumer-bootstrap.yml`
orchestrator wires them by COMPOSING the existing per-service onboarders — never
reimplementing them. Three feature specs make this real: **OpenBao workload
AppRole auth** (`openbao-workload-auth`), **ZITADEL SPA/PKCE + two-client
onboarding** (`zitadel-spa-pkce-onboarding`), and the **consumer onboarding
orchestrator + per-project SVC-01 consumer root** (`project-consumer-onboarding`).
A full live acceptance for the `dronefleet` project — a dedicated SVC-01 DB on its
own VLAN 100 coexisting with the shared services on VLAN 20, the OpenBao isolation
triple, a workload AppRole, and a two-client SSO org (public SPA + API) in one
ZITADEL org/project — completed `failed=0`. Seven correctness fixes surfaced by
that live acceptance also land, each fixed in its own spec (never hand-patched).
Minor version bump: all additive (the per-project consumer vertical slice + its
onboarders) plus fixes — no breaking changes. The implemented-services set is
unchanged (SVC-01/06/07/09 + SVC-17/18 + platform prerequisites); this release
adds the per-project CONSUMER path on top of them.

### Added
- **Consumer onboarding orchestrator + per-project SVC-01 consumer root** (spec
  `project-consumer-onboarding`): a per-project PostgreSQL guest on the project's
  OWN VLAN (100+) via the `db/` SVC01_Consumer_Root, plus the manifest-driven
  `ansible/playbooks/project-consumer-bootstrap.yml` 4-phase orchestrator that
  reads a project's `consumer-manifest.yml` and wires its declared DB + SSO +
  secrets by COMPOSING the per-service onboarders (feature-gated per manifest
  block, idempotent/resumable). Ships `scripts/installer/consumer_manifest.py`
  (pure-Python schema validator) and the `dronefleet` scaffold project
  (VLAN 100) with its `INSTALL-RUNBOOK.md`. The first per-project-VLAN SVC-01
  consumer; live-validated end-to-end on the throwaway cluster.
- **OpenBao workload AppRole auth path** (spec `openbao-workload-auth`): the
  `openbao_workload_approle` onboarder mints `auth/approle/role/<slug>-workload`
  bound to `[policy-<slug>]` with manifest-driven TTLs, plus the agent-side
  AppRole login/credential-fetch role, handing the `role_id`/`secret_id` off over
  the PF FR-8 first-secret channel (0600 host file or GitLab CI/CD variable). The
  workload fetches its DB credential + OIDC client secret from OpenBao via its own
  Agent/AppRole at container start — never a plaintext secret in a repo.
  Live-validated.
- **ZITADEL SPA/PKCE + two-client onboarding** (spec
  `zitadel-spa-pkce-onboarding`): the `zitadel-org-provision` role +
  `zitadel_provision.py` helper now onboard MULTIPLE app registrations of multiple
  types (public SPA with PKCE + `NONE` auth, and an API resource server) in ONE
  org/project in a single run, via the `zop_app_registrations` list — a superset
  of the legacy single confidential-web `<slug>-webapp` default (preserved for an
  empty list). Live-validated.

### Fixed
- **Consumer manifest → role app_type/auth_method vocabulary gap** (spec
  `fix-consumer-manifest-app-type-mapping`): `consumer_bootstrap` STEP 4 now maps
  the manifest's descriptive vocabulary (`public-spa`/`confidential-web`/`api`,
  `none`/`basic`/`jwt-profile`) to the `zitadel-org-provision` role's short forms
  (`spa`/`web`/`api`, `none`/`basic`/`jwt`) at the composition boundary — a
  single-source-of-truth mapping with a fail-closed per-entry assert — instead of
  passing the descriptive values through untranslated (which the role rejected
  `unrecognized app_type 'public-spa'`). Manifest schema and role accepted-set
  unchanged; `name`/`redirect_uris` preserved. Live-caught, live-validated.
- **ZITADEL org-provision production-path TLS verification** (spec
  `fix-zitadel-org-provision-production-path-insecure-tls`): the production
  (control-node → Traefik HTTPS) helper invocation now appends a gated
  `--insecure` (new `zop_base_url_tls_skip_verify`, default true for the
  self-signed `traefik_tls_self_signed` mock reality, flip to false once SVC-08 /
  Let's-Encrypt real certs land) so SSO onboarding no longer fails
  `CERTIFICATE_VERIFY_FAILED` against Traefik's self-signed mock cert. The
  dev-guest HTTP path and the helper are unchanged. Live-caught, live-validated.
- **SVC-06 clean-slate OpenBao provision_token residue** (spec
  `fix-svc06-clean-slate-provision-token-residue`): a SVC-06 clean-slate now
  clears the stale ZITADEL `provision_token` FIELD from OpenBao (a field-scoped
  `bao kv patch` — the co-resident `masterkey` and the sibling backing-DB
  `app_password` are left intact, NEVER a whole-entry delete), gated on OpenBao
  reachability with a de-masked failure. Without this, a clean-slate left the
  prior instance's token in OpenBao (a different, untouched guest) and
  zitadel-server's absolute persist idempotency refused to replace it on the next
  re-bootstrap, so a consumer reading it got HTTP 401 `Errors.Token.Invalid`. Now
  the re-bootstrap persists a fresh, coherent PAT. Live-caught, live-validated
  (masterkey confirmed 32 bytes intact after the clear).
- **SVC-06 clean-slate backing-DB residue** (spec
  `fix-svc06-clean-slate-backing-db-residue`): the backing-DB identity
  (`svc06_db_vmid`/`svc06_db_project_slug`/`svc06_db_vlan_id`) is hoisted to
  play-level `vars` so it is visible on the `clean_slate=true` branch (it was only
  in `svc06_provision/defaults`, unloaded on that branch, so VMID 1102 was never
  destroyed), plus a hardened empty-baseline gate (pre-survivor assert + whole-
  token `select('in', stdout.split())`). Live-caught, live-validated.
- **Composed OpenBao onboarder primary delegation** (spec
  `fix-composed-openbao-onboarder-primary-delegation`): `openbao_project_onboard`
  and `openbao_workload_approle` now carry a `delegate_to` ternary on every
  `docker exec`/`cp` task so that when composed on `hosts: localhost` they reach
  the OpenBao primary over SSH (instead of running on the control node →
  `No such container`); the empty default preserves the standalone run-in-place
  behavior byte-for-byte. Live-caught, live-validated.
- **Composed workload-cred handoff writable path** (spec
  `fix-composed-workload-creds-dir-writable-path`): the composed
  `openbao_workload_approle` file-channel handoff writes the workload credentials
  under `$HOME/.openbao-workload/<slug>` owned by the invoking user (not the
  standalone role's `/etc/openbao-workload/<slug>` + root), so the unprivileged
  control-node consumer run can write them. Live-caught, live-validated.
- **SVC-01 per-instance local Terraform state** (spec
  `fix-svc01-local-backend-per-instance-state`): the SVC-01 local backend path is
  now per-instance (`<svc01_state_name>.tfstate`) so two SVC-01 instances (the
  shared-zitadel backing DB and a per-project consumer DB) do not share one state
  file — honoring one-state-per-service.

### Changed
- **README** — the per-project consumer-onboarding row in the implemented-paths
  index is updated to reflect the end-to-end live validation (two-client SSO +
  workload AppRole + per-project-VLAN DB coexistence proven, not merely built).

## [0.10.0] - 2026-10-28

The fifth implemented service lands: **SVC-17/18 (Prometheus + Grafana + Loki
observability)** on three VLAN-20 LXC guests, wiring a v1 scrape set across the four
already-built services at `up==1`. Alongside it, **cross-guest Traefik ingress is
generalized** — each HTTP backend on a separate guest from Traefik now renders and
delegate-copies its own file-provider static route (ADR-0018), converting SVC-06
(ZITADEL, h2c) and SVC-07 (OpenBao, https) onto the mechanism and completing the
http/https/h2c three-scheme set without Docker Swarm. A single authoritative
**dependency-ordered all-services from-scratch walkthrough + reverse-order teardown**
is added to `docs/TESTING.md` and proven live on the throwaway cluster. Six
correctness fixes surfaced by that from-scratch validation also land. Minor version
bump: all additive (one new implemented service, one new cross-cutting ingress
feature, new operator docs) plus fixes — no breaking changes. This release brings the
implemented-services set to SVC-01/06/07/09 + SVC-17/18 + platform prerequisites.

### Added
- **SVC-17/18 — Observability stack (Prometheus + Grafana + Loki)** (spec
  `svc-17-18-observability`, ADR-0017): the shared metrics/dashboards/logs stack on
  THREE VLAN-20 LXC guests (Prometheus+Alertmanager, Grafana, Loki) at
  Host_Index_Authority indices 8/9/10 (`10.0.20.18`/`.19`/`.20`). Prometheus with a
  30-day local TSDB + `file_sd`-generated scrape targets; Grafana fronted by Traefik;
  Loki + Promtail shipping fleet-wide logs; node_exporter/cAdvisor fleet exporters. The
  v1 scrape set wires up the four already-built services (SVC-01/06/07/09) at `up==1`.
  Ships three PERMANENT default-off mock stand-ins (Grafana OIDC until a client is
  registered in SVC-06; self-signed TLS until the SVC-08 CA; GPU `dcgm-exporter` until
  an SVC-23 GPU host) that fail closed when off. Own Terraform root +
  `svc-17-18-bootstrap.yml` 4-phase orchestrator + `svc-17-18-health.yml` +
  `INSTALL-RUNBOOK.md`. Live-validated on the throwaway cluster.
- **ADR-0017**
  (`.kiro/decisions/0017-svc-17-18-three-lxc-split-and-mock-flip-convention.md`): the
  three-LXC split (not the catalog's one-VM) honoring the host-index ledger, the
  per-slot svc_code split (svc17 prometheus/grafana, svc18 loki), and the three
  default-off mock-to-real flip convention.
- **Cross-guest Traefik ingress via file-provider static routes** (specs
  `traefik-cross-guest-ingress`, `svc-07-cross-guest-ingress`,
  `svc-06-cross-guest-ingress`, ADR-0018): each HTTP backend on a SEPARATE guest from
  Traefik now renders its own Route_Fragment (one `http.routers` + one `http.services`
  pointing at the backend's VLAN-20 `IP:port`) and delegate-copies it onto the Traefik
  guest's file-provider dir — solving cross-guest discovery (a host-local `edge` Docker
  network cannot span guests) WITHOUT Docker Swarm (rejected: violates the Compose-only
  constitution). SVC-07 OpenBao (verified https backend) and SVC-06 ZITADEL (h2c
  backend) converted to this mechanism, completing the http/https/h2c three-scheme set.
  `integration-boundaries.md` §1 clarified: a VLAN-20-internal port bound to the
  backend's own VLAN-20 IP and consumed only by Traefik is NOT a second ingress.
  Live-validated.
- **ADR-0018**
  (`.kiro/decisions/0018-traefik-cross-guest-ingress-via-file-provider-static-routes.md`):
  the file-provider static-route mechanism + the §1 clarification; Docker Swarm overlay
  rejected.
- **All-services provision walkthrough** (spec `all-services-provision-walkthrough`): a
  single authoritative dependency-ordered from-scratch bring-up + reverse-order
  teardown of every implemented service in `docs/TESTING.md` (platform-foundation →
  SVC-07 → SVC-09 → SVC-06 incl. its backing SVC-01 → SVC-17/18), each step
  tier-annotated and linking its INSTALL-RUNBOOK, proven live on the shrimp throwaway
  cluster. Documents the two default-off dev mocks required pre-SVC-06/pre-SVC-08 and
  the OpenBao-admin-token resolution. The README roadmap is reconciled with the box,
  and the walkthrough is cross-linked from the SVC-01/06/09/17-18 runbooks.

### Changed
- **`integration-boundaries.md` §1** clarified (not rewritten) per ADR-0018: a
  VLAN-20-internal backend port bound to the backend's own VLAN-20 IP and consumed only
  by Traefik is the same private-VLAN-bound-port exception the fleet exporters and Loki
  already use — Traefik stays the sole LAN-facing ingress.
- **SVC-01 / SVC-17/18 OpenBao admin-token resolution** now resolves
  `OPENBAO_ADMIN_TOKEN` process-env → cluster-env-file (so the one-command bring-up
  works without a manual export); SVC-06 still reads it from the process env only.
  `docs/TESTING.md`'s prerequisite + the SVC-01 install runbook are updated to the
  accurate per-service picture.

### Fixed
- **SVC-01 cold-first-run DB-install diagnosability** (spec
  `fix-svc01-db-install-first-run-transient`): the investigation DISPROVED a suspected
  cold-start "transient" (a clean sanctioned-path run converges first-try); the real
  defect was that a wired-but-empty `OPENBAO_ADMIN_TOKEN` failed inside a `no_log`
  Phase-3 step with a generic censored error. Fixed with a fail-fast preflight gate
  (names the var + remedy, secret-free) + a cluster-env-file token fallback, plus a
  fail-fast on an empty `project_slug`. Live-validated; offline guard test added.
- **SVC-17/18 scrape-target multi-inventory discovery + `__param_format` template bug**
  (spec `fix-obs-scrape-targets-multi-inventory`): the configurator now merges every
  generated inventory as SEPARATE `-i` flags so the V1 scrape-set service_role groups
  are visible. Live-validated.
- **SVC-17/18 AC-3 V1_Scrape_Set `up==1`** (spec `fix-obs-ac3-targets-up`): the four
  built services scraped at `up==1` (traefik + zitadel + openbao TLS). Live-validated.
- **SVC-17/18 one-command bring-up OpenBao admin-token bridging** (spec
  `fix-obs-bootstrap-first-run-transient`): the one-command flow bridges
  `OPENBAO_ADMIN_TOKEN` from the cluster env file (previously the child received an
  empty token → delegated `bao kv put` 403). Live-validated.
- **SVC-07 OpenBao `:8200` metrics port-publish** (spec
  `fix-svc07-openbao-metrics-port-publish`): decoupled the metrics port-publish from
  the edge path (AC-3 4/4). Live-validated.
- **SVC-06 org-provision `delegate_to` crash + homelab guest-run path wiring** (spec
  `fix-svc06-org-provision-delegate-to-crash`): fixed. Live-validated.

### Known limitations
- SVC-17/18's Grafana OIDC (SVC-06 client), real TLS (SVC-08 CA), and GPU metrics
  (SVC-23) remain default-off mocks until those dependencies land — by design,
  fail-closed when off.
- SVC-06 still reads `OPENBAO_ADMIN_TOKEN` from the process env only (no
  cluster-env-file fallback yet); its from-scratch bring-up requires the token
  exported.
- Onboarding a sample project (dronefleet/VLAN 100) with a standalone per-project
  SVC-01 is deferred to a future spec (no existing root wires a per-project VNet);
  SVC-01 is validated here via the ZITADEL backing DB.

## [0.9.0] - 2026-10-22

The first substantive feature release since v0.7.x: it stands up **three new
implemented services** — **SVC-09 (Traefik reverse proxy)**, **SVC-01 (PostgreSQL)**,
and **SVC-06 (ZITADEL identity provider)** — adds an **automated offline CI
test/lint gate**, and completes the SVC-06 bring-up end-to-end so a from-scratch
install onboards its first org with **no human-minted token**
(`svc06-org-provision-token-wiring`, ADR-0016). Three correctness fixes surfaced
by the all-services from-scratch validation also land
(`fix-vlan-host-index-collision` / ADR-0015,
`fix-svc07-clean-slate-terraform-data-residue`,
`fix-svc06-zitadel-db-app-password-mismatch`). SVC-07 and the platform
prerequisites were already released; this release brings the implemented-services
set to SVC-01/06/07/09 + platform prerequisites. Minor version bump: all additive
(new services, new CI gate, new feature) plus fixes — no breaking changes.

### Added
- **SVC-09 — Reverse proxy (Traefik)** (spec `svc-09-reverse-proxy`, ADR-0013): the
  shared HTTP/HTTPS ingress + TLS-termination edge on one LXC — a `traefik_install`
  role with a static `traefik.yml` (web/websecure entrypoints, internal metrics,
  `exposedByDefault: false`, read-only Docker socket, HTTP→HTTPS redirect), Docker-label
  backend auto-discovery, a persistent `acme` volume, and ownership of the real
  external `edge` Docker network. Ships two PERMANENT default-off mock stand-ins for
  its not-yet-built dependencies — self-signed TLS (SVC-08 CA) and a dashboard with
  forward-auth disabled (SVC-06 SSO) — that fail closed when off and flip to the real
  path once the dependency lands. Terraform root `infra/projects/svc-09-reverse-proxy/`
  (own state, `prevent_destroy` acme seatbelt) + `INSTALL-RUNBOOK.md`. Live-validated.
- **SVC-01 — SQL database (PostgreSQL)** (spec `svc-01-sql-database`): a
  dedicated-per-project `postgres:17` + `postgres_exporter` stack, delivered as a
  REUSABLE Terraform root (per-slug state) and a `postgres-server` Ansible role behind
  a thin `svc-01-bootstrap.yml` 4-phase orchestrator parameterized by `project_slug`.
  Least-privilege per-project app role, per-flag pgvector/PostGIS/TimescaleDB, nightly
  `pg_dump` backup, and all credentials stored in OpenBao. A `mariadb-server` skeleton
  is selectable via `db_engine` (strict-EU alternative). `INSTALL-RUNBOOK.md`.
  Live-validated on the throwaway cluster.
- **SVC-06 — Identity provider (ZITADEL)** (spec `svc-06-identity-provider`,
  ADR-0014): the shared OIDC/SAML SSO backbone — one ZITADEL LXC (image `v4.18.0`) on
  VLAN 20 fronted by Traefik, backed by its OWN dedicated SVC-01 PostgreSQL instance;
  masterkey + OIDC client secrets held only in OpenBao; idempotent per-project
  org/OIDC-app onboarding via a pure-Python management-API helper. Ships two PERMANENT
  default-off mocks (self-signed TLS, placeholder `edge` network) for dev/offline
  targets. Stood up end-to-end on the throwaway cluster (OIDC discovery HTTP 200,
  issuer `https://auth.platform.example.test`). `INSTALL-RUNBOOK.md`.
- **Automated offline CI test/lint gate** (spec `ci-offline-test-pipeline`): a
  `.gitlab-ci.yml` that runs the offline verification as a BLOCKING gate on every MR
  to `main` (and on `main` after merge) — the four pytest roots as SEPARATE invocations
  (same-named `conftest.py` collision), `yamllint`, `ansible-playbook --syntax-check`,
  and `terraform fmt -check` + `validate` (`-backend=false`, never touching remote
  state). Offline by construction (`pytest.ini` `-m "not requires_infra"`); the
  live/`requires-infra` tier is excluded. The two branch-context meta-tests
  (`scope_guard`, `no_pre_existing_test_fails`) are deselected only on MR/feature
  pipelines and run in full on `main`. Toolchain pinned (Python 3.12 + `requirements.txt`,
  Ansible + Galaxy collections, pinned Terraform). This is the automated realization of
  the offline gate that `testing-strategy.md`'s trip-wire flagged as warranted.
- **SVC-06 zero-human-token org-provision** (spec `svc06-org-provision-token-wiring`,
  ADR-0016): ZITADEL seeds a dedicated `provision-sa` machine user and emits its
  PAT at first-init; `zitadel-server` stores it in OpenBao
  (`secret/proj-shared-zitadel/zitadel` field `provision_token`,
  gen-once/read-back mirroring the masterkey); `zitadel-org-provision` reads it
  from OpenBao by default, with the `ZITADEL_PROVISION_TOKEN` env override
  preserved for manual/CI. A from-scratch bring-up onboards the first org + OIDC
  app with no human-minted token; an idempotent re-run never re-mints. New
  `infra/tests/test_svc06_provision_token_wiring.py`. Live-validated on the
  throwaway cluster.
- **ADR-0016**
  `.kiro/decisions/0016-zitadel-provisioning-token-is-instance-scoped-by-necessity.md`
  (+ project-constitution Decision Log row): the provisioning PAT is
  `IAM_OWNER`-scoped by ZITADEL necessity — creating a new org is instance-level,
  no narrower grant exists, and FirstInstance has no narrower option. Blast radius
  bounded by a dedicated non-human machine user + a bounded `Pat.ExpirationDate` +
  OpenBao-only storage + `no_log` + emit-file scrub.
- **Implemented-services index + CHANGELOG** updated for the newly-shipped
  SVC-01/06/09 (and the token-wiring feature): the `docs/README.md` index lists all
  four implemented services, each linking its `INSTALL-RUNBOOK.md` and spec per
  `structure.md` (the root README already listed them).
- **Per-VLAN host-index ledger** `infra/platform-foundation/host-indices.yaml`
  (ADR-0015) documented in the platform-foundation README.

### Changed
- **`scripts/installer/zitadel_provision.py`** — switched to the ZITADEL v4
  organization API paths (`/v2/organizations`, `/v2/organizations/_search`; the old
  `/management/v1/orgs` returns 404 on v4.18.0), plus non-secret
  `--host-header`/`--insecure` dev-transport knobs (the access token still travels
  only in the child-process env, never argv). The production Traefik path is
  unchanged.
- **Documentation** — the `docs/README.md` implemented-services index is completed
  and its topology diagram IP corrected (ZITADEL `10.0.20.15`, not `.10`);
  `docs/TESTING.md` "where to go deeper" extended to the SVC-01/06/09 runbooks plus
  a zero-human-token note; the root README SVC-06 row notes the no-human-token
  onboarding.

### Fixed
- **SVC-06 ZITADEL backing-DB SASL auth (28P01)** (spec
  `fix-svc06-zitadel-db-app-password-mismatch`): `svc06_openbao_addr` defaulted to
  `""`, disabling the whole OpenBao credential handoff while SVC-01 still set a
  random `shared_zitadel_app` role password — ZITADEL then presented an empty
  password and crash-looped. Fixed by defaulting `svc06_openbao_addr` to the
  OpenBao primary `10.0.20.10` at all three layers, plus a fail-fast in
  `zitadel-server` when OpenBao is wired but the password read is empty.
  Live-validated.
- **Service clean-slate left `terraform_data` residue in state** (spec
  `fix-svc07-clean-slate-terraform-data-residue`): a reported-clean service
  clean-slate left non-guest `terraform_data` resources (the host-index
  ledger-check + `input_guards` anchors) in Terraform state, so the platform
  halt-before-fabric check correctly refused teardown and forced a manual
  `terraform state rm`. Fixed with a provider-free full-state sweep + a tightened
  empty-baseline gate across the svc07/svc09/svc01/svc06 clean-slate roles.
  Live-validated.
- **VLAN-20 host-index/IP collision** (spec `fix-vlan-host-index-collision`,
  ADR-0015): SVC-07's OpenBao primary and SVC-09's Traefik both defaulted to
  `host_index = 0` → both `10.0.20.10`, so Traefik was unreachable when
  co-deployed. Fixed with a committed per-VLAN host-index ledger
  (`host-indices.yaml`) feeding a `proxmox-compute` plan-time uniqueness
  precondition; SVC-09 moved to `host_index = 2` (`10.0.20.12`). General to every
  multi-root-per-VLAN subnet. Live-validated: all five VLAN-20 guests on distinct
  IPs.

### Known limitations
- The SVC-06 provisioning token is `IAM_OWNER`-scoped by ZITADEL necessity
  (ADR-0016) — a leaked token is instance-admin-capable until its PAT expiry;
  mitigated by bounded expiry (operator-shortenable), OpenBao-only storage, and a
  dedicated non-human identity.

## [0.8.0] - 2026-10-01

A **documentation-only** release that polishes the Developer-B front-door
`README.md` ahead of making the repository public. Minor version bump: no code,
provisioning, Ansible, or runtime behavior changes, and no breaking changes — the
bump reflects the substantive rework of the public entry point, not an API change.

### Changed
- **README overhaul for the public launch.** Reworked the accessible front-door
  README: added a table of contents; reframed "cluster" as "Proxmox instance" and
  added an explicit definition of a **project** (your own custom-developed software
  deployed on the same instance); sharpened the "proof is in the deployment"
  framing (build against real, already-deployed services from day one, not mocks);
  expanded the VLAN table with subnet and example-address columns; added an
  **"Addressing by example"** table (how `svc01-100-01` / `10.0.100.10` is derived)
  and a **"How Terraform keeps projects apart"** roots-and-state explainer using an
  apartment-building analogy; and removed the maintainer-oriented "Development"
  section from the consumer front door (the in-depth guidance remains in
  `docs/README.md`).
- **Contributing / mirror positioning updated.** The note now states the primary
  repository at `git.xenopz.com` is **private**, so merge requests are not accepted
  yet, while still welcoming contributions via `CONTRIBUTING.md`.
- **Link + convention integrity preserved.** The implemented-services index keeps
  its **Spec** column (platform prerequisites and SVC-07 each link both their
  `INSTALL-RUNBOOK.md` and their `.kiro/specs/` directory, per `structure.md`); the
  Documentation table's testing-guide link was corrected to `./docs/TESTING.md` and
  the maintainer-README pointer (`./docs/README.md`) re-added. The offline
  link-integrity test (`infra/tests/test_accessible_root_readme_links.py`) covers
  all of this and passes.

### Notes
- One human follow-up the offline test cannot assert: eyeball the GitHub render to
  confirm the `<picture>` light/dark logo switch and the Mermaid diagrams display
  correctly before publishing. Both degrade gracefully on renderers lacking
  support (single-logo `<img>` fallback; Mermaid renders as fenced text).

## [0.7.6] - 2026-10-01

A **documentation-only** release. It restructures the repository's front door so
the public GitHub release mirror leads with an accessible, consumer-oriented
(Developer-B) README, while the in-depth maintainer (Developer-A) documentation
is preserved under `docs/`. No code, provisioning, Ansible, or runtime behavior
changes; no breaking changes; no architectural-boundary or security-posture
changes.

### Added
- **Accessible Developer-B root `README.md` ("The Pudding").** A new front-door
  README aimed at platform consumers landing on the read-only GitHub release
  mirror: what the platform is, a quick-start path (offline + `requires-infra`
  command blocks), an at-a-glance architecture with a Mermaid topology diagram,
  the Tier-1 roadmap, a documentation map, and release-mirror positioning that
  routes development/issues/MRs to the primary repository. It retains the
  implemented-services index (platform prerequisites + SVC-07), each entry linking
  its `INSTALL-RUNBOOK.md` and its spec directory, and references light/dark logo
  assets under `docs/assets/`.
- **Offline link-integrity test** (`infra/tests/test_accessible_root_readme_links.py`,
  12 checks) as the automated evidence for the restructure: file/asset presence,
  `docs/` path prefix-disjointness, intra-repo link + image + anchor-fragment
  resolution (GitHub slugification; external hosts skipped), no-links-into-the-
  staging-bundle, doctest-tier annotation coverage with the two bring-up blocks
  tagged `requires-infra`, implemented-services-index link integrity, and a
  documentation-only git-diff scope guard. Spec:
  `.kiro/specs/accessible-root-readme/`.

### Changed
- **Developer-A documentation relocated into `docs/`.** The previous root
  `README.md` → `docs/README.md` and the root `TESTING.md` → `docs/TESTING.md`,
  with every repository-root-relative link re-prefixed so it still resolves from
  the new depth, and the mutual README↔TESTING links kept as same-folder links.
  Content is otherwise preserved verbatim. The new root README links to both via
  `./docs/README.md` and `./docs/TESTING.md`.
- **Staging bundle removed.** The `The Pudding GitHub README bundle/` staging
  folder was deleted after its README basis and logo assets were extracted to
  their authoritative locations, leaving a single source of truth for the front
  door.

### Notes
- One human follow-up the offline test cannot assert (recorded in the spec's
  `validation.md`): eyeball the GitHub render to confirm the `<picture>`
  light/dark logo switch and the Mermaid diagrams display correctly. Both degrade
  gracefully (single-logo `<img>` fallback; Mermaid renders as fenced text) on
  renderers lacking support.

## [0.7.5] - 2026-10-01

First substantive release since v0.7.0 (v0.7.1–v0.7.4 were no-op webhook-test
tags with identical trees). This is a **patch** release: two Ansible bug fixes in
the SVC-07 OpenBao bring-up plus a large, honest **validation/documentation
reconciliation** — the live acceptance evidence for the SVC-07 end-to-end
from-scratch milestone and its supporting fixes was captured from real
throwaway-cluster runs and recorded across the affected specs, and the spec task
lists were reconciled to match what is actually on `main`. No feature additions,
no breaking changes, no architectural-boundary or security-posture changes.

### Fixed
- **Unsealer readiness probe crashed on empty `bao status` output.** The
  `openbao_init_unseal` role's readiness/JSON-probe expressions used the
  empty-stdout-unsafe Jinja idiom `... | trim | first`, which raises
  `No first item, sequence was empty` on an empty/transient `bao status` body
  (including when `-tls-skip-verify` is omitted against a self-signed cert and the
  TLS error goes to stderr) — aborting the `until` poll instead of retrying.
  Replaced with the empty-safe slice `(... | trim)[:1]` at all 8 readiness/
  status/mounts probe sites in `unsealer_bootstrap.yml`, with a new offline
  regression guard (`tests/installer/test_unsealer_readiness_empty_stdout_guard.py`).
  Behaviour is preserved for every non-empty JSON body; only the empty case now
  retries rather than crashing. Spec:
  `.kiro/specs/fix-svc07-unsealer-readiness-empty-stdout/`.
- **`openbao_init_unseal` sysctl task used the wrong collection FQCN.** Corrected
  to resolve from the pinned `ansible.posix` collection, guarded by the
  `ansible-lint fqcn[canonical]` rule. Spec:
  `.kiro/specs/fix-openbao-sysctl-posix-collection/`.

### Changed
- **Validation evidence + spec task-list reconciliation (no behavior change).**
  Live acceptance from throwaway-cluster runs was recorded, and task lists closed
  to match `main`, across: the Terraform→Ansible handoff (`terraform-ansible-handoff`,
  live provision→generate→configure, Req 6.1–6.3); the SVC-07 automated installer
  from-scratch acceptance (`svc-07-automated-installer`); the primary health-check
  reachability and recreate-churn milestone (`fix-svc07-primary-health-check-reachability`,
  `fix-svc07-primary-recreate-churn` — `docker events` no-post-bootstrap-recreate
  proof); the live-apply backend-init fix (`fix-live-apply-backend-init`); the SDN
  privilege model per ADR-0001 (`fix-sdn-privilege-model`); the SDN NIC double-tag
  fix (`fix-svc07-sdn-nic-double-tag`); the unsealer bootstrap delegation with the
  bug-#9 end-to-end closure (`svc07-unsealer-bootstrap-delegation`); OpenBao swap
  hardening per ADR-0006 (`fix-openbao-swap-hardening`, live unprivileged-LXC init
  re-test); the cluster-env quote-stripping and endpoint-path installer fixes
  (`fix-cluster-env-quote-stripping`, `fix-cluster-env-endpoint-path`); the
  per-host Docker install model per ADR-0003 (`lxc-docker-base-template`, live
  P1/P2); the agent live-test authorization gate (`agent-live-test-authorization`);
  the installer simplification (`svc07-installer-simplification`); and the
  provision-then-test documentation navigation (`docs-provision-then-test-navigation`).
- **Known residual (documented, not blocking):** the live idempotent-re-run
  (`changed=0` against an already-converged cluster) is deferred — the SVC-07
  orchestrator re-run fail-closes by design on an already-initialised unsealer
  without a supplied `OPENBAO_BOOTSTRAP_TRANSIT_TOKEN`; the structural idempotency
  gate is offline-verified. Recorded in the affected specs' `validation.md`.

## [0.7.4] - 2026-11-06

Maintenance release with **no code, documentation, or behavior change** since
v0.7.3. Cut solely to emit another release/tag event for verifying the project's
release webhook integration. The tree is identical to v0.7.3 apart from this
changelog entry.

### Changed
- Nothing functional. This is a no-op release used to trigger and validate the
  release webhook; if you are on v0.7.3 there is nothing to upgrade for.

## [0.7.3] - 2026-11-06

Maintenance release with **no code, documentation, or behavior change** since
v0.7.2. Cut solely to emit another release/tag event for verifying the project's
release webhook integration. The tree is identical to v0.7.2 apart from this
changelog entry.

### Changed
- Nothing functional. This is a no-op release used to trigger and validate the
  release webhook; if you are on v0.7.2 there is nothing to upgrade for.

## [0.7.2] - 2026-11-06

Maintenance release with **no code, documentation, or behavior change** since
v0.7.1. Cut solely to emit a second release/tag event for verifying the project's
release webhook integration. The tree is identical to v0.7.1 apart from this
changelog entry.

### Changed
- Nothing functional. This is a no-op release used to trigger and validate the
  release webhook; if you are on v0.7.1 there is nothing to upgrade for.

## [0.7.1] - 2026-11-06

Maintenance release with **no code, documentation, or behavior change** since
v0.7.0. Cut solely to emit a release/tag event for verifying the project's release
webhook integration. The tree is identical to v0.7.0 apart from this changelog
entry.

### Changed
- Nothing functional. This is a no-op release used to trigger and validate the
  release webhook; if you are on v0.7.0 there is nothing to upgrade for.

## [0.7.0] - 2026-11-06

Adds **Platform Install Simplification** — the post-v1 milestone that reduces the
from-nothing platform bring-up, as experienced by a platform user (Developer B),
to a minimal, documented command set: a **guided config-authoring wizard** plus a
**two-command** bring-up shape, without weakening any architectural boundary,
security posture, or the agent-live throwaway-guard flow. The core design decision
(ADR-0012) is an **author-then-apply** split: interactive prompting is confined to
a single up-front, non-cluster-mutating config-authoring step that produces/
validates the env file and STOPS; the automation phase stays prompt-free,
file-driven, and fail-closed at preflight, and the env file remains the single
source of truth (a fully non-interactive hand-edit / pre-provisioned-file path
stays first-class). Validated by the full offline suite; no live acceptance was
required (the wizard is non-mutating and offline-testable, and the two-command
shape reuses bring-up logic already live-validated by v0.5.0/v0.6.0). Spec:
`.kiro/specs/platform-install-simplification/`.

### Added
- **Guided env-fill wizard** `scripts/installer/cluster_env_wizard.py` — reuses
  `cluster_env.py`'s `SCHEMA` + `validate()` (no schema duplication), prompts for
  the non-secret cluster parameters and writes them to the gitignored env file at
  mode 0600, validates the result, and stops. Invoked by absolute venv path; it
  performs no host/API/Terraform mutation and triggers no bring-up. Offered as one
  way to author the env file — hand-editing or a pre-provisioned file remains
  first-class.
- **Admin-credential hygiene** — the admin bootstrap credential is prompted
  NO-ECHO (`getpass`), held in memory only, and NEVER written to disk or echoed;
  only the least-privilege minted `terraform@pve` token is persisted (0600), by
  the existing identity phase.
- **ADR-0012** `.kiro/decisions/0012-config-authoring-step-permitted-outside-the-prompt-free-automation-phase.md`
  (+ project-constitution Decision Log row) recording the scoped `service-installer.md`
  §2.2 relaxation with invariants I1 (single source of truth) and I2
  (author-then-apply separation).
- **Open-source distribution classification** recorded in `project-constitution.md`
  (previously absent), noting the hybrid self-hosted/internally-operated posture.
- **README platform-user Quickstart** — a new, minimal-friction
  `## Quick start (platform users)` section (guided env-fill + the two bring-up
  commands) linking to the install runbook for depth; the existing developer
  quickstart is renamed `## Development quick start`. Existing OSS entry-point docs
  (`LICENSE.md` Apache-2.0, `CONTRIBUTING.md`, `SECURITY.md`) verified and linked
  from the README Documentation map.
- **Offline tests** `tests/installer/test_cluster_env_wizard.py` (12 tests)
  pinning correctness properties P1–P4: automation-never-prompts, env-file-is-
  single-source-of-truth / schema-reuse, admin-credential-never-persisted, and
  non-secret-authoring-complete-or-fails-closed — plus the mint-mode token-only
  exception.
- **`oss-doc-baseline-followup`** spec stub tracking the deferred `CODE_OF_CONDUCT`
  + the community-participation decision + a wider OSS-doc-baseline audit.
- Two new steering documents: `documentation-strategy.md` and
  `documentation-types.md` (documentation vocabulary + which docs a project
  requires).

### Changed
- `service-installer.md` §2.2 — the "no interactive variable prompts" ban is
  scoped to the automation phase; a single up-front, non-cluster-mutating
  config-authoring step is now explicitly permitted (invariants I1/I2). The
  Ansible-only orchestration rule is unchanged.

### Fixed
- **Mint-mode / API-token validation reconciliation** — `cluster_env.SCHEMA` marks
  the API token mandatory (correct for the non-mint path), but the live
  `platform_preflight` deliberately tolerates a blank token when the host bucket
  mints it first. The wizard now applies a narrow, mint-mode-only exception
  (tolerate a blank API token ONLY when identity-mint is opted in, by reusing
  `cluster_env.resolve` — no schema change), so the wizard's mint-mode happy path
  matches the real bring-up behavior; any other missing mandatory var, or a
  missing token when not minting, still fails closed at authoring time.

## [0.6.0] - 2026-11-05

Adds **Platform Clean-Slate** — the tear-DOWN counterpart to the v0.5.0
prerequisites bootstrap. A `-e clean_slate=true` branch on
`ansible/playbooks/platform-bootstrap.yml` (delegating to a new
`platform_clean_slate` role) returns the shared platform prerequisites layer to a
from-nothing baseline so the from-scratch provision path can be re-run cleanly,
satisfying the `service-installer.md` §4 clean-slate contract the bootstrap
orchestrator previously lacked. The core boundary (ADR-0011): the platform
clean-slate **orchestrates each service's OWN clean-slate** (child
`ansible-playbook` run) so per-service Terraform state stays authoritative and
isolated (`integration-boundaries.md` §5) — it never `pct destroy`s a service
guest nor `terraform destroy`/`state rm`s a service's per-service state, owning
only the `platform-foundation` state + host gateway config. Validated by the full
offline suite plus a live throwaway-cluster acceptance: clean-slate to a
verified-empty baseline (`p20` stays absent across a host reboot), then a
from-scratch bring-up + SVC-07 apply succeeding against the freshly-cleaned
prerequisites, and an operator-confirmed full manual run
(clean-slate → prerequisites → SVC-07) end-to-end. Spec:
`.kiro/specs/platform-clean-slate/`.

### Added
- **Clean-slate branch + role** — `ansible/playbooks/platform-bootstrap.yml`
  gains a `-e clean_slate=true` branch delegating to the new
  `ansible/roles/platform_clean_slate/` role, which runs the destroy-safe
  REVERSE order: throwaway-guard consult → confirmation → file-mediated
  Service_Discovery → per-service Service_Clean_Slate (child run) →
  Fabric_Teardown (`terraform destroy` of `platform-foundation` + `sdn_gateway`
  decommission) → Reboot_Teardown_Step (SDN-absence verify / opt-in reboot,
  no-false-clean) → three-way Verification_Gate.
- **Controls** (all default to the safe/off position): `clean_slate` (route to
  teardown), `clean_slate_confirm=force` (skip the interactive prompt),
  `platform_clean_slate_reboot=true` (opt-in host reboot to clear the stuck SDN
  zone — recommended on a throwaway cluster), `clean_slate_scope=all|fabric-only`,
  `platform_clean_slate_proxmox_host` (fail-closed if unset).
- **Install runbook** — `infra/platform-foundation/INSTALL-RUNBOOK.md` §5 gains
  an automated clean-slate section (5a, primary) reconciled with the manual
  fallback (5b), correct doctest tiers, and a `p20` create↔delete cross-reference.
- **ADR-0011** `.kiro/decisions/0011-platform-clean-slate-orchestrates-service-clean-slates.md`
  (+ project-constitution Decision Log row); an ADR-0010 addendum recording the
  reboot-as-teardown-step finding.
- **Offline drift-guards** — `tests/installer/test_platform_clean_slate_wiring.py`
  pinning correctness properties P1–P6 (guard-before-destruction,
  service-clean-slate-before-fabric-teardown, confirmation-unless-force,
  reboot-opt-in-default-OFF + no-false-clean, three-way gate, boundary invariant),
  and `tests/installer/test_sdn_gateway_vlan_set_normalization.py`. The agent-live
  meta-drift-guard recognizes the new destructive orchestrator role with no new
  leaf-exemption (second cross-service proof).

### Changed
- Bring-up phases in `platform-bootstrap.yml` switched `import_role`→`include_role`
  so a `clean_slate=true` run skips them entirely rather than pushing the phase
  gate down onto tasks (behavior-preserving for the normal bring-up path).
- `ansible/roles/sdn_gateway/` — VLAN-id sets are normalized (a string like `20`
  passed via `--extra-vars` is no longer iterated char-by-char) and the
  decommissioned set is subtracted from the served set, so a decommission of the
  shared VLAN 20 tears its stanza down instead of being re-served. Shared-role
  fix; affects the bring-up gateway path too.

### Fixed
- **Interactive confirmation prompt could never be confirmed** — the clean-slate
  `ansible.builtin.pause` used both `prompt:` and `seconds:` (timed mode discards
  typed input), so typing `yes` was ignored and the run always aborted; only
  `-e clean_slate_confirm=force` worked. Switched to a prompt-only pause (Option
  B); the P3 drift-guard now asserts no `seconds:`/`minutes:` so it cannot regress.
- **Stuck-SDN-zone reboot documentation** — the 5a runbook now recommends
  `-e platform_clean_slate_reboot=true` on the first run (the survive-then-halt
  case is the common one) and documents the fail-closed halt as expected behavior
  with its one-line remedy, instead of surfacing the flag only after a failed run.
- **Three live-found fixes** (all fail-closed — nothing wrongly destroyed): the
  Proxmox host address is threaded into each child clean-slate via a
  service-agnostic `proxmox_host_var` catalog field; the verification gate counts
  only REAL resources via per-row `state_ignore_patterns` (tolerating inert
  `terraform_data.*` module anchors) instead of "zero state lines"; and the SDN
  absence probe no longer misreads `Device "p20" does not exist` as present.

## [0.5.0] - 2026-11-04

Adds **Platform Prerequisites Bootstrap** — a single config-driven Ansible
orchestrator (`ansible/playbooks/platform-bootstrap.yml`) that takes a fresh
Proxmox cluster from nothing to a state where any catalog service can be
provisioned: the `terraform@pve` identity + token, the base LXC/VM template, the
shared SDN VLAN-20 fabric, and the Proxmox host L3 gateway — plus
developer-workstation reachability. Mirrors the SVC-07 installer UX (edit
`cluster.env`, run one command) and reuses existing mechanisms (the
`platform-foundation` Terraform root, the `sdn_gateway` role, `cluster_env.py`,
the agent-live throwaway guard) rather than reimplementing them. Validated by the
full offline suite plus a live from-nothing acceptance on the throwaway cluster
(host+api bootstrap → SVC-07 from-scratch apply reaching healthy → devmachine
apply idempotent). Spec: `.kiro/specs/platform-prerequisites-bootstrap/`.

### Added
- **Config-driven orchestrator** `ansible/playbooks/platform-bootstrap.yml` with
  selectable buckets via `-e bootstrap_scope=all|host|api|devmachine`
  (comma-list), `platform_preflight` running first for every invocation, and
  per-phase block/rescue naming.
- **Roles**: `platform_preflight` (resolve/validate cluster.env + fail-closed
  per-bucket & cross-bucket preconditions), `platform_pve_identity` (opt-in
  `pveum` mint of the least-privilege `terraform@pve` role/user/token, `no_log`,
  token persisted at 0600 — default OFF), `platform_host_prep` (idempotent
  `pveam` ensure-template), `platform_api` (child-process `terraform apply` of
  `platform-foundation`), `platform_gateway` (host L3 SDN gateway via the
  existing `sdn_gateway` role), `platform_devmachine` (emit-by-default /
  apply-after-GO static route + `~/.ssh/config` pin).
- **cluster.env schema extension** (`scripts/installer/cluster_env.py`) — new
  OPTIONAL host-prep / gateway / dev-machine rows (per-bucket mandatory-ness
  decided by the orchestrator), with the admin bootstrap credential + API token
  never surfaced in a human-facing message; delimited subsections in
  `cluster.env.example`.
- **Throwaway-guard consult** wired into all destructive phases (host, api,
  gateway), gated `when: agent_live_run`, before any mutation; the agent-live
  meta-drift-guard generalized to recognize destructive orchestrator PLAYBOOKS
  (first cross-service proof beyond SVC-07).
- **Install runbook** `infra/platform-foundation/INSTALL-RUNBOOK.md` — a
  provision-then-test walkthrough with correct doctest tiers, plus a manual
  clean-slate reset section (incl. the required host reboot to clear the stale
  SDN zone/bridge). README implemented-index entry.
- **Offline drift-guards** pinning the seven correctness properties (bucket
  selection, PVE-identity opt-in + secret hygiene + least-privilege,
  ensure-template idempotence, api token precondition, devmachine emit-default,
  guard wiring, cluster.env parse).

### Changed
- Extended `cluster_env.py` SCHEMA additively (new optional rows only) — no
  existing mandatory var, alias, or the pure parse/resolve/validate contract
  changed; SVC-07 callers unaffected.

### Fixed
- **Phase order identity→api→gateway (ADR-0010)** — the host L3 gateway binds
  `.1` to the SDN VNet bridge `p<vlan>` that the api bucket's `terraform apply`
  creates, so it is sequenced as its own phase AFTER the api bucket; the original
  host→api order could not satisfy this on a true clean slate. A preflight
  cross-bucket precondition fails closed if `host` runs without `api` and the
  bridge is absent.
- **Minted token needs `SDN.Use` (ADR-0009)** — the least-privilege
  `terraform@pve` role gained `SDN.Use` (guest-NIC attach to an existing VNet,
  per NET-00 §6) in addition to `SDN.Allocate`/`SDN.Audit`, so a service apply
  can place guests onto the shared VNet; never `Administrator`.

## [0.4.0] - 2026-09-27

Adds **Agent Live-Test Authorization** — a service-agnostic, off-by-default
safety control that lets the Kiro agent run destructive live operations
(from-scratch bring-ups, `clean_slate` resets, `terraform apply`/`destroy`)
against a **designated throwaway Proxmox cluster only**, behind a per-run
interlock and a machine-checked, fail-closed cluster-identity guard. Validated by
the full offline suite plus a live positive+negative acceptance on the throwaway
cluster. Spec: `.kiro/specs/agent-live-test-authorization/`.

### Added
- **Throwaway-cluster authorization guard** (`scripts/installer/throwaway_guard.py`)
  — a pure, offline-testable decision core (`decide` / `normalize_host` /
  `is_armed` / `parse_services_scope`) plus a thin `main()` CLI. AUTHORIZED only
  when the `AGENT_LIVE_AUTHORIZED` interlock is armed AND (any
  `AGENT_LIVE_AUTHORIZED_SERVICES` scope grants the service) AND the resolved
  cluster identity (normalized endpoint host + exact node name) is on the
  allowlist; fails CLOSED on any ambiguity. Reads only the non-secret identity —
  never a credential.
- **Committed, non-secret allowlist** (`scripts/installer/throwaway-clusters.yml`)
  of throwaway-cluster identities.
- **Isolated agent env source** — `.env.throwaway.example` (committed template;
  `.env.throwaway` gitignored) distinct from a developer's manual `.env`, so an
  automated agent run cannot target a developer's separate Proxmox. The interlock
  is an environment variable set per run, never a committed file key.
- **SVC-07 reference wiring** — the guard is consulted (consult + INFO decision
  log + rc-assert, gated `when: agent_live_run`) in `svc07_clean_slate` before
  any destroy and in `svc07_preflight` before the first Proxmox call.
- **Meta-drift-guard** (`tests/installer/test_agent_live_wiring_coverage.py`) —
  enforces that every destructive-live orchestrator entry point carries the guard
  consult, so a future service cannot ship an unguarded destructive path.
- **Steering** — a new "Agent Live-Test Authorization" subsection in
  `testing-strategy.md`, cross-referenced from `dev-workflow.md` and
  `security-standards.md`.

### Changed
- **`normalize_host` scheme comparison** is case-insensitive (`re.IGNORECASE`) so
  the allowlist host match honors the "scheme ignored" contract
  (`HTTPS://Node.LAN` == `https://node.lan`).
- **SVC-07 install runbook** gains an "Agent-driven acceptance (throwaway
  cluster)" walkthrough with correct doctest tiers, and the `.env.throwaway`
  operator SSH public key is documented as required for a from-scratch bring-up.

### Security
- The control only NARROWS what may act on live infrastructure; unarmed operator
  runs are byte-for-byte unchanged. The interlock is a local-development
  affordance — never in CI/acceptance/production. The guard is defense-in-depth
  atop operator-scoped Proxmox tokens: even a mis-scoped token cannot drive a
  destructive agent run against a non-allowlisted cluster. No secret value is
  read, logged, or embedded (pinned by a sentinel-token non-secrecy test).

### Known limitations
- Only SVC-07 is wired as the reference consumer; the meta-drift-guard enforces
  the pattern for future services. Cross-service resource-scoping on a shared
  throwaway cluster (one service's clean-slate vs another's guests) is a noted
  future follow-up, out of scope here.

## [0.3.0] - 2026-09-27

Maintainability rework of the **SVC-07 (OpenBao) Day-0 installer** — extracts the
~1900-line orchestrator monolith into five focused Ansible roles behind a
189-line thin orchestrator, with **zero behavioral change to the working install
path** plus four targeted hygiene/correctness fixes. Validated by the full
offline suite and a live from-scratch bring-up on the cluster (green Phase 4,
`PLAY RECAP ... failed=0`, exit 0). Spec:
`.kiro/specs/svc07-installer-simplification/`.

### Added
- **Five SVC-07 installer roles** — `svc07_preflight` (Phase 1), `svc07_provision`
  (Phase 2), `svc07_bootstrap` (Phase 3), `svc07_handoff` (Phase 4), and
  `svc07_clean_slate` (reset branch); the phase logic moved into them verbatim.
- **`svc07-health.yml` child configurator play** — the Phase-4 two-stage
  recreate-robust health gate (`docker inspect` → `docker exec bao status`) now
  runs `hosts: openbao` natively on the guest, invoked by `svc07_handoff` via
  `ansible-playbook -i {{ svc07_generated_inventory }}`.
- **Consolidated, guarded debug includes** — `svc07_bootstrap/tasks/debug_probes.yml`
  (Phase 3) and `ansible/playbooks/tasks/svc07-health-debug-probes.yml` (Phase 4),
  each imported once under `when: svc07_debug_instrumentation | default(false) | bool`.
- **Offline drift-guard tests** pinning correctness properties P1–P8 in
  `tests/installer/` (thin play, entry unchanged, secret hygiene, no-delegate_to
  health, swap-gate, health child-run selection, clean-slate purge, debug
  consolidation), plus a regression guard for the child-play var-scope fix.

### Changed
- **`svc-07-bootstrap.yml` thinned to a 189-line orchestrator** — exactly five
  `import_role` calls wrapped in per-phase `block`/`rescue` phase-naming; no inline
  phase tasks. The Developer B entry command is unchanged.
- **`terraform_clean_slate`** now issues `pct destroy <vmid> --purge` (scoped to the
  two SVC-07 VMIDs 1070/1071) so a guest's backing volumes are purged with it — no
  more manual Proxmox-GUI deletion before a from-scratch reinstall.
- **`INSTALL-RUNBOOK.md`** updated for the five-role layout, the child-play health
  gate, `--purge` clean-slate, and the restored secret-hygiene posture (doctest
  tiers preserved); README implemented-services index extended with this spec.

### Fixed
- **Secret hygiene restored** — the primary-bootstrap task is `no_log: true` again
  (the baseline carried a preserved `no_log: false` debug edit that revealed the
  Admin token in the run log); every token-handling task defaults to `no_log: true`,
  with dev exposure only via off-by-default opt-ins routed to 0600 gitignored
  artifacts.
- **Child-play variable scope** — the `svc07_handoff` role bridges the health-gate
  knobs (`svc07_openbao_primary_container_name`, `svc07_openbao_bao_bin`,
  `svc07_openbao_primary_tls_skip_verify`, retry budget) into the standalone
  `svc07-health.yml` child play via `-e`; without this the child play (which does
  not load the role's defaults) threw `'svc07_openbao_primary_container_name' is
  undefined` at argv render — caught by the live acceptance and now guarded offline.

### Security
- No secret value reaches any log at the default posture; the completion banner
  references `OPENBAO_ADMIN_TOKEN` by name only. Clean-slate destruction stays
  scoped to the two SVC-07 VMIDs — never a global/cross-tenant volume prune.

## [0.2.0] - 2026-09-22

First platform release delivering **SVC-07 (OpenBao) secrets manager** end-to-end,
the **Terraform → Ansible provisioning handoff**, and the **SDN VLAN network
foundation**, validated from-scratch on the live cluster.

### Added
- **SVC-07 Secrets Manager (OpenBao)** — full buildout: two-LXC primary + Transit
  unsealer topology, Ansible roles (`openbao_install`, `openbao_init_unseal`,
  `openbao_project_onboard`), one-time bootstrap (init/unseal/engines/audit,
  Root_Token revoke), and per-project onboarding creating the isolation triple
  (`policy-<slug>`, `auth/jwt/role/<slug>-ci`, KV path). Includes the SVC-07
  Terraform root and its `INSTALL-RUNBOOK.md` provision-then-test walkthrough.
- **Opt-in platform-admin token bootstrap mint** — homelab/no-ZITADEL onboarding
  path (off by default; obtains admin tokens via OIDC/ZITADEL in production).
- **Terraform → Ansible handoff** — one-directional, file-mediated dynamic
  inventory generator (`generate_inventory.py`) rendered from `terraform output`.
- **SDN VLAN gateway reachability** (`sdn_gateway` role, ADR-0004) — Proxmox host
  as L3 router/firewall for SDN VLAN subnets, developer static-route path.
- **Canonical clean-slate reset** (`terraform_clean_slate`) — guarded `pct destroy`
  + `terraform state rm` for from-scratch rebuilds.
- **Repository governance files** — `LICENSE.md` (Apache-2.0), `SECURITY.md`,
  `CONTRIBUTING.md`, `AI_USAGE.md`, `NOTICE.md`.

### Changed
- **LXC base template / Docker install** (ADR-0003, supersedes ADR-0002) — services
  boot the stock `debian-12-standard` template; the `common` role installs Docker +
  Compose per host (no custom pre-baked template).
- **OpenBao swap hardening** (ADR-0006) — encrypted host swap + per-container
  `memory.swap.max=0`; removed the in-container `vm.swappiness` write and
  `IPC_LOCK`, pinned `disable_mlock = true`.

### Fixed
- **Onboard `projects.yaml` path** — re-anchored the registry default two levels up
  to the repo root (was resolving to a non-existent `ansible/infra/...` path).
- **Onboard TLS verification** — every `bao` call now conditionally splices
  `-tls-skip-verify` (gated on the mock-cert toggle); added an off-by-default
  `openbao_dev_expose_secrets` debug affordance.
- **Onboard jwt-role write** — sends `bound_claims` as a JSON map on stdin instead
  of a stringified `key=value` positional (OpenBao rejected the string with a 400).
- **Platform-admin token mint** — use `-orphan` so the Root_Token revoke does not
  cascade-revoke it.
- Onboard registry read and clean-slate state ops correctly delegate to the control
  node with `become: false`; OpenBao audit stanza fixed to two-label HCL; SVC-07
  metrics listener telemetry sub-block; unsealer bootstrap fixes.

### Security
- Unsealer seal-API intra-VLAN scoping investigated and recorded as a known
  limitation (ADR-0007/ADR-0008); NIC-firewall approach reverted after live testing.

### Known limitations
- Real GitLab CI-JWT / ZITADEL OIDC IdP wiring is deferred (homelab uses the opt-in
  admin-token mint until SVC-06/ZITADEL is deployed).
- A mock-cert (`openbao_tls_self_signed=true`) onboard run must pass that flag
  explicitly; auto-deriving the mock-cert state is a recorded follow-up.

## [0.1.0] - 2026-09-04

### Added
- First stable release of the Developer Services Platform foundation (Proxmox +
  Terraform `bpg/proxmox` + Ansible; SDN VLAN-per-project addressing; offline
  test suite made offline-by-construction).

[Unreleased]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.19.0...HEAD
[0.19.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.18.0...v0.19.0
[0.18.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.17.0...v0.18.0
[0.17.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.16.0...v0.17.0
[0.16.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.15.0...v0.16.0
[0.15.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.14.0...v0.15.0
[0.14.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.13.0...v0.14.0
[0.13.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.12.0...v0.13.0
[0.12.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.11.3...v0.12.0
[0.11.3]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.11.2...v0.11.3
[0.11.2]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.11.1...v0.11.2
[0.11.1]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.11.0...v0.11.1
[0.11.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.10.0...v0.11.0
[0.10.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.9.0...v0.10.0
[0.9.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.8.0...v0.9.0
[0.8.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.6...v0.8.0
[0.7.6]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.5...v0.7.6
[0.7.5]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.4...v0.7.5
[0.7.4]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.3...v0.7.4
[0.7.3]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.2...v0.7.3
[0.7.2]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.1...v0.7.2
[0.7.1]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.0...v0.7.1
[0.7.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.6.0...v0.7.0
[0.6.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.5.0...v0.6.0
[0.5.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.4.0...v0.5.0
[0.4.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.3.0...v0.4.0
[0.3.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.2.0...v0.3.0
[0.2.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.1.0...v0.2.0
[0.1.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/releases/v0.1.0
