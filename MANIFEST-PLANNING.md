# MANIFEST-PLANNING.md — The Consumer Manifest as the Platform Contract

> **Status: planning only.** This file is a playbook of prompts. Nothing in it is
> implemented, and running it changes no playbook, role, validator or existing
> spec until you paste a phase prompt and approve the result. Each phase produces
> documents (ADRs, specs, examples, test plans, doc rewrites). Code comes last
> (Phase 9) and only after the specs are approved, per
> [`spec-lifecycle.md`](./.kiro/steering/spec-lifecycle.md).

| | |
|---|---|
| **Audience** | The platform operator, who pastes the prompts to a planning agent (Kiro) one phase at a time. |
| **Document type** | How-to guide with embedded reference tables (see [`documentation-types.md`](./.kiro/steering/documentation-types.md)). |
| **Owner** | Platform operator (repository owner). |
| **Review trigger** | A phase is completed, a decision in [Decisions](#decisions-agreed-with-the-operator) changes, or a new service is released. |

## Table of contents

- [Goal](#goal)
- [Decisions agreed with the operator](#decisions-agreed-with-the-operator)
- [Scope: which services the manifest covers](#scope-which-services-the-manifest-covers)
- [The target flow](#the-target-flow)
- [Gap-to-phase map](#gap-to-phase-map)
- [How to use this playbook](#how-to-use-this-playbook)
- [Phase order and dependencies](#phase-order-and-dependencies)
- [Phase 0 — Research and decisions (ADRs)](#phase-0--research-and-decisions-adrs)
- [Phase 1 — Manifest v2 contract spec](#phase-1--manifest-v2-contract-spec)
- [Phase 2 — Handoff artefact spec](#phase-2--handoff-artefact-spec)
- [Phase 3 — Apply spec](#phase-3--apply-spec)
- [Phase 4 — Service-extension recipe and dependency graph](#phase-4--service-extension-recipe-and-dependency-graph)
- [Phase 5 — Example manifests](#phase-5--example-manifests)
- [Phase 6 — Test plans](#phase-6--test-plans)
- [Phase 7 — Documentation rewrites](#phase-7--documentation-rewrites)
- [Phase 8 — Reconcile existing specs](#phase-8--reconcile-existing-specs)
- [Phase 9 — Implementation task breakdown](#phase-9--implementation-task-breakdown)
- [Open questions carried through the phases](#open-questions-carried-through-the-phases)

---

## Goal

Make the per-project **Consumer_Manifest** (`infra/projects/<slug>/consumer-manifest.yml`)
the single input from which The Pudding provisions every **implemented** service a
project needs. Applying the manifest must also produce a **machine-readable handoff
artefact** that tells the project what was installed and how to consume it.

The end state is unattended: a generative-AI agent writes a manifest, applies it
with The Pudding, reads the handoff artefact, and deploys its own application, with
no human in the loop.

Today the manifest covers six blocks (`database`, `sso`, `secrets`, `workload`,
`expose`, `object_storage`; see the
[format reference](./docs/CONSUMER-MANIFEST-REFERENCE.md)). The orchestrator
[`project-consumer-bootstrap.yml`](./ansible/playbooks/project-consumer-bootstrap.yml)
reads it and composes the per-service onboarders (ADR-0020,
[`.kiro/decisions/0020-manifest-driven-consumer-onboarding-orchestrator.md`](./.kiro/decisions/0020-manifest-driven-consumer-onboarding-orchestrator.md)).
The final phase of that orchestrator,
[`consumer_handoff`](./ansible/roles/consumer_handoff/tasks/main.yml), only runs
bounded health polls and prints a banner. It writes no artefact.

## Decisions agreed with the operator

These are inputs to every phase. Phase 0 records the durable ones as ADRs.

| ID | Decision |
|---|---|
| D1 | The manifest defines the full deployment of **today's implemented services only**. Specced-only services are not in the manifest. The manifest is extended later for each new, added or changed service. |
| D2 | The manifest **never defines how the app is deployed**. The app developer owns wiring and installing the app. The platform delivers a **ready workload guest** and a **handoff artefact**. |
| D3 | The handoff artefact is **YAML**, versioned with `schema_version`, and contains secret **paths and references only, never values**. Each service has a status: `created`, `reused`, `pending` or `failed`. It also carries endpoints, suggested environment variable names and consumption notes (for example path-style S3, the CA bundle and the OIDC issuer). |
| D4 | Dependency policy is **fail closed**. Dependencies internal to a service (for example ZITADEL's backing database) are resolved by The Pudding and are never an error. A missing platform service stops the run with a machine-readable `missing_platform_service` error that names the exact install command. **Auto-install is out of scope.** The specs record it as a possible future option that would need a policy gate and a lock. |
| D5 | `expose` route registration **moves into the manifest apply**. Health is reported `pending` until the app is up. |
| D6 | The zero-human gaps are **in scope**: slug registration automation with a quota or approval policy, first-credential delivery to the app (secret-zero), quotas, and reserved names. |
| D7 | End state: a generative AI writes a manifest, applies it with The Pudding, reads the handoff, and deploys its app. |

## Scope: which services the manifest covers

**In the manifest (released and consumable per project):**

| Manifest block | Catalog service |
|---|---|
| `database` | SVC-01 (per-project PostgreSQL or MariaDB) |
| `sso` | SVC-06 (ZITADEL organization and app registrations) |
| `secrets` | SVC-07 (OpenBao policy, KV path and workload AppRole) |
| `object_storage` | SVC-03 (Garage buckets and one scoped key) |
| `workload` | The per-project workload guest (an LXC on the project VLAN) |
| `expose` | Public ingress for the workload through the shared Traefik (SVC-09) |

**Not in the manifest:** every service that is only specced (for example SVC-02, SVC-11,
SVC-13, SVC-14, SVC-21, SVC-23, SVC-28, SVC-32). They enter the manifest through the
[extension recipe](#phase-4--service-extension-recipe-and-dependency-graph) once
they are released.

**Platform-wide services (released, but not per-project blocks):** SVC-08 internal PKI,
SVC-09 reverse proxy, SVC-10 internal DNS, SVC-17/18 observability and the dev mail
catcher. Whether and how the handoff artefact reports them, and which of them need an
opt-in manifest block, is an open question for Phase 1 and Phase 2 (see
[Open questions](#open-questions-carried-through-the-phases)).

## The target flow

```mermaid
---
config:
  layout: elk
---
flowchart LR
  M["consumer-manifest.yml"] --> V["validate: JSON Schema + rules"]
  V -->|invalid| VE["structured errors, all of them"]
  V -->|valid| D["dependency closure"]
  D -->|missing platform service| E["missing_platform_service + install command"]
  D -->|ok| A["apply: compose onboarders"]
  A --> H["consumer-handoff.yml"]
  H --> AI["app developer or AI wires the app"]
```

## Gap-to-phase map

Each gap found in the review of the manifest for unattended use maps to the phase
that resolves it as a design decision.

| # | Gap | Resolution | Phase |
|---|---|---|---|
| 1 | No machine-readable schema | JSON Schema is the contract. The validator reports **all** errors with field paths, as structured output. | 1 |
| 2 | Redundant fields | Derive policy, org, database and role names from the slug. TTL knobs become optional defaults. | 1 |
| 3 | Documentation contradicts itself | Fix `secrets.path` and the top-level allowlist. The schema is the single source for the reference. | 1, 7 |
| 4 | Placeholders inside values | Define a substitution rule such as `${platform_domain}` and `${expose.host}`. | 1 |
| 5 | `expose` applied at app-deploy time | Route registration moves into apply. Health is reported `pending`. | 3 |
| 6 | Workload guest boots without Docker | Define a "ready guest" contract. | 3 |
| 7 | Additive only | Document converge-up semantics. Add `plan` and `status`. Prune is a later option. | 1, 3 |
| 8 | Security of AI-authored input | Reserved names, cross-project uniqueness, quotas, and environment-gated dev-only flags (`dev_mode`, `allow_register`). | 1 |
| 9 | Human gates | Automated slug registration with a quota or approval policy. Secret-zero delivery. | 3 |
| 10 | No stable entry point | One `apply` command with exit codes and a structured result. | 3 |
| 11 | No handoff artefact | Versioned `consumer-handoff.yml`. | 2 |
| 12 | No extension pattern | Per-service recipe: block, rules, onboarder, handoff section, example and test. | 4 |

## How to use this playbook

1. Work **one phase at a time**, in the order given in
   [Phase order and dependencies](#phase-order-and-dependencies). Start a fresh
   chat session per phase. The prompts are self-contained and name every file the
   agent must read.
2. For each phase, paste the **Prompt** block to the planning agent. The agent
   reads the **Inputs**, produces the **Expected outputs**, and stops.
3. Review the outputs against the **Done-check**. Approve, or reply with changes.
   Do not start the next phase until the done-check passes.
4. Work each phase on its own branch, per
   [`git-workflow.md`](./.kiro/steering/git-workflow.md). Specs follow the
   `requirements.md`, `design.md`, `tasks.md`, `validation.md` sequence in
   [`spec-lifecycle.md`](./.kiro/steering/spec-lifecycle.md). The agent proposes
   requirements and design and waits for your approval at each gate.
5. Prompts live in `text` fences. They are not runnable commands and carry no
   doctest tier. Shell commands in this file carry a `doctest:` annotation per
   [`documentation-testing.md`](./.kiro/steering/documentation-testing.md).
6. Paths marked **(to be created)** do not exist yet. Every other path was checked
   when this file was written.

Check that all relative links in this file still resolve (run from the repo root,
`src/`):

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python - <<'PY'
import re, pathlib
text = pathlib.Path("MANIFEST-PLANNING.md").read_text()
missing = sorted({m for m in re.findall(r"\]\((\./[^)#\s]+)", text)
                  if not pathlib.Path(m).exists()})
print("\n".join(missing) or "all links resolve")
PY
```

Links to paths that are to be created appear in text, not as links, so this check
stays green until a phase creates them.

## Phase order and dependencies

| Phase | Needs outputs from | Produces |
|---|---|---|
| 0 | none | Research notes, four ADRs |
| 1 | 0 | Manifest v2 contract spec |
| 2 | 0, 1 | Handoff artefact spec |
| 3 | 0, 1, 2 | Apply spec |
| 4 | 1, 2, 3 | Extension recipe, dependency graph |
| 5 | 1, 2, 3, 4 | Example manifests and expected handoff files |
| 6 | 1 to 5 | Test plans |
| 7 | 1 to 6 | Rewritten and new documentation |
| 8 | 1, 2, 3 | Reconciled existing specs |
| 9 | 1 to 8, approved | Implementation task breakdown |

No phase uses the output of a later phase. Phases 5 to 8 may run in any order among
themselves once Phases 1 to 4 are approved, except that Phase 7 should follow Phase 6.

---

## Phase 0 — Research and decisions (ADRs)

**Goal.** Answer three open questions from the code, then record the durable decisions
as ADRs so every later phase has a stable base.

**Inputs.**
- [`.kiro/steering/adr-template.md`](./.kiro/steering/adr-template.md) and the existing
  ADRs in [`.kiro/decisions/`](./.kiro/decisions/). The highest existing number is 0029.
- [`.kiro/decisions/0019-per-project-svc01-consumer-root-pattern.md`](./.kiro/decisions/0019-per-project-svc01-consumer-root-pattern.md),
  [`0020`](./.kiro/decisions/0020-manifest-driven-consumer-onboarding-orchestrator.md),
  [`0021`](./.kiro/decisions/0021-proxmox-compute-first-class-non-catalog-guest-identity.md),
  [`0015`](./.kiro/decisions/0015-per-vlan-host-index-authority.md),
  [`0005`](./.kiro/decisions/0005-projects-yaml-lifecycle-status-field.md).
- [`docs/CONSUMER-MANIFEST-REFERENCE.md`](./docs/CONSUMER-MANIFEST-REFERENCE.md),
  [`docs/CONSUMER-JOURNEY.md`](./docs/CONSUMER-JOURNEY.md).
- [`.kiro/steering/service-installer.md`](./.kiro/steering/service-installer.md),
  [`integration-boundaries.md`](./.kiro/steering/integration-boundaries.md),
  [`project-constitution.md`](./.kiro/steering/project-constitution.md).
- Research (a): [`scripts/installer/consumer_manifest.py`](./scripts/installer/consumer_manifest.py),
  [`ansible/roles/consumer_preflight/tasks/main.yml`](./ansible/roles/consumer_preflight/tasks/main.yml)
  and the tests `tests/installer/test_consumer_manifest*.py`
  (for example [`test_consumer_manifest.py`](./tests/installer/test_consumer_manifest.py)).
- Research (b): [`infra/platform-foundation/projects.yaml`](./infra/platform-foundation/projects.yaml),
  [`infra/platform-foundation/scripts/onboard_project.py`](./infra/platform-foundation/scripts/onboard_project.py),
  [`scripts/installer/consumer_registry.py`](./scripts/installer/consumer_registry.py),
  [`infra/platform-foundation/README.md`](./infra/platform-foundation/README.md),
  [`requirements/NET-00-vlan-ip-addressing-plan.md`](./requirements/NET-00-vlan-ip-addressing-plan.md)
  and the MR flow section of [`docs/TESTING.md`](./docs/TESTING.md).
- Research (c): [`ansible/roles/openbao_workload_approle/`](./ansible/roles/openbao_workload_approle/),
  [`ansible/roles/openbao-agent/`](./ansible/roles/openbao-agent/),
  [`ansible/roles/hello_workload_deploy/`](./ansible/roles/hello_workload_deploy/),
  [`scripts/installer/workload_auth.py`](./scripts/installer/workload_auth.py) and the spec
  [`.kiro/specs/openbao-workload-auth/`](./.kiro/specs/openbao-workload-auth/).

**Prompt.**

```text
You are the planning agent for the repository in src/. Read MANIFEST-PLANNING.md
sections "Goal", "Decisions agreed with the operator" (D1-D7) and "Scope". This is
Phase 0. Do not change any playbook, role, validator, existing doc or existing spec.

Part 1 - research. Answer these three questions from the code, citing file and
line for every claim, and flag anything you could not verify:
(a) How does scripts/installer/consumer_manifest.py handle cross-field rules today
    (for example expose without workload.enabled, sso.default_role not in
    sso.roles, redirect_uris required per app_type, secrets TTL ordering)? List which
    rules are enforced, which are only documented, and which are missing. Does it
    stop at the first error or collect all errors? What is its exit-code and output
    contract? Which manifest fields are secret-bearing or security-relaxing?
(b) How is a slug registered in infra/platform-foundation/projects.yaml today: the
    MR flow in onboard_project.py, what CI does, how the next VLAN ID is allocated,
    what "append-only, never reused" enforces, and what happens to a slug that is
    registered but never applied. What would an unattended path need (automatic
    merge, quota, approval, reservation expiry)? List options with trade-offs; do
    not choose.
(c) How does the workload AppRole credential reach the app today: what
    openbao_workload_approle mints (role_id, secret_id, ttl 86400 s, num_uses),
    where it is stored, how hello_workload_deploy and openbao-agent consume it, and
    what happens when the secret_id expires. Describe the "secret-zero" problem for
    an app deployed by someone other than the operator, and list delivery options
    (for example response-wrapped secret_id, a staged file on the ready guest,
    trusted-entity auth) with trade-offs; do not choose.

Part 2 - ADRs. Using .kiro/steering/adr-template.md, draft four ADRs numbered from
0030 in .kiro/decisions/. Each cross-links ADR-0019, 0020 and 0021 and states
whether it supersedes or extends them. Do not edit existing ADRs.
  1. The consumer manifest is the platform contract and single input (D1, D7).
  2. Platform/app boundary: the platform delivers a ready workload guest plus the
     handoff artefact, the app developer deploys the app, the manifest never
     describes app deployment (D2, D5).
  3. Fail-closed dependencies with a machine-readable missing_platform_service
     error; internal dependencies resolved silently; auto-install recorded as a
     rejected-for-now option with its prerequisites (policy gate, lock) (D4).
  4. The handoff artefact contract: YAML, schema_version, paths not values,
     status vocabulary (D3).
Where research (b) or (c) leaves a decision open, mark the ADR "Proposed" and list
the open decision; do not invent an answer.

Write the research to .kiro/specs/manifest-v2-contract/research.md (to be created)
as a supporting file. Stop after producing the files and list them. Ask me
questions only where the code leaves a real choice.
```

**Expected outputs.**
- `.kiro/specs/manifest-v2-contract/research.md` (to be created): answers (a), (b), (c) with citations.
- Four ADRs in `.kiro/decisions/` numbered from 0030 (to be created).

**Done-check.**
- Every claim in the research cites a file and line, or is flagged unverified.
- Each ADR follows the template and names what it supersedes or extends.
- Options for slug registration and secret-zero are listed with trade-offs and not decided silently.

---

## Phase 1 — Manifest v2 contract spec

**Goal.** Specify the manifest as a stable, machine-checkable contract that an AI can
author without guessing.

**Inputs.**
- Phase 0 outputs (research and ADRs).
- [`docs/CONSUMER-MANIFEST-REFERENCE.md`](./docs/CONSUMER-MANIFEST-REFERENCE.md),
  [`infra/projects/dronefleet/consumer-manifest.yml`](./infra/projects/dronefleet/consumer-manifest.yml),
  [`scripts/installer/consumer_manifest.py`](./scripts/installer/consumer_manifest.py),
  [`scripts/installer/consumer_derivation.py`](./scripts/installer/consumer_derivation.py).
- Existing specs: [`project-consumer-onboarding`](./.kiro/specs/project-consumer-onboarding/),
  [`consumer-object-storage`](./.kiro/specs/consumer-object-storage/),
  [`consumer-last-mile-hello-workload`](./.kiro/specs/consumer-last-mile-hello-workload/),
  [`zitadel-spa-pkce-onboarding`](./.kiro/specs/zitadel-spa-pkce-onboarding/),
  [`fix-consumer-manifest-app-type-mapping`](./.kiro/specs/fix-consumer-manifest-app-type-mapping/).
- [`.kiro/steering/cross-cutting-categories.md`](./.kiro/steering/cross-cutting-categories.md),
  [`security-standards.md`](./.kiro/steering/security-standards.md),
  [`documentation-strategy.md`](./.kiro/steering/documentation-strategy.md).

**Prompt.**

```text
Phase 1 of MANIFEST-PLANNING.md: write the Manifest v2 contract spec. Read the Phase
1 inputs and the Phase 0 research and ADRs in .kiro/specs/manifest-v2-contract/ and
.kiro/decisions/. Follow .kiro/steering/spec-lifecycle.md: produce requirements.md
first, wait for my approval, then design.md, wait for approval, then tasks.md and
validation.md. Do not change code, playbooks, roles, the validator or existing specs.

Scope (decisions D1, D2, D6 apply; gaps 1, 2, 3, 4, 7, 8 of the gap map):
1. schema_version: a top-level field, its value space, a compatibility rule, and how
   a manifest without it is treated (v1 compatibility).
2. Derived defaults: which fields derive from the slug (secrets.policy, secrets.path,
   sso.org_name, database.db_name, database.db_role, bucket names) and the exact
   derivation rule, reusing scripts/installer/consumer_derivation.py where it
   already derives. Which fields become optional. Which low-level TTL knobs get
   documented defaults. State what the minimal valid manifest is.
3. Fix the documented contradictions: secrets.path (secret/... vs secret/data/...),
   and the top-level key allowlist. State one canonical form.
4. Substitution rule for values such as redirect_uris: the allowed variables
   (for example ${platform_domain}, ${expose.host}), where they resolve from, what
   happens when a variable is undefined, and that undefined variables are an error.
5. Cross-field rules: a complete table (for example expose requires
   workload.enabled; sso.default_role must be in sso.roles; redirect_uris required
   for public-spa and confidential-web; website buckets subset of buckets; token
   TTL ordering). Mark each as already enforced, documented only, or new, using
   the Phase 0 research.
6. JSON Schema as the contract: where it lives (propose a path under
   scripts/installer/, to be created), how it relates to the Python validator,
   which one is authoritative, and how drift between them is prevented.
7. Structured validation output: all errors, not the first; each error has a stable
   code, a JSON-pointer field path, a message and, where possible, a fix hint; the
   exit-code contract; a machine-readable output mode.
8. Security of AI-authored input: reserved names (expose.host values that collide
   with platform hosts such as s3, zitadel, grafana), cross-project uniqueness of
   expose.host and of redirect_uris hosts, quotas (tier, workload.count, buckets,
   app_registrations, roles) with where limits are configured, and environment
   gating of dev-only flags (dev_mode, login_policy.allow_register): the manifest
   may request them, the environment policy decides, and a denial is a structured
   error.
9. Lifecycle semantics: state explicitly that apply is converge-up and additive;
   removing a block or a bucket purpose does not delete data; specify a plan
   (dry-run diff) and a status (read the current state) operation at the contract
   level; leave prune as a documented later option.
10. Platform-wide services: decide, with me, which released platform-wide services
    (SVC-08, SVC-09, SVC-10, SVC-17/18, mail catcher) need opt-in manifest blocks
    and which are only reported in the handoff. Present options and a
    recommendation; do not decide alone.

Every requirement gets a stable ID (use the prefix MC-) and is testable. Include the
documentation impact statement required by documentation-strategy.md and the
cross-cutting analysis required by spec-lifecycle.md. Write to
.kiro/specs/manifest-v2-contract/. Ask me before choosing between real
alternatives.
```

**Expected outputs.** In `.kiro/specs/manifest-v2-contract/` (to be created):
`requirements.md`, `design.md`, `tasks.md`, `validation.md`. Requirement IDs use the `MC-` prefix.

**Done-check.**
- Gaps 1, 2, 3, 4, 7 and 8 each trace to at least one `MC-` requirement.
- The minimal valid manifest is stated, and the derivation rules are exact.
- The error-code table, the exit-code contract and the substitution rule are specified.
- The decision on platform-wide services is recorded, with the operator's choice.

---

## Phase 2 — Handoff artefact spec

**Goal.** Specify `consumer-handoff.yml`: what apply writes so an app developer or AI
can consume the installed services without a human.

**Inputs.**
- Phase 0 and Phase 1 outputs.
- [`ansible/roles/consumer_handoff/tasks/main.yml`](./ansible/roles/consumer_handoff/tasks/main.yml)
  and its [`defaults/`](./ansible/roles/consumer_handoff/defaults/).
- [`.kiro/specs/feature-consumer-handoff-org-id/`](./.kiro/specs/feature-consumer-handoff-org-id/),
  [`.kiro/specs/fix-handoff-banner-openbao-path-honesty/`](./.kiro/specs/fix-handoff-banner-openbao-path-honesty/).
- The "Workload-readable DB credential path" section of
  [`docs/CONSUMER-MANIFEST-REFERENCE.md`](./docs/CONSUMER-MANIFEST-REFERENCE.md).
- [`docs/CONSUMER-JOURNEY.md`](./docs/CONSUMER-JOURNEY.md),
  [`infra/platform-foundation/host-indices.yaml`](./infra/platform-foundation/host-indices.yaml),
  [`.kiro/steering/security-standards.md`](./.kiro/steering/security-standards.md).

**Prompt.**

```text
Phase 2 of MANIFEST-PLANNING.md: write the handoff artefact spec (decision D3, gap
11, and the secret-zero part of gap 9). Read the Phase 2 inputs, the Phase 0 ADR on
the handoff contract and the Phase 1 spec. Follow spec-lifecycle.md: requirements.md,
approval, design.md, approval, then tasks.md and validation.md. Write to
.kiro/specs/consumer-handoff-artifact/ (to be created). Do not change code or existing
specs.

Specify:
1. File: name (consumer-handoff.yml), location (propose one under
   infra/projects/<slug>/ and say whether it is committed or gitignored; justify),
   when it is written (end of apply, also on partial failure), whether it is atomic
   and idempotent, and that it never contains a secret value.
2. Top-level structure: schema_version, generated_at, slug, vlan_id, platform_domain,
   run result summary, and one section per service block plus the workload and expose
   sections. Give a JSON Schema for the artefact too (path to be proposed).
3. Per-service status vocabulary: created, reused, pending, failed. Define each
   precisely, when a service moves between them, and how a partial failure is
   reported. Include the error object for failed (stable code, message, install or
   retry command) and for the missing_platform_service error from decision D4.
4. Per-service content, from what the roles actually produce today. For each of
   database, sso, secrets, object_storage, workload, expose: endpoints (host, port,
   internal vs edge), identifiers (org id, project id, client ids, bucket names,
   database name, role names), secret references as OpenBao paths and field names
   (never values), suggested environment variable names (for example DATABASE_URL
   from secret/data/<slug>/db field database_url), and consumption notes (path-style
   S3, CA bundle location and how to trust it, OIDC issuer and the browser
   reachability caveat, JWKS and token claims including roles). Cite the role or
   doc each fact comes from; mark facts you could not verify.
5. How the app obtains its first credential (secret-zero): use the Phase 0 research
   to specify what the artefact tells the app (where the AppRole role_id is, how the
   secret_id is delivered, its TTL and what to do on expiry). Present options with
   trade-offs and ask me to choose; the contract must not require a human step.
6. Reporting of platform-wide services per the Phase 1 decision.
7. Stability: additive evolution rules for schema_version, and what consumers may
   rely on.
8. A worked, non-normative example for the dronefleet manifest using placeholders
   only (no real hosts or values).

Requirement IDs use the prefix HO-. Include the documentation impact statement and
the cross-cutting analysis. Ask me before choosing between real alternatives.
```

**Illustrative shape.** Non-normative; the spec decides the real structure.

<!-- doctest: display-only -->
```yaml
schema_version: 1
slug: example
vlan_id: 100
platform_domain: platform.example.test
result: {status: partial, exit_code: 3}
services:
  database:
    status: created            # created | reused | pending | failed
    endpoint: {host: 10.0.100.10, port: 5432}
    secret_refs:
      - {path: secret/data/example/db, field: database_url, env: DATABASE_URL}
  object_storage:
    status: reused
    notes: ["path-style addressing required"]
  expose:
    status: pending            # route registered, app not up yet
    url: https://example.platform.example.test
```

**Expected outputs.** In `.kiro/specs/consumer-handoff-artifact/` (to be created):
`requirements.md`, `design.md`, `tasks.md`, `validation.md`. Requirement IDs use the `HO-` prefix.

**Done-check.**
- Gap 11 and the secret-zero part of gap 9 trace to `HO-` requirements.
- No field in the schema can hold a secret value.
- Every fact in the per-service tables cites its source, or is marked unverified.
- The secret-zero decision is recorded with the operator's choice.

---

## Phase 3 — Apply spec

**Goal.** Specify the single, unattended entry point: validate, resolve dependencies,
apply, write the handoff.

**Inputs.**
- Phase 0 to Phase 2 outputs.
- [`ansible/playbooks/project-consumer-bootstrap.yml`](./ansible/playbooks/project-consumer-bootstrap.yml)
  and the roles [`consumer_preflight`](./ansible/roles/consumer_preflight/),
  [`consumer_provision`](./ansible/roles/consumer_provision/),
  [`consumer_bootstrap`](./ansible/roles/consumer_bootstrap/),
  [`consumer_handoff`](./ansible/roles/consumer_handoff/),
  [`consumer_clean_slate`](./ansible/roles/consumer_clean_slate/).
- [`ansible/playbooks/hello-workload-deploy.yml`](./ansible/playbooks/hello-workload-deploy.yml),
  [`ansible/roles/hello_workload_deploy/`](./ansible/roles/hello_workload_deploy/),
  [`ansible/roles/common/`](./ansible/roles/common/).
- [`.kiro/specs/fix-consumer-expose-route-and-gateway-docs/`](./.kiro/specs/fix-consumer-expose-route-and-gateway-docs/),
  [`.kiro/specs/traefik-cross-guest-ingress/`](./.kiro/specs/traefik-cross-guest-ingress/),
  [`.kiro/decisions/0018-traefik-cross-guest-ingress-via-file-provider-static-routes.md`](./.kiro/decisions/0018-traefik-cross-guest-ingress-via-file-provider-static-routes.md),
  [`.kiro/decisions/0021-proxmox-compute-first-class-non-catalog-guest-identity.md`](./.kiro/decisions/0021-proxmox-compute-first-class-non-catalog-guest-identity.md).
- [`.kiro/steering/service-installer.md`](./.kiro/steering/service-installer.md),
  [`composition-wiring.md`](./.kiro/steering/composition-wiring.md),
  [`testing-strategy.md`](./.kiro/steering/testing-strategy.md),
  [`docs/TESTING.md`](./docs/TESTING.md) (the dependency-order spine),
  [`infra/platform-foundation/scripts/onboard_project.py`](./infra/platform-foundation/scripts/onboard_project.py).

**Prompt.**

```text
Phase 3 of MANIFEST-PLANNING.md: write the apply spec (decisions D4, D5, D6; gaps 5,
6, 7, 9 and 10). Read the Phase 3 inputs, the Phase 0 ADRs, and the Phase 1 and
Phase 2 specs. Follow spec-lifecycle.md (requirements, approval, design, approval,
tasks and validation). Write to .kiro/specs/manifest-apply-entrypoint/ (to be
created). Do not change code or existing specs. Respect service-installer.md: one
Ansible-only orchestrator under the 4-phase contract, no foreign build tool.

Specify:
1. Entry point: one apply command (and plan and status as in the Phase 1 contract)
   that wraps the existing orchestrator, takes the manifest path and the cluster env
   file as its only required inputs, and replaces the extra -e flags the operator
   passes today (project_slug, consumer_platform_domain,
   hello_workload_platform_domain, hello_workload_enabled). State which inputs derive
   from the manifest and the cluster env file. Exit-code contract (success, invalid
   manifest, missing platform service, policy denied, partial failure, lock held)
   and a structured result that matches the handoff run summary.
2. Dependency closure: how the catalog dependency graph (Phase 4) is evaluated;
   internal dependencies of a service are resolved without error; a missing platform
   service stops the run before any mutation with a machine-readable
   missing_platform_service error naming the exact install command, taken from the
   existing runbooks and playbooks. Record auto-install as a possible future option
   and list what it would need (policy gate, lock, operator credentials boundary).
3. Locking: concurrent applies for different slugs and for the same slug against the
   shared Terraform state, the host-index ledger and projects.yaml. Where the lock
   lives, its scope, timeout and failure error.
4. expose at apply (D5): the route is registered by apply, not by the app deploy
   step. What hello-workload-deploy.yml does today for expose, what moves, what
   stays, how health is reported pending until the app is up, and how a later status
   run promotes it.
5. Ready-guest contract (gap 6): what the platform delivers on a workload guest
   before apply reports it ready (Docker and the Compose plugin via the common role,
   the OpenBao agent prerequisites, the staged credential bootstrap, the CA bundle),
   how it is verified, and what the app developer then does. Say precisely where the
   platform stops and the app developer starts; the manifest never describes the app.
6. Zero-human gates (D6, gap 9): slug registration automation using the Phase 0
   research on projects.yaml and onboard_project.py, with a quota and approval policy
   (who may register, how many slugs, reservation expiry for unused slugs); how apply
   behaves for an unregistered slug. Present options and a recommendation, and ask me
   to choose.
7. Idempotency and re-run, partial-failure behaviour, and the relationship to the
   clean-slate branch (consumer_clean_slate) and the teardown-parity contract
   (.kiro/specs/teardown-parity-contract/).
8. Degraded mode for each dependency probe (OpenBao, ZITADEL, Traefik, Garage,
   Proxmox) and what the structured result reports.

Requirement IDs use the prefix AP-. Include the documentation impact statement and
the cross-cutting analysis. Ask me before choosing between real alternatives.
```

**Expected outputs.** In `.kiro/specs/manifest-apply-entrypoint/` (to be created):
`requirements.md`, `design.md`, `tasks.md`, `validation.md`. Requirement IDs use the `AP-` prefix.

**Done-check.**
- Gaps 5, 6, 7, 9 and 10 trace to `AP-` requirements.
- The `missing_platform_service` error is fully specified, including where each install command comes from.
- Registration policy and the platform/app boundary are recorded with the operator's choices.
- No requirement describes how the app is deployed.

---

## Phase 4 — Service-extension recipe and dependency graph

**Goal.** Make adding the next service to the manifest a repeatable procedure, and
write down the dependency graph that apply uses for the fail-closed check.

**Inputs.**
- Phase 1 to Phase 3 outputs.
- How a released service is already wired: [`ansible/roles/garage_bucket_provision/`](./ansible/roles/garage_bucket_provision/),
  [`.kiro/specs/consumer-object-storage/`](./.kiro/specs/consumer-object-storage/) (the most recent block added),
  [`.kiro/specs/svc-03-object-storage/`](./.kiro/specs/svc-03-object-storage/).
- [`docs/TESTING.md`](./docs/TESTING.md) (dependency-order spine),
  [`.kiro/steering/service-installer.md`](./.kiro/steering/service-installer.md),
  [`composition-wiring.md`](./.kiro/steering/composition-wiring.md),
  [`.kiro/steering/structure.md`](./.kiro/steering/structure.md).
- Install runbooks under [`infra/projects/`](./infra/projects/), one per released
  service (for example [`svc-01-sql-database`](./infra/projects/svc-01-sql-database/),
  [`svc-03-object-storage`](./infra/projects/svc-03-object-storage/),
  [`svc-06-identity-provider`](./infra/projects/svc-06-identity-provider/),
  [`svc-07-secrets-manager`](./infra/projects/svc-07-secrets-manager/),
  [`svc-08-internal-pki`](./infra/projects/svc-08-internal-pki/),
  [`svc-09-reverse-proxy`](./infra/projects/svc-09-reverse-proxy/),
  [`svc-10-internal-dns`](./infra/projects/svc-10-internal-dns/),
  [`svc-17-18-observability`](./infra/projects/svc-17-18-observability/),
  [`mailcatcher`](./infra/projects/mailcatcher/)).

**Prompt.**

```text
Phase 4 of MANIFEST-PLANNING.md (gap 12, and the dependency graph needed by decision
D4). Read the Phase 4 inputs and the Phase 1 to 3 specs. Produce two things, without
changing code, roles or existing specs.

A. A steering-style recipe at .kiro/steering/manifest-service-extension.md (to be
created) that states, as a checklist, what adding or changing a service in the
manifest requires: the manifest block and its Phase 1 rules (derived defaults, cross
fields, quotas, reserved names), the schema change, the validator change, the
onboarder role composition (composing existing roles, never reimplementing them),
the dependency-graph entry, the handoff section and its secret references, the
example manifest and expected handoff file, the tests per layer (Phase 6), the doc
updates, the ADR trigger, and the rule that a service enters the manifest only after
it is released. Derive the checklist from what the object_storage block did, citing
the files it touched. Use the format of the existing steering files (front matter
with an inclusion mode; ask me which mode).

B. The dependency graph for the released services as a spec design appendix at
.kiro/specs/manifest-apply-entrypoint/dependency-graph.md (to be created) with: each
node (SVC-01, 03, 06, 07, 08, 09, 10, 17/18, mail catcher, platform foundation),
its direct dependencies, which dependencies are internal to a service (resolved
silently) and which are platform services that must already be installed
(fail closed), the install command for each platform service taken from its runbook
and playbook, and the probe that proves it is installed. Draw the graph in Mermaid
with the ELK layout. Verify every edge against the roles, playbooks and runbooks;
mark an edge unverified if you cannot, and never infer one from names alone.

Ask me before choosing between real alternatives.
```

**Expected outputs.**
- `.kiro/steering/manifest-service-extension.md` (to be created).
- `.kiro/specs/manifest-apply-entrypoint/dependency-graph.md` (to be created).

**Done-check.**
- Every edge in the graph is verified or marked unverified, with a source.
- Each platform service has an install command and a probe.
- The recipe, followed literally for `object_storage`, would reproduce what exists today.

---

## Phase 5 — Example manifests

**Goal.** Provide worked examples that serve three purposes: documentation, test
fixtures, and few-shot material for an AI that authors manifests.

**Inputs.**
- Phase 1 to Phase 4 outputs.
- [`infra/projects/dronefleet/consumer-manifest.yml`](./infra/projects/dronefleet/consumer-manifest.yml)
  (the existing real example), [`infra/projects/_TEMPLATE/`](./infra/projects/_TEMPLATE/).
- [`tests/fixtures/`](./tests/fixtures/), [`tests/installer/fixtures/`](./tests/installer/fixtures/).
- The offline validator command from the
  [reference](./docs/CONSUMER-MANIFEST-REFERENCE.md#validation-offline).

**Prompt.**

```text
Phase 5 of MANIFEST-PLANNING.md: write the example consumer manifests. Read the Phase
5 inputs and the Phase 1 to 4 specs. Create the files below under
docs/examples/consumer-manifests/ (to be created). Use placeholders only: slugs like
example-*, platform.example.test, no real hosts, tokens or addresses
(documentation-testing.md). Do not change existing files. The examples target the v2
contract, so mark in a README in that directory which examples are valid today
against scripts/installer/consumer_manifest.py (check by running its --check mode)
and which depend on v2 features not yet implemented.

Valid examples, each as <name>.yml with a sibling <name>.handoff.yml showing the
expected handoff per the Phase 2 spec (status values, endpoints, secret references,
notes) and a header comment stating what it demonstrates:
  1. minimal            slug only (the smallest valid v2 manifest)
  2. database-only      database block, defaults vs explicit
  3. sso-spa            sso with a public-spa app, roles and default_role
  4. api-and-secrets    sso api client with jwt-profile plus secrets block
  5. object-storage     private buckets, and a second example with website buckets
  6. workload-expose    workload plus expose, with ${expose.host} substitution
  7. full-dronefleet    every block, matching the real dronefleet project
  8. dev-flags          dev_mode and allow_register, valid in a dev policy
Invalid examples, each as <name>.invalid.yml with a sibling <name>.errors.yml showing
the expected structured errors (stable code, field path, message):
  9. duplicate-key, 10. unknown-top-level-key, 11. reserved-host,
 12. host-collision-with-other-project (describe the registry state it assumes),
 13. expose-without-workload, 14. undefined-substitution-variable,
 15. quota-exceeded, 16. dev-flag-denied-in-prod-policy,
 17. missing-platform-service (valid manifest; expected failure at apply, with the
     missing_platform_service error and install command),
 18. bad-slug-and-identifiers.
Then write docs/examples/consumer-manifests/README.md explaining each example, the
validator command, and which tests use which example. Annotate every shell block with
a doctest tier. Stop and list the files.
```

**Expected outputs.** In `docs/examples/consumer-manifests/` (to be created): 8 valid
manifests with expected handoff files, 10 invalid cases with expected error files, and a README.

**Done-check.**
- Every service block is demonstrated by at least one valid example.
- Each invalid example fails with exactly the error it documents.
- The README says which examples already validate today and which need v2.
- No example contains a real host, token or address.

---

## Phase 6 — Test plans

**Goal.** Define how every contract requirement is proven, using the repo's existing
test layers, plus the end-to-end AI scenario.

**Inputs.**
- Phase 1 to Phase 5 outputs.
- [`.kiro/steering/testing-strategy.md`](./.kiro/steering/testing-strategy.md)
  (test categories, runtime-wiring contract, live-shape fixtures, agent live-test
  authorization), [`docs/TESTING.md`](./docs/TESTING.md).
- Existing consumer tests under [`tests/installer/`](./tests/installer/), for example
  [`test_consumer_manifest.py`](./tests/installer/test_consumer_manifest.py),
  [`test_consumer_manifest_properties.py`](./tests/installer/test_consumer_manifest_properties.py),
  [`test_consumer_onboarding_integration.py`](./tests/installer/test_consumer_onboarding_integration.py),
  [`test_consumer_expose_route_wiring.py`](./tests/installer/test_consumer_expose_route_wiring.py),
  [`test_consumer_handoff_org_id.py`](./tests/installer/test_consumer_handoff_org_id.py),
  [`test_consumer_swap_gate.py`](./tests/installer/test_consumer_swap_gate.py).
- Specs: [`runtime-wiring-contract-tests`](./.kiro/specs/runtime-wiring-contract-tests/),
  [`live-acceptance-gate`](./.kiro/specs/live-acceptance-gate/),
  [`teardown-parity-contract`](./.kiro/specs/teardown-parity-contract/),
  [`spec-completeness-guard`](./.kiro/specs/spec-completeness-guard/),
  [`agent-live-test-authorization`](./.kiro/specs/agent-live-test-authorization/).
- [`pytest.ini`](./pytest.ini), [`.gitlab-ci.yml`](./.gitlab-ci.yml).

**Prompt.**

```text
Phase 6 of MANIFEST-PLANNING.md: write the test plans. Read the Phase 6 inputs, the
requirement IDs (MC-, HO-, AP-) from the Phase 1 to 3 specs, and the examples from
Phase 5. Write to .kiro/specs/manifest-v2-contract/test-matrix.md,
.kiro/specs/consumer-handoff-artifact/test-matrix.md and
.kiro/specs/manifest-apply-entrypoint/test-matrix.md (all to be created; test-matrix.md
is an allowed supporting file in spec-lifecycle.md), plus
.kiro/specs/manifest-apply-entrypoint/e2e-ai-scenario.md (to be created). Do not write
test code and do not run live tests.

Each matrix row: requirement ID, test layer, test name (proposed file under
tests/installer/ following the existing naming), the example manifest it uses, what
it asserts, whether it is offline or requires-infra, and whether it blocks merge.
Layers to cover: unit and property tests of the validator and derivation; JSON
Schema conformance of manifests and of handoff files; golden handoff comparison per
example; negative and security tests (every invalid example, reserved names,
cross-project uniqueness, quotas, env-gated dev flags, no secret value anywhere in
the handoff, no token on argv); idempotent re-run (changed=0 and an unchanged
handoff); locking and concurrency; plan and status operations; runtime-wiring
contract tests for the apply entry point and for expose-at-apply; teardown parity;
degraded mode per dependency; live acceptance per service block (marked
requires-infra, with the live-acceptance-gate backlog linkage required by
spec-lifecycle.md, and noting the Agent Live-Test Authorization rules).

The e2e AI scenario defines the acceptance test for the end goal: (1) a fixed
project description is given to a generative-AI agent with only the AI authoring
guide and the JSON Schema; (2) it writes a manifest; (3) validate returns no errors
or the agent corrects from the structured errors within N attempts; (4) apply runs on
a throwaway cluster; (5) the agent reads the handoff and deploys a sample app;
(6) the app reaches its database, authenticates a user, writes to a bucket and
answers through its exposed URL. State the pass criteria, the attempt budget, the
throwaway-cluster requirements, and what is measured (attempts, errors by code,
elapsed time). Mark clearly what needs a live cluster.

End with a coverage table: every MC-, HO- and AP- requirement has at least one
offline test or an explicit, linked deferral. Ask me before choosing between real
alternatives.
```

**Expected outputs.** Three `test-matrix.md` files and `e2e-ai-scenario.md` under the
new spec folders (to be created).

**Done-check.**
- Every requirement ID has an offline test, or a live test with a linked backlog entry.
- Every invalid example from Phase 5 is covered by a negative test.
- The end-to-end scenario has measurable pass criteria and an attempt budget.

---

## Phase 7 — Documentation rewrites

**Goal.** Rewrite and add the documentation so the manifest is presented as the
centerpiece and the docs match the approved specs.

**Inputs.**
- Phase 1 to Phase 6 outputs.
- Documents to change: [`README.md`](./README.md),
  [`docs/CONSUMER-MANIFEST-REFERENCE.md`](./docs/CONSUMER-MANIFEST-REFERENCE.md),
  [`docs/CONSUMER-JOURNEY.md`](./docs/CONSUMER-JOURNEY.md),
  [`docs/TESTING.md`](./docs/TESTING.md),
  [`docs/README.md`](./docs/README.md),
  [`.kiro/steering/product.md`](./.kiro/steering/product.md),
  [`CHANGELOG.md`](./CHANGELOG.md).
- [`.kiro/steering/documentation-strategy.md`](./.kiro/steering/documentation-strategy.md),
  [`documentation-types.md`](./.kiro/steering/documentation-types.md),
  [`documentation-testing.md`](./.kiro/steering/documentation-testing.md).

**Prompt.**

```text
Phase 7 of MANIFEST-PLANNING.md: draft the documentation changes. Read the Phase 7
inputs and the approved Phase 1 to 6 specs. Work on one branch and follow
documentation-strategy.md, documentation-types.md and documentation-testing.md. These
documents describe behaviour that is not implemented yet, so: put the new text in
place but mark every command that does not run today as <!-- doctest: display-only -->
and add a visible "available from <version>" note; do not remove text that describes
current behaviour until the implementation lands. List in your summary which edits
must be merged together with the implementation (documentation ships with behaviour).

Deliver, using one authoritative source per fact and links instead of copies:
1. docs/CONSUMER-MANIFEST-REFERENCE.md (reference mode): rewritten around the v2
   schema; the field table generated from or checked against the JSON Schema; fix
   the secrets.path and top-level allowlist contradictions; document derived
   defaults, substitution, quotas, reserved names, env-gated flags, plan and status
   and the converge-up semantics.
2. docs/AI-MANIFEST-AUTHORING.md (to be created; how-to plus reference for an AI
   agent): the contract in the order an agent needs it: minimal manifest, the schema
   location, derived defaults, the structured error codes and how to fix each, the
   dependency fail-closed behaviour, how to read the handoff artefact, how to get the
   first credential, where the platform stops and the app developer starts, worked
   examples from docs/examples/consumer-manifests/. Write it so that it can be given
   to an agent as its only context.
3. docs/CONSUMER-JOURNEY.md (how-to mode): the end-to-end walkthrough rewritten around
   validate, plan, apply, read the handoff, deploy the app; a provision-then-test
   walkthrough per documentation-testing.md.
4. A reference for the handoff artefact (docs/CONSUMER-HANDOFF-REFERENCE.md, to be
   created), generated from or checked against its JSON Schema.
5. README.md: the "Use the platform from your project" path around the manifest, and a
   short pointer to the AI authoring guide. Keep it concise.
6. docs/TESTING.md and docs/README.md: the new test layers and the doc index.
7. .kiro/steering/product.md: the flagship scenario and the primary user, now
   including the AI agent as a consumer of the manifest.
8. CHANGELOG.md: an Unreleased entry per the repo's conventions.
Flag any contradiction you find between documents and the specs instead of
resolving it silently. Annotate every shell block with a doctest tier.
```

**Expected outputs.** Edited: `README.md`, `docs/CONSUMER-MANIFEST-REFERENCE.md`,
`docs/CONSUMER-JOURNEY.md`, `docs/TESTING.md`, `docs/README.md`,
`.kiro/steering/product.md`, `CHANGELOG.md`. New: `docs/AI-MANIFEST-AUTHORING.md` and
`docs/CONSUMER-HANDOFF-REFERENCE.md` (both to be created).

**Done-check.**
- Each fact has one authoritative home, and other documents link to it.
- The contradictions listed under gap 3 are gone.
- Every shell block carries a doctest tier, and commands that do not run yet are `display-only`.
- A list of edits that must ship with the implementation is included.

---

## Phase 8 — Reconcile existing specs

**Goal.** Bring existing specs in line with the new contract without rewriting history,
per [`spec-lifecycle.md`](./.kiro/steering/spec-lifecycle.md) ("Evolution").

**Inputs.**
- Phase 1 to Phase 3 specs and the Phase 0 ADRs.
- Specs to reconcile:
  [`project-consumer-onboarding`](./.kiro/specs/project-consumer-onboarding/),
  [`consumer-last-mile-hello-workload`](./.kiro/specs/consumer-last-mile-hello-workload/),
  [`consumer-object-storage`](./.kiro/specs/consumer-object-storage/),
  [`feature-consumer-handoff-org-id`](./.kiro/specs/feature-consumer-handoff-org-id/),
  [`fix-consumer-manifest-app-type-mapping`](./.kiro/specs/fix-consumer-manifest-app-type-mapping/),
  [`fix-consumer-expose-route-and-gateway-docs`](./.kiro/specs/fix-consumer-expose-route-and-gateway-docs/),
  [`openbao-workload-auth`](./.kiro/specs/openbao-workload-auth/),
  [`zitadel-spa-pkce-onboarding`](./.kiro/specs/zitadel-spa-pkce-onboarding/),
  [`feature-traefik-route-forward-auth`](./.kiro/specs/feature-traefik-route-forward-auth/).
- [`tests/installer/test_validation_completeness.py`](./tests/installer/test_validation_completeness.py)
  and [`.kiro/specs/spec-completeness-guard/`](./.kiro/specs/spec-completeness-guard/).

**Prompt.**

```text
Phase 8 of MANIFEST-PLANNING.md: reconcile the existing specs with the Phase 1 to 3
specs. Read the Phase 8 inputs. For each existing spec listed, decide one of:
unchanged, amended (a dated "Superseded by / amended by" note and the specific
requirement changes), or superseded in part (which requirements move to which new
requirement ID). Do not rewrite or delete history and do not edit validation
evidence; follow the "Historical records are superseded or appended" rule in
.kiro/steering/documentation-types.md.

Produce a reconciliation table at .kiro/specs/manifest-v2-contract/reconciliation.md
(to be created): spec, decision, affected requirement IDs both sides, the reason, and
the exact note text to append. Then apply only the "append a note" edits to the
existing spec files, one commit per spec, after I approve the table. Check that
tests/installer/test_validation_completeness.py and the spec-completeness checks
still pass after the edits by running them (offline). Report any conflict between an
existing spec and the new contract as an open item instead of resolving it.
```

**Expected outputs.** `.kiro/specs/manifest-v2-contract/reconciliation.md` (to be created)
and appended notes in the existing specs, after approval.

**Done-check.**
- Each listed spec has a recorded decision with affected IDs on both sides.
- Existing validation evidence is untouched, and completeness checks pass.
- Conflicts are listed as open items.

---

## Phase 9 — Implementation task breakdown

**Goal.** Turn the approved specs into reviewable implementation increments. Run this
phase **only after** Phases 0 to 8 are approved.

**Inputs.** All previous outputs. [`.kiro/steering/dev-workflow.md`](./.kiro/steering/dev-workflow.md),
[`git-workflow.md`](./.kiro/steering/git-workflow.md),
[`testing-strategy.md`](./.kiro/steering/testing-strategy.md),
[`PLANNING.md`](./PLANNING.md) (work-stream IDs, `WS-n`).

**Prompt.**

```text
Phase 9 of MANIFEST-PLANNING.md: break the approved specs into implementation
increments. Read every spec and ADR produced in Phases 0 to 8 and
.kiro/steering/dev-workflow.md. Only run this if I confirm that Phases 0 to 8 are
approved. Do not write production code in this phase.

Produce one ordered backlog in .kiro/specs/manifest-v2-contract/implementation-plan.md
(to be created): vertical slices that are each independently reviewable and
releasable, for example (1) JSON Schema plus all-errors validator with derived
defaults and substitution, (2) quotas, reserved names and uniqueness, (3) dependency
closure and the missing_platform_service error, (4) handoff writer, (5) expose at
apply and the ready-guest contract, (6) the apply, plan and status entry points with
locking, (7) slug registration automation, (8) secret-zero delivery, (9) docs that
ship with each slice. For each slice give: the requirement IDs it satisfies, the
files it will touch, its tests (from the Phase 6 matrices), its documentation
changes, its risks, and the live-acceptance backlog entries it creates (add them to
PLANNING.md as WS ids only after I approve). Keep each slice small enough for one
branch and one merge request. State the order and why. Ask me before reordering.
```

**Expected outputs.** `.kiro/specs/manifest-v2-contract/implementation-plan.md` (to be created).

**Done-check.**
- Each slice traces to requirement IDs and has tests and documentation named.
- Slices are independently releasable, and the order is justified.
- Live acceptance runs have tracked backlog entries.

---

## Open questions carried through the phases

These were open when this file was written. Each phase prompt asks the agent to
present options and let you choose.

| Question | Decided in |
|---|---|
| How the app obtains its first credential (secret-zero): wrapped `secret_id`, staged file on the ready guest, or trusted-entity auth | Phase 2, informed by Phase 0 |
| How slugs are registered without a human: automatic merge, quota, approval, reservation expiry | Phase 3, informed by Phase 0 |
| Which platform-wide services (SVC-08, 09, 10, 17/18, mail catcher) get opt-in blocks and which are only reported in the handoff | Phase 1 and Phase 2 |
| Where the handoff file lives and whether it is committed | Phase 2 |
| Authority between the JSON Schema and the Python validator | Phase 1 |
| The steering inclusion mode for the extension recipe | Phase 4 |
| Whether auto-install of missing platform services is ever introduced (out of scope now) | Future, after Phase 3 |
