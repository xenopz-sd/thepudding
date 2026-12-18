# Consumer Journey Runbook — from a manifest to a running application

| | |
|---|---|
| **Document type** | How-to guide: the end-to-end walkthrough from the consumer's side. Field facts are in the [manifest reference](CONSUMER-MANIFEST-REFERENCE.md), commands and exit codes in the [apply reference](CONSUMER-APPLY-REFERENCE.md), the handoff file in the [handoff reference](CONSUMER-HANDOFF-REFERENCE.md). |
| **Audience** | A project team (the *consumer*) and the platform operator. An AI agent should use the [AI authoring guide](AI-MANIFEST-AUTHORING.md), which is this journey written for an agent. |
| **Owner** | Platform operator (repository owner). |
| **Review trigger** | A change to the apply flow, the handoff, the ready guest or a consumed service. |

This is **distinct from the per-service install runbooks**. Those (for example
[the consumer database install runbook](../infra/projects/dronefleet/INSTALL-RUNBOOK.md)) stand up one service from nothing and test it.
This runbook is the consumer's story across all the services a project consumes at once:
**declare, validate, register, plan, apply, read the handoff, deploy the app.**

- **Specs:** [`project-consumer-onboarding`](../.kiro/specs/project-consumer-onboarding/) (today's flow), [`manifest-v2-contract`](../.kiro/specs/manifest-v2-contract/), [`consumer-handoff-artifact`](../.kiro/specs/consumer-handoff-artifact/), [`manifest-apply-entrypoint`](../.kiro/specs/manifest-apply-entrypoint/)
- **ADRs:** [0019](../.kiro/decisions/0019-per-project-svc01-consumer-root-pattern.md), [0020](../.kiro/decisions/0020-manifest-driven-consumer-onboarding-orchestrator.md), [0030](../.kiro/decisions/0030-consumer-manifest-is-the-platform-contract.md), [0031](../.kiro/decisions/0031-platform-app-boundary-ready-guest-and-handoff.md), [0032](../.kiro/decisions/0032-fail-closed-platform-dependencies.md), [0033](../.kiro/decisions/0033-handoff-artefact-contract.md)

> **Two flows, one journey.** The flow in this runbook has two forms.
>
> - **v0.18.0 (still works):** declare a v1 manifest, run the orchestrator playbook with `-e` flags, read a printed banner, and deploy the workload with a separate playbook.
>   Three steps are manual: reserve the slug, reserve host indices, copy `infra/projects/_TEMPLATE/`.
> - **From v0.19.0:** a v2 manifest, `register`, `plan`, one `apply` command, a machine-readable
>   [handoff file](CONSUMER-HANDOFF-REFERENCE.md), and a ready workload guest. The v2 commands below need a cluster, so the documentation checks do not run them.
>
> Each step shows the v2 form first and keeps the v0.18.0 form underneath.
>
> **Local mode (one developer, one workstation):** the [README quick start](../README.md#quick-start) covers Steps 0 to 5 with the
> one-time workstation setup and one `apply --install-missing`; this journey explains each step and the team (GitLab) flow.

> **Placeholders only.** No example contains a real credential or hostname. The DB password, the S3 secret key and the OIDC client secret are
> **OpenBao-mediated**: generated at provision, written to OpenBao under the project's path, and **never echoed** to stdout, written to the
> handoff file or committed. The application fetches them through its own OpenBao agent sidecar, never from a repo.

> **Doctest tiers.** Offline commands carry `<!-- doctest: offline -->`, commands that need a live cluster carry `<!-- doctest: requires-infra -->`,
> commands that do not run yet (v2) or only illustrate carry `<!-- doctest: display-only -->`. Rules:
> [`documentation-testing.md`](../.kiro/steering/documentation-testing.md).

---

## The journey at a glance

```mermaid
---
config:
  layout: elk
---
flowchart LR
  M["1 declare<br/>consumer-manifest.yml"] --> V["2 validate<br/>offline, all errors"]
  V --> R["3 register the slug<br/>(once)"]
  R --> P["4 plan<br/>read-only"]
  P --> A["5 apply<br/>one command"]
  A --> H["6 read the handoff<br/>consumer-handoff.yml"]
  H --> D["7 deploy the app<br/>on the ready guest"]
  D --> S["status<br/>pending becomes converged"]
  A -.->|"exit 4 or 8: a platform service is missing or silent"| OP["operator installs it,<br/>then apply again"]
```

What the platform does and what you do:

| The platform (apply) | You, from the handoff |
|---|---|
| Provisions the database, ZITADEL org and apps, OpenBao policy and AppRole, buckets, the workload guest | Chooses and builds the app |
| Bridges every secret the app needs to a path its role can read | Builds the app environment from `app_secret_refs` |
| Stages the first credential and runs the OpenBao agent sidecar | Reads the rendered `secrets.env`, never the credential files |
| Registers the Traefik route and reports `expose` as `pending` | Makes the app listen on `expose.backend.port` and serve the health path |

### What gets wired

The services a manifest wires and how the app reaches them. This holds for both flows.

```mermaid
---
config:
  layout: elk
---
graph TD
    Dev["Platform consumer<br/>(Developer B)"]
    Manifest["1. Declare<br/>consumer-manifest.yml"]
    Orc["2. Run the orchestrator<br/>project-consumer-bootstrap.yml"]

    subgraph Wired["3. Wired services"]
        DB["Per-project PostgreSQL<br/>VLAN 100+ (private)"]
        SSO["ZITADEL org + SPA + API clients"]
        Secrets["OpenBao: policy-&lt;slug&gt; + KV path<br/>+ &lt;slug&gt;-workload AppRole"]
        WG["Workload guest (optional §B)<br/>LXC on project VLAN"]
    end

    App["4. Application workload<br/>(Docker Compose + Traefik)"]
    OpenBao["OpenBao primary<br/>(secrets by path, never echoed)"]

    Dev --> Manifest --> Orc
    Orc --> DB
    Orc --> SSO
    Orc --> Secrets
    Orc -. "if workload.enabled" .-> WG
    DB -. "password written to" .-> OpenBao
    SSO -. "OIDC client secret written to" .-> OpenBao
    Secrets --> OpenBao
    WG -->|"runs"| App
    App -->|"Agent/AppRole at container start"| OpenBao
    App -->|"connects to"| DB
    App -->|"OIDC login via"| SSO
```

---

## Step 0 — Before you start: who does what, and what must exist

**Who does what.** A project team (the *consumer*) declares what it needs. The **platform operator** installs the shared services
once. In the first release the run still needs the cluster's Proxmox token and the OpenBao admin token, and the agent or developer who
runs `apply` does so as the operator's own OS user (see the [trust model](CONSUMER-APPLY-REFERENCE.md#trust-model)). If you run your own
cluster with this repository, you are both.

| Step | v0.18.0 | v0.19.0 |
|---|---|---|
| Reserve a project slug and VLAN | a merge request appending the slug to [`infra/platform-foundation/projects.yaml`](../infra/platform-foundation/projects.yaml), created by `onboard_project.py` (see the [foundation README](../infra/platform-foundation/README.md#onboarding-a-new-project)); the operator merges. The VLAN ID is assigned sequentially and never reused. | `register --wait`: one merge request, checked by the `registry:gate` CI job; merged with no human when the operator has set up the scheduled `registry:merge` job, otherwise by a person. |
| Reserve host indices on the project VLAN | operator: a row per guest in [`infra/platform-foundation/host-indices.yaml`](../infra/platform-foundation/host-indices.yaml) (ADR-0015): the DB is index 0, the workload guest index 1 | derived and part of the same merge request |
| Create the project directory | copy `infra/projects/_TEMPLATE/` to `infra/projects/<slug>/` and write `consumer-manifest.yml` there | the `_TEMPLATE/` copy is part of the same merge request |
| Install the platform services the manifest needs | operator, once, each by its own runbook | local mode: `apply --install-missing` installs them in order; GitLab mode: the operator, once, and apply names what is missing (exit 4) |
| Run the orchestrator | operator: the playbook with `-e` flags (Step 5) | `apply`, with two arguments |
| Consume the result | consumer: Steps 6 and 7, plus the SSO notes below | consumer: the handoff file |

**Services that must already be running in GitLab mode, or without `--install-missing`** (each installed by its own runbook, see the
[README index](../README.md#whats-in-the-box)): the platform prerequisites, SVC-07 OpenBao, SVC-09 Traefik, SVC-06
ZITADEL (with its backing SVC-01 database), and, for self-registration in dev, the mail catcher. The orchestrator's
preflight probes OpenBao and ZITADEL and stops, naming the missing one, before it changes anything.

**The workstation, once.** It needs systemd-resolved, NetworkManager managing its LAN connection (recommended) and the one-time
setup `sudo python3 scripts/installer/workstation_setup.py install` (a root-owned helper, one sudoers rule for it and the DNS
forwarder `thepudding-dns.service` on `127.0.0.153`). Apply then writes the route `10.<N>.0.0/16`, the SSH pin `Host 10.<N>.*` and
the platform's DNS files without a password; without the setup it stops with `workstation_route_missing` or
`workstation_dns_missing` (exit 2) and gives the setup command. Details: the
[apply reference](CONSUMER-APPLY-REFERENCE.md#local-mode-and-gitlab-mode).

**Cluster env file keys the orchestrator reads** (the gitignored file passed as `cluster_env_file`; template:
[`cluster.env.example`](../cluster.env.example)):

| Key | Used for |
|---|---|
| `PROXMOX_ENDPOINT`, `PROXMOX_API_TOKEN`, `PROXMOX_NODE_NAME`, `PROXMOX_LXC_TEMPLATE`, `PROXMOX_DATASTORE_ID` | creating the network slice and guests |
| `PROXMOX_SSH_PUBLIC_KEY_FILE` | SSH access to the new guests |
| `PROXMOX_HOST_LAN_IP`, `ADMIN_SOURCE_CIDR` | converging the host gateway for the project VLAN (WS-C44); `-e consumer_proxmox_host=<ip>` overrides the host |
| `OPENBAO_ADMIN_TOKEN` | the OpenBao writes (written there by SVC-07's bootstrap; the shell environment takes precedence, WS-C45) |
| `OPENBAO_TLS_SELF_SIGNED` | dev clusters whose OpenBao serves the self-signed mock certificate |
| `PLATFORM_ENVIRONMENT` | **From v0.19.0:** `dev`, `ci`, `acc` or `prod`. Absent means `prod`, the strictest. It decides whether `dev_mode` and `allow_register` are accepted and which limits apply. Set `dev` on a dev cluster. |
| `PLATFORM_DOMAIN` | the platform domain for the ZITADEL issuer and the `expose` hosts (`-e consumer_platform_domain=…` overrides it); the zone SVC-10 serves |
| `PLATFORM_INDEX` | the platform index N of every address `10.<N>.<vlan_id>.<host>` (0 to 255, absent = 0); written by `cluster_env_wizard.py --discover`. An installed platform keeps its index (`platform_index_mismatch`). |
| `PLATFORM_SDN_BRIDGE`, `PLATFORM_EGRESS_INTERFACE` | the bridge the SDN VLAN zone and the host gateway use, and the interface through which guest traffic leaves the host, where the gateway masquerades it (absent: `vmbr0`, and the egress follows the bridge). Set before the platform's first install. |
| `REGISTRATION_MODE` | `local` (apply registers projects in the clone and may install platform services) or `gitlab` (registration by merge request) |

**Guest VMIDs** are computed as `vlan_id * 1000 + host_index` (ADR-0022): on VLAN 101 the DB (index 0) is
`101000` and the workload guest (index 1) `101001`. A standing DB keeps the VMID recorded in the project's generated
inventory, so an older install is never re-created under a new ID (WS-C48). `-e consumer_svc01_vmid=<n>` overrides
it.

---

## Step 1 — Declare the Consumer_Manifest

A project declares the catalog services it consumes in one per-project file, `infra/projects/<slug>/consumer-manifest.yml`.
Only `slug` is mandatory, every block is optional, and `vlan_id` is never declared. The fields, defaults and rules are in the
[manifest reference](CONSUMER-MANIFEST-REFERENCE.md). The manifest says **what** the project needs and never how the app is built.

**From v0.19.0.** Write the least you need. The names the platform can derive (`db_name`, `org_name`, `policy`, the host, the TTLs) are left out:

<!-- doctest: display-only -->
```yaml
# infra/projects/<slug>/consumer-manifest.yml  (placeholders only)
schema_version: 2
slug: <slug>

database: {}                     # postgres, small

sso:
  app_registrations:
    - name: <slug>-web
      app_type: confidential-web
      redirect_uris: ["https://${expose.host}.${platform_domain}/auth/callback"]
  roles: [editor, reader]
  default_role: reader

secrets: {}                      # needed by the workload

object_storage:
  buckets: [attachments]         # -> bucket proj-<slug>-attachments

workload:
  enabled: true                  # a ready guest

expose:
  enabled: true                  # https://<slug>.<platform-domain>
  port: 8080
  health_path: /healthz
```

**Today (v1).** Every derivable field and the four TTLs are required, and `schema_version` is not accepted:


```yaml
# infra/projects/<slug>/consumer-manifest.yml  (placeholders only)
slug: <slug>

database:
  db_name: <slug>
  db_role: <slug>_app
  engine: postgres        # postgres (default) | mariadb
  tier: small             # small | medium

sso:
  org_name: proj-<slug>
  app_registrations:
    - name: <slug>-spa
      app_type: public-spa
      auth_method: none
      redirect_uris: ["https://<slug>.<platform-domain>/oauth/callback"]
    - name: <slug>-api
      app_type: api
      auth_method: jwt-profile

secrets:
  policy: policy-<slug>
  path: secret/data/<slug>
  workload_token_ttl: 3600
  workload_token_max_ttl: 14400
  secret_id_ttl: 86400
  secret_id_num_uses: 0

workload:                 # OPTIONAL — provision a guest to run the app on (§B)
  enabled: true           # false/absent (default) => no guest, strict no-op
  tier: small             # small (default) | medium
  count: 1                # >=1 (default 1); >1 reserved for a later increment
```

> **Prerequisite today:** the slug must already be in the Registry ([`infra/platform-foundation/projects.yaml`](../infra/platform-foundation/projects.yaml))
> and its host-index ledger row present. Onboard the slug via the onboarding script and merge-request flow first (Step 3). The orchestrator halts at
> preflight if the slug is absent, directing you there (Req 2.2).

---

## Step 2 — Validate offline, before anything changes

The validator is offline and side-effect-free. It reads the manifest (and, in v2, the schema, the policy file and the sibling manifests) and writes nothing.

**From v0.19.0.** It reports **all** errors in one run, each with a stable `code`, a JSON-pointer `path`, a `hint` and machine-readable `context`. With
`--cluster-env-file` it takes the environment and the platform domain from the cluster env file, so you never type either:

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check infra/projects/<slug>/consumer-manifest.yml \
  --format json --cluster-env-file <cluster-env-file>
```

Exit 0 is valid, 1 is a structure or rule error, 2 means it could not run, 3 means a policy denial (a reserved name, a collision, a quota, a flag that the environment denies).
The codes and what to do about each are in the [AI guide](AI-MANIFEST-AUTHORING.md#error-codes-and-how-to-fix-each). Worked examples with their expected errors are in
[`docs/examples/consumer-manifests/`](examples/consumer-manifests/README.md).

**Today (v1).** It names the first offending field (Req 1.6) or the offending, duplicate or unknown service entry (Req 1.7), and exits 0 or 1:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check infra/projects/acmefleet/consumer-manifest.yml
```

---

## Step 3 — Register the slug (once per project)

**Local mode** (`REGISTRATION_MODE` absent or `local`, one developer and one workstation): skip this step. `apply` registers the slug in your clone itself (registry row, host-index rows, `_TEMPLATE/` copy, uncommitted) with a VLAN above every one in the registry and on the cluster. The rest of this step is **GitLab mode** (`REGISTRATION_MODE=gitlab`, a team sharing the cluster).

**From v0.19.0.** `register` opens one merge request that carries the registry row, the derived host-index rows, your manifest and a copy of `infra/projects/_TEMPLATE/`.
A CI job merges it without a human if every gate rule holds, and `--wait` then brings your checkout current. No cluster credential is needed for this step.

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_apply.py register \
  --manifest infra/projects/<slug>/consumer-manifest.yml \
  --cluster-env <cluster-env-file> --wait 1800
```

Exit 3 means the gate or the daily limit denied it, 10 means it is not merged yet or the checkout is behind (follow the command in the error). Who may register, and the gate rules, are in the
[apply reference](CONSUMER-APPLY-REFERENCE.md#registration). If you skip this step, `apply` stops with exit 7 and prints this command.

**Today.** The three manual steps of Step 0: the onboarding merge request (`onboard_project.py`), the host-index rows, and the `_TEMPLATE/` copy. The dry run is in
[docs/TESTING.md](TESTING.md#project-onboarding-dry-run-vs-real).

---

## Step 4 — Plan (from v0.19.0)

`plan` validates, checks the registry and the dependencies, reads the current platform state and shows what `apply` would do. It writes nothing: not the registry, OpenBao, ZITADEL, Garage, Proxmox or the handoff, and it does not run Terraform.

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_apply.py plan \
  --manifest infra/projects/<slug>/consumer-manifest.yml \
  --cluster-env <cluster-env-file> --format json
```

Read `changes[]`: each has `block`, `resource`, `action` (`create`, `update`, `none`, `reconcile-remove`), `destructive` and `path`. Two things are destructive: an `sso.roles` list that removes the
roles it leaves out, and an explicit `expose.enabled: false`. `orphaned[]` lists platform resources of this slug that the manifest no longer mentions. Apply never deletes them. A service that is missing or silent is an
**error** (exit 4 or 8) and not a partial plan. A block that has no read-only path is `unknown` with the reason. `plan` on an applied, unchanged manifest returns only `none`.

---

## Step 5 — Apply the manifest

**Local mode:** add `--install-missing` and apply also installs the platform services the manifest needs first, the prerequisites included, in the proven order (and DNS and PKI for `expose` or `sso`). It is the README quick start's one command; the [apply reference](CONSUMER-APPLY-REFERENCE.md#local-mode-and-gitlab-mode) has the details.

**From v0.19.0.** One command, two required arguments. No `-e` flag, no second command to publish a route:

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_apply.py apply \
  --manifest infra/projects/<slug>/consumer-manifest.yml \
  --cluster-env <cluster-env-file> --format json
```

It validates, takes the lock, checks the slug is registered, computes the **dependency closure** and probes it, then runs the orchestrator, registers the `expose` route, delivers the ready workload guest and writes the
[handoff file](CONSUMER-HANDOFF-REFERENCE.md). The exit code tells you what happened. 0 means go to Step 6. 1, 2 and 3 mean fix the manifest or input and go back to Step 2. 4 and 8 mean a platform service is missing or silent: in local mode `--install-missing` installs a missing one; otherwise the operator acts, and you apply again. 5 is a failed step that is safe to retry. 6 and 7 mean wait for the lock or register the slug (Step 3). The full table, the result document and the lock rules are in the [apply reference](CONSUMER-APPLY-REFERENCE.md#exit-codes). Apply **converges up**: it creates and updates, and never deletes what you removed from the manifest. Run it again after any edit; an unchanged manifest reports every section `reused`.

**Today, a missing platform service stops the playbook before anything changes.** Preflight computes the platform services the declared blocks need
(the graph is `scripts/installer/consumer-dependency-graph.yaml`) and checks each one. A service that is **not installed** is reported as
`missing_platform_service` with the exact install command, and **every** missing service is listed in install order, so you can run the commands in
sequence. A service that is installed and **does not answer** (for example a sealed OpenBao) is `platform_service_unreachable`. A missing service wins over
an unreachable one. Run the printed command, which uses your own cluster env file path, then run the playbook again. Without `--install-missing` (and always in GitLab mode) apply never installs a service for you.

**Today.** The orchestrator playbook, run by the operator:

One sanctioned entry point performs the declared onboarding under the 4-phase
installer contract, **composing** the existing per-service onboarders (it never
reimplements them). `project_slug` is the only identity you pass; `vlan_id` is
resolved from the Registry.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/project-consumer-bootstrap.yml \
  -e cluster_env_file=cluster.dev.env \
  -e project_slug=<slug>
```

The four phases:

1. **Preflight (fail-closed gate)** — validate the manifest, resolve the VLAN
   from the Registry, and bounded-probe the declared dependencies (OpenBao
   unsealed, ZITADEL reachable). A failure here provisions nothing.
2. **Provision** — apply the per-project SVC01_Consumer_Root (`db/` root) on the
   project VLAN and configure PostgreSQL via the `postgres-server` role.
   A project VLAN and its network slice (VNet) are only created when the manifest
   declares a guest to place (`database` or an enabled `workload`). An **SSO-only
   or secrets-only manifest needs no VLAN**: the slug is still resolved from the
   Registry, but no VNet is required or created, and the preflight says so. When a
   slice is needed, the run also converges the host L3 gateway for the project VLAN
   (WS-C44), so the guests are reachable without a separate gateway run.
3. **Bootstrap** — compose the onboarders: the DB + least-priv app role (password
   → OpenBao), the OpenBao isolation triple + `<slug>-workload` AppRole, and the
   ZITADEL org + SPA/API clients (OIDC client secret → OpenBao).
4. **Health / handoff** — bounded health polls, then a completion summary naming
   the DB endpoint, SSO app IDs, and the OpenBao path + workload AppRole — secrets
   **by name/path only, never by value**.

**Re-runs are safe** (Req 6): a converged re-run changes nothing except a fresh, TTL-bounded workload
Secret_ID (minted on every run by design); a re-run after a partial failure completes only the remainder.
`ansible-playbook --check` is **not** supported for this orchestrator (WS-C43): use a plain re-run.
From v0.19.0 a new `secret_id` is minted only when the guest has none, the staged one is older than half its TTL, or you run `refresh-credential`, so an unchanged re-run changes nothing.

**Degraded mode** (Req 9): if OpenBao is sealed, ZITADEL is down, or the DB guest
is unreachable, the run halts non-zero naming the dependency with no partial
wiring. Bring the dependency back **only** via its own `svc-NN-bootstrap.yml`
automated path, then re-run.

---

## Step 6 — Read the handoff

**From v0.19.0.** Apply writes `infra/projects/<slug>/consumer-handoff.yml`, also when it stops for a missing or unreachable platform service (exit 4 and 8): a versioned YAML file with the status of each block, the endpoints, the secret **paths** (never values) with suggested
environment variable names, the first-credential contract, and consumption notes. It is git-ignored, classified Internal, and written even when the run stopped part way. Read the file, not the banner. Read `schema_version` first. The
complete field list is in the [handoff reference](CONSUMER-HANDOFF-REFERENCE.md), and a reader snippet is in the [AI guide](AI-MANIFEST-AUTHORING.md#read-the-handoff).

An excerpt (placeholders only). `expose` is `pending`: the route exists and the app does not answer yet. That is normal and does not fail the run:

<!-- doctest: display-only -->
```yaml
schema_version: 1
slug: example-web
environment: dev
platform_domain: platform.example.test
result: {status: succeeded, exit_code: 0, counts: {created: 3, reused: 0, pending: 1, failed: 0}, errors: []}
services:
  workload:
    status: created
    ready: true
    address: 10.0.108.11
  expose:
    status: pending
    waiting_for: {condition: app_health, observed: {result: backend_not_answering, http_status: 502}, checked_at: "2026-01-01T00:00:00Z"}
    url: https://example-shop.platform.example.test
    backend: {port: 8080, tls: terminate, health_path: /healthz}
```

**Today.** The completion summary printed by the `consumer_handoff` role is the only output. It names each item by path and never by value:

| Service | What the orchestrator wired | Where the secret lives |
|---|---|---|
| **Database** (SVC-01) | per-project PostgreSQL on VLAN 100+, DB + least-priv app role | source record at `secret/proj-<slug>/postgres`; bridged for the workload to `secret/data/<slug>/db` (field `database_url`, env `DATABASE_URL`) — see the [workload-readable DB path](CONSUMER-MANIFEST-REFERENCE.md#workload-readable-db-credential-path-authoritative) |
| **SSO** (SVC-06) | ZITADEL org (`sso.org_name`) + one OIDC app per `sso.app_registrations[]` entry, project roles per `sso.roles` | per app: `secret/proj-<slug>/zitadel/oidc/<app name>` (client id and, for confidential apps, the client secret); the issuer is `https://auth.<platform-domain>`; the completion summary prints the org id |
| **Secrets** (SVC-07) | `policy-<slug>` + KV path + `<slug>-workload` AppRole (renewable TTL) | AppRole `role_id`/`secret_id` handed off per PF FR-8 |

**Object storage** (SVC-03): declare `object_storage: {buckets: [<purpose>, ...]}` in the manifest. The
orchestrator creates buckets `proj-<slug>-<purpose>` and one bucket-scoped key whose fields (`access_key_id`,
`secret_access_key`, `endpoint`, `internal_endpoint`, `region`, `buckets`) land at `secret/proj-<slug>/garage`; the
handoff prints the path. Clients use path-style addressing and region `garage`. Details:
[manifest reference, `object_storage`](CONSUMER-MANIFEST-REFERENCE.md#object_storage-block) and the
[SVC-03 runbook, "Consuming the credentials"](../infra/projects/svc-03-object-storage/INSTALL-RUNBOOK.md#consuming-the-credentials-from-a-project).

Nothing in this table is ever echoed to stdout or committed — the completion
summary names each by **path**, never by value.

---

## Step 7 — Deploy the application

**From v0.19.0.** The platform stops at a **ready guest**: Docker and the Compose plugin are installed, the credential files are staged, the OpenBao agent sidecar runs and renders every secret the app may read into one
environment file, and the Traefik route points at `<guest address>:<expose.port>`. You deploy the app. The table of who does what is in the
[apply reference](CONSUMER-APPLY-REFERENCE.md#the-ready-guest). In short:

1. Read the handoff (Step 6) and build the app environment from `services.secrets.app_secret_refs` and the `public_env` values.
2. Write and start **your own** Compose project on the guest (`services.workload.access.ssh`). It reads the rendered `secrets.env` as its `env_file` and waits for the file, mounts the platform CA bundle if it verifies platform TLS, listens on
   `0.0.0.0:<expose.backend.port>` and serves `expose.backend.health_path`.
3. Use the OIDC scopes in `services.sso.token.scopes` and make the callback path equal the path in `redirect_uris`.
4. Run `status`. When the app answers, `expose` turns from `pending` to `converged`. `status --update-handoff` rewrites that one section of the file.

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_apply.py status \
  --manifest infra/projects/<slug>/consumer-manifest.yml \
  --cluster-env <cluster-env-file> --format json --update-handoff
```

The first `secret_id` the sidecar uses expires after `secrets.secret_id_ttl`. A long-running app needs `refresh-credential` before `expires_at`
(see [the first credential](CONSUMER-HANDOFF-REFERENCE.md#the-first-credential)). It needs no human and no admin token.

**Today.** The application deploys as a Docker Compose stack with the reference deployer (see [The last mile](#the-last-mile--where-your-workload-runs-b)). The text below describes it:

The application deploys as a Docker Compose stack, reverse-proxied by Traefik
(no directly-exposed host port for HTTP/HTTPS). At container start its **OpenBao
Agent** authenticates with the `<slug>-workload` AppRole and renders the DB
credential and OIDC client secret into the workload's environment — the day-2
secrets-retrieval path (`integration-boundaries.md` §2). The DB credential is read
from the agreed **workload-readable path** `secret/data/<slug>/db` (field
`database_url`, surfaced as `DATABASE_URL`); the authoritative definition of that
path lives in the
[Consumer_Manifest reference](CONSUMER-MANIFEST-REFERENCE.md#workload-readable-db-credential-path-authoritative).
The application then:

- connects to its private per-project PostgreSQL on the project VLAN;
- performs OIDC login against its ZITADEL SPA/API clients;
- reads any other project secrets from its OpenBao KV path.

The workload never holds a plaintext secret in a repo and never reaches another
project's VLAN — cross-project data flow, if ever needed, goes only via a
shared-services-VLAN service (`integration-boundaries.md` §6).

---

## Provision-then-test: from an empty cluster to a working app

This is the walkthrough for the consumer path. It follows [`documentation-testing.md`](../.kiro/steering/documentation-testing.md): (a) stand up the live dependencies from nothing, (b) run the apply, then (c) test what you built, with the
test inputs taken from the instance just created. The per-service walkthroughs stay in each service's install runbook. Today's flow, with its live tests, is Parts 1 to 5 of the
[consumer database install runbook](../infra/projects/dronefleet/INSTALL-RUNBOOK.md) and is `requires-infra`.

> **Throwaway cluster only.** Everything below creates real infrastructure. Run it on a throwaway Proxmox cluster that is listed in `scripts/installer/throwaway-clusters.yml` and armed by a human for the run
> (the Agent Live-Test Authorization rules in [`testing-strategy.md`](../.kiro/steering/testing-strategy.md)). Never on a shared, acceptance or production cluster.
> **From v0.19.0.** The commands that use `consumer_apply.py` need a cluster, so the documentation checks do not run them.

**(a) Stand up the platform from nothing.** Follow the dependency-ordered
[all-services walkthrough](TESTING.md#deploy-every-implemented-service-from-scratch-all-services-walkthrough) (platform foundation, SVC-07, SVC-10, SVC-08, SVC-09, SVC-06, SVC-03, and the mail catcher only if you
test self-registration). It carries the `requires-infra` commands and the health gate of each service. Set `PLATFORM_ENVIRONMENT=dev` and `PLATFORM_DOMAIN` in the cluster env file for a dev cluster, and install the
split-DNS and self-signed trust recipe on the machine that runs the checks ([browser reachability](#browser-reachability-recipe-dev-only)).

**(b) Offline preflight, then apply.** The preflight needs no cluster. It carries the `offline` tier when it runs today (v1). The v2 form is `display-only`:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
  --check infra/projects/acmefleet/consumer-manifest.yml
```

<!-- doctest: display-only -->
```bash
L="$HOME/venv/devinfra/bin/python scripts/installer/consumer_apply.py"
M="--manifest infra/projects/<slug>/consumer-manifest.yml --cluster-env <cluster-env-file> --format json"
$L register $M --wait 1800      # once per project
$L plan $M                     # read-only; expect only 'create' actions on a first run
$L apply $M                    # exit 0, expose is 'pending'
```

**(c) Test what you built.** Read the endpoint and ids **from the handoff you just produced**, not from a pre-existing instance. Then deploy your app (Step 7) and check each block from outside the guest:

<!-- doctest: display-only -->
```bash
# 1. the platform view: every block converged (expose becomes converged once the app answers)
$L status $M

# 2. the exposed URL answers through Traefik. <expose.url> and <expose.backend.health_path> come from the handoff.
#    Use --cacert with the CA bundle named in platform.pki.ca_bundle.control_node_path, or -k only in dev.
curl --cacert .pki/platform-root-ca.pem "<expose.url><expose.backend.health_path>"      # expect 200

# 3. idempotency: apply again. Expect exit 0, every section 'reused', and an empty plan.
$L apply $M
$L plan $M
```

Database, bucket and sign-in checks are the application's own endpoints (the app reads `DATABASE_URL`, writes an object, and signs a user in). The live acceptance tests that prove each block against a real cluster are specified in the
[apply test matrix](../.kiro/specs/manifest-apply-entrypoint/test-matrix.md) and the end-to-end AI scenario, [`e2e-ai-scenario.md`](../.kiro/specs/manifest-apply-entrypoint/e2e-ai-scenario.md). They are
`requires_infra`, not written yet, and tracked as deferred in the specs' `validation.md`. Tear down with the consumer clean-slate ([Reset](#reset)); `apply` works again afterwards without `register`.


---

## The last mile — where your workload runs (§B)

A consumer run reporting `failed=0` means **onboarded**, not yet **deployable**:
the database, SSO, and secrets are wired, but a workload still needs a host to
run on. This is the *last mile*. The **definition-of-done** is a reference
*hello-workload*: the Agent sidecar renders `DATABASE_URL` from the
Agent-rendered Rendered_Secret_File, the workload container starts only after the
sidecar is healthy (the `depends_on … service_healthy` swap-gate), and the
workload reports a `/healthz` **200** through Traefik-only ingress. A green
`/healthz` is the single "hello-workload healthy" signal that the project is
deployable.

Stand it up and prove it end-to-end — including the **fail-closed** half (Primary
sealed ⇒ no secret ⇒ workload never starts) — with the tier-annotated
provision-then-test walkthrough in the per-project install runbook
([`infra/projects/<slug>/INSTALL-RUNBOOK.md` Part 5](../infra/projects/dronefleet/INSTALL-RUNBOOK.md#part-5--hello-workload-the-last-mile-definition-of-done-tier-2-requires-infra));
this runbook cross-references it rather than restating it. A workload that
validates ZITADEL tokens also needs the dev issuer-reachability recipe in the
[SSO section below](#sso-consumption-dev-issuer-reachability-recipe-d).

### Where the workload runs — supported topologies (Req 2.6)

Three topologies are supported. All three stand the reference workload up via the
same existing `openbao-agent` role (no new agent wiring) and share the same
runtime prerequisites below.

**1. Dedicated workload guest (`workload.enabled: true`).** Declare the optional
[`workload` block](CONSUMER-MANIFEST-REFERENCE.md#workload-block) in the manifest.
The consumer flow provisions a dedicated LXC on the **project VLAN** (100+),
within the project's own per-project Terraform root/state, with its `host_index`
read from the host-index ledger (ADR-0015) and its IP computed via the NET-00
formula — never hand-chosen. Its hostname is the ADR-0021 role-code form
`workload-<vlan_id>-<instance>` (e.g. `workload-100-01`). `terraform destroy` /
the project clean-slate tears it down with the rest of the project (no orphan,
one-state-per-project — Req 2.5). This is the topology the Part-5 walkthrough
exercises.

**2. Co-locate on the DB guest.** If you onboarded **without** a `workload` block,
run the reference workload on the existing per-project DB guest by pointing the
stand-up play at the consumer inventory and overriding the target group — no
dedicated guest is provisioned:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/acmefleet-consumer.generated.yml \
  ansible/playbooks/hello-workload-deploy.yml \
  -e project_slug=acmefleet -e hello_workload_target=postgres
```

**3. Bring-your-own host.** Run the workload on a host you manage yourself
(outside the consumer flow's provisioning). You take responsibility for placing
the host on the project VLAN and for the runtime prerequisites below; point the
stand-up play at that host/group via `-e hello_workload_target=<group-or-host>`.

### Runtime prerequisites the `openbao-agent` role assumes

Whichever topology you choose, the host the workload runs on must satisfy the
prerequisites the `openbao-agent` role (and the swap-gate) depend on:

- **Docker + Compose present.** The workload is a Docker Compose stack (agent
  sidecar + app container). A dedicated workload guest (topology 1) and the DB
  guest (topology 2) get Docker CE + the Compose plugin from the `common` role
  (ADR-0003); a bring-your-own host (topology 3) must provide them itself.
  **Since slice S11 the consumer bootstrap also registers the published route (`expose`) and probes it once; the deploy step no longer does.**
  **Since slice S10 the consumer bootstrap makes a dedicated workload guest ready** (the `common` role, the staged AppRole
  files, the sidecar). `hello-workload-deploy.yml` no longer installs Docker or copies the credential: run the bootstrap
  first. On the DB guest or a bring-your-own host you must still run `common` and stage the credential yourself.
- **Reachability to the OpenBao Primary `10.0.20.10`.** The Agent sidecar logs in
  with the `<slug>-workload` AppRole and renders the secret from the Primary at
  container start; the host must reach it on the shared-services VLAN via the
  ADR-0004 host gateway.
- **Reachability to Traefik `10.0.20.12`.** HTTP/HTTPS ingress is **Traefik-only**
  via a Docker `Host()` label and the ADR-0018 cross-guest file-provider route —
  **never a host port** (`integration-boundaries.md` §1). A workload that
  validates ZITADEL tokens additionally needs the dev issuer-reachability recipe
  ([SSO section below](#sso-consumption-dev-issuer-reachability-recipe-d)) so its
  server-side JWKS fetch can reach + trust the issuer through Traefik.

If the Primary is sealed or unreachable, the Agent never renders the
Rendered_Secret_File, the sidecar never becomes healthy, and the workload never
starts — the fail-closed swap-gate the Part-5 walkthrough asserts explicitly.

---

## SSO consumption: dev issuer-reachability recipe (§D)

A workload that validates ZITADEL tokens has **two independent** issuer-
reachability problems, and solving one does not solve the other:

1. **Browser → issuer (and the app host).** The end user's browser must reach
   BOTH the ZITADEL login page / OIDC authorize-redirect endpoints AND the
   project app's own published host (to land on the registered redirect URI). In
   **production** this is the public, trusted-CA + real-DNS path and needs nothing
   extra. In **dev** the issuer is behind a self-signed cert, and the operator's
   machine resolves platform names only once it uses SVC-10 for the platform
   domain, so it needs the dev **browser-reachability recipe** (see
   ["Browser-reachability recipe" below](#browser-reachability-recipe-dev-only)):
   the one-time split-DNS setting for `<platform-domain>`, plus accepting the
   self-signed cert. Without it,
   `signinRedirect()` dead-ends and interactive login cannot complete (the §6 bug:
   "healthy but unusable"). This is the browser-side sibling of the API-container
   recipe — they are independent and BOTH are needed in dev.
2. **API container → issuer (server side).** The workload's **backend/API
   container** must reach the issuer host *from inside the container* to fetch
   the OIDC discovery document and the **JWKS** (the signing keys it validates
   access tokens against). This is a separate concern: it is a server-to-server
   call made by the container's runtime, not the browser, and it must both
   **resolve** the issuer hostname and **trust** the TLS certificate the issuer
   presents.

"Issuer reachable from the browser" is NOT the same as "issuer reachable **and
trusted** from the API container." A backend that logs in fine in a browser can
still fail at boot — or on the first token validation — with a DNS-resolution
error or an `x509: certificate signed by unknown authority` from the JWKS fetch,
because the container half of the problem was never addressed. The recipe below
addresses exactly that container half, **in dev only**.

> **Dev-only — mirrors the platform opt-in philosophy.** Everything in this
> section is a **development affordance that is OFF by default** and MUST NEVER
> be used in acceptance or production. It is the issuer-reachability sibling of
> the `openbao_dev_expose_secrets` opt-in and the SVC-07/09 self-signed mock
> posture (ADR-0013/0014): a conscious, per-deployment dev choice that never
> silently weakens the production posture. The **production** posture needs none
> of it — see [Production posture](#production-posture-the-non-dev-path) below.

### Why the container cannot reach the issuer in dev

In dev the issuer is served behind Traefik with a **self-signed** certificate
(SVC-09's `traefik_tls_self_signed` mock / the SVC-07 self-signed Primary posture —
no SVC-08 OpenBao CA yet). SVC-10 serves the platform zone, but consumer
containers do not use its resolver yet (that default is decided with SVC-08). So
from inside the API container:

- the issuer hostname (placeholder `auth.platform.example.test`) **does not
  resolve** through the guest's own resolver; and
- even once it resolves, the self-signed cert is **not trusted** by the
  container's default CA bundle, so the server-side JWKS fetch fails TLS
  verification.

```mermaid
---
config:
  layout: elk
---
graph LR
    Browser["End-user browser"]
    subgraph guest["Workload guest (project VLAN)"]
        API["API / backend container<br/>validates ZITADEL tokens"]
    end
    Traefik["Traefik ingress<br/>10.0.20.12 (self-signed in dev)"]
    ZITADEL["ZITADEL issuer<br/>auth.platform.example.test"]

    Browser -->|"1. login / redirect<br/>(dev: needs the browser-reachability recipe)"| Traefik
    API -->|"2. server-side JWKS fetch<br/>needs resolve + trust"| Traefik
    Traefik --> ZITADEL
```

### The recipe (dev-only)

Two cooperating pieces on the API container, both scoped to the dev deployment:

1. **Resolve the issuer host to the Traefik ingress IP** with a Compose
   `extra_hosts` alias. This adds an `/etc/hosts` entry inside the container so
   the issuer hostname resolves to Traefik (`10.0.20.12` per ADR-0004), which
   terminates TLS and routes to ZITADEL. This is the server-side analogue of the
   browser's DNS — the container gets no platform DNS otherwise.

2. **Tolerate the self-signed cert for the JWKS fetch.** Because dev serves a
   self-signed cert, the backend's OIDC/JWKS client must either trust that
   specific cert or (dev-only) skip verification — exactly the posture the
   OpenBao Agent already uses for its own dev login
   (`openbao_primary_tls_skip_verify` derived from `openbao_tls_self_signed`, see
   the [`openbao-agent` role README](../ansible/roles/openbao-agent/README.md#live-verification-requires-infra--the-self-signed-mock-cert-primary)).
   How you express "trust self-signed" is backend-specific (an OIDC-library flag,
   or mounting the self-signed CA into the container's trust store); the key
   point is it is a **dev-only switch**, never a committed production default.

The `extra_hosts` alias is an **illustrative Compose fragment** — a dev overlay
on the workload service, not a runnable command (shown as a plain YAML fragment,
no doctest tier — it is display-only like the manifest examples above):

```yaml
# DEV ONLY — never in acceptance/production. Placeholders only.
# Overlay on the workload (API) service in the dev Compose for the project.
services:
  workload:
    extra_hosts:
      # Resolve the ZITADEL issuer host to the Traefik ingress IP so the
      # API container's server-side JWKS/discovery fetch can reach it.
      - "auth.platform.example.test:10.0.20.12"
    environment:
      # Dev-only: let the backend's OIDC/JWKS client tolerate the self-signed
      # cert Traefik presents in dev. Backend-specific flag name; shown as a
      # placeholder. NEVER set in acceptance/production.
      - OIDC_ISSUER=https://auth.platform.example.test
      - OIDC_TLS_SKIP_VERIFY=true   # dev-only opt-in; default false
```

The reference hello-workload (see the per-project install runbook
[`infra/projects/<slug>/INSTALL-RUNBOOK.md`](../infra/projects/dronefleet/INSTALL-RUNBOOK.md))
demonstrates this overlay when it includes an SSO-consuming component, so a
consumer can copy it verbatim and substitute the real issuer host.

### Browser-reachability recipe (dev-only)

The API-container recipe above solves only the **server-side** (JWKS) half. In
dev an interactive OIDC login ALSO needs the **browser** half, applied on the
**operator's own machine** (fix-consumer-ingress-browser-reachable-oidc, §6): DNS
resolution and self-signed trust, for the browser.

1. **Resolve the platform domain through SVC-10** (once per machine). SVC-10's
   zone sends `*.<platform-domain>` to Traefik, so the issuer
   (`auth.<platform-domain>`) and every project app host under the platform domain
   resolve with no per-host entry. On Linux, `apply --install-missing` does it through
   the local forwarder on `127.0.0.153`: this platform's own
   `/etc/thepudding/dnsmasq.d/thepudding-<N>.conf` (`server=/<platform-domain>/10.<N>.20.25`) and
   `/etc/systemd/resolved.conf.d/thepudding-<N>.conf` (`DNS=127.0.0.153`,
   `Domains=~<platform-domain>`), never another platform's file (the first time on a
   workstation it needs the one-time setup); on macOS one
   `/etc/resolver/<platform-domain>` file. The commands, checks and the undo step are in the
   [SVC-10 runbook, A.5](../infra/projects/svc-10-internal-dns/INSTALL-RUNBOOK.md#a5--point-your-workstation-at-it-split-dns-once).

   The app host is the one the project declared via the consumer manifest
   `expose` block and registered as its OIDC redirect URI. An app host **outside**
   the platform domain is not in SVC-10's zone; map that one host to the Traefik
   ingress IP (`10.0.20.12`) in `/etc/hosts` instead.

2. **Accept the self-signed cert** Traefik presents in dev (SVC-09's
   `traefik_tls_self_signed` mock) in the browser — the one-time
   "proceed to site" / trust-this-cert step — for both the issuer and the app host.

Offline, you can confirm the routing through Traefik without relying on DNS:

<!-- doctest: offline -->
```bash
# Placeholders; exits 0 offline (|| true) and prints 000 when no cluster is reachable.
curl -sS --resolve "app.platform.example.test:443:10.0.20.12" -m 5 \
  -k "https://app.platform.example.test/" -o /dev/null -w '%{http_code}\n' || true
```

The live interactive-login walkthrough (authorize → callback with the registered
redirect URI) is `requires-infra` and lives in the per-project install runbook's
provision-then-test section.

### Production posture (the non-dev path)

In acceptance and production the recipe is **not used and not needed**:

- the issuer is served behind Traefik with a certificate from a **trusted CA**
  (the SVC-08 OpenBao CA issuing an internal cert, or an ACME/Let's Encrypt cert —
  `security-standards.md` "TLS and transport security"), so the API container's
  default CA bundle already trusts it — **no `OIDC_TLS_SKIP_VERIFY`, no mounted
  self-signed CA**; and
- the issuer hostname resolves through normal DNS (or SVC-10 for internal-only
  names), so **no `extra_hosts` alias** is required.

The dev `extra_hosts`/skip-verify switches MUST therefore be absent (or forced
off) in any non-dev deployment. Treating the self-signed/skip-verify path as
dev-only is the same discipline the rest of the platform applies to its mocks
and secret-exposure opt-ins: a reviewable knob whose default keeps the
production posture intact.

---


## SSO consumption: which org does a new user land in?
ZITADEL scopes every user to an **organization**. Onboarding creates your project's own org (`sso.org_name`, for example
`proj-<slug>`) and puts your project and its roles inside it. A user only sees those roles if they belong to **that** org.

**The rule (verified live on ZITADEL `v4.18.0`, Login V1).** A user who signs in or self-registers through the hosted login
lands in the org named by the **authorization request's scope**:

- request the scope `urn:zitadel:iam:org:id:<your org id>` and the user is created in, and signs in to, your project's org;
- leave it out and the user lands in the **instance default org**, where they hold none of your project's roles. Login
  succeeds, but your role claim is missing, so authorization fails later and the cause is not obvious.

So an app that offers self-registration must add that scope to its authorize request, next to `openid` and the project
audience/role scopes it already sends:

<!-- doctest: display-only -->
```text
scope=openid profile email urn:zitadel:iam:org:id:<your org id>
```

**Getting your org id.** The onboarding completion summary now prints it on an `SSO org id:` line, together with the exact
scope to request. It is a non-secret identifier, stable for the life of the org, so it is safe to put in your app's
configuration. If a run could not determine it, the line says so; the platform operator can then read it from the ZITADEL console
(organization details; this path is from ZITADEL's documentation and was not re-checked here) or from the admin API
(`POST /admin/v1/orgs/_search` by org name, which was confirmed live). The summary line was verified live (the printed id matched the id read from the ZITADEL admin API).

**Self-registration also needs two switches.**
1. The org's login policy must allow it. Set `sso.login_policy.allow_register: true` in your manifest (see the
   [manifest reference](CONSUMER-MANIFEST-REFERENCE.md#part-b--field-reference-v2)); omitted means the policy is left untouched.
2. New users must be able to receive their verification mail. In **dev** the platform provides a shared mail catcher that
   captures it (operator runbook: [`infra/projects/mailcatcher/INSTALL-RUNBOOK.md`](../infra/projects/mailcatcher/INSTALL-RUNBOOK.md));
   in production a real SMTP provider is required.

**Landing in the org does not grant a role by itself.** ZITADEL has no built-in default role, so a self-registered user has
no project role until something grants one. Declare `sso.default_role: <role key>` in your manifest (a key from `sso.roles`,
or `admin`/`member`/`viewer` when you declare none). Onboarding then creates one platform-owned ZITADEL action
(`platformDefaultRole`, Internal Authentication flow, Post Creation trigger) that grants that role on your project to every
user created in your org. It is verified live on ZITADEL `v4.18.0` for hosted self-registration. Set `default_role: false`
to remove it; omit the key to leave things untouched. Pick a **least-privilege** role: anyone who can register gets it, so
never use an administrative role. Users created some other way (for example by an admin in the console) were not tested
and may not receive it.

---

## Reset

To return a mis-onboarded project to a clean baseline before re-onboarding, use
the clean-slate reset documented in the per-project install runbook
([`infra/projects/<slug>/INSTALL-RUNBOOK.md` Part 4](../infra/projects/dronefleet/INSTALL-RUNBOOK.md#part-4--clean-slate-teardown-tier-2-requires-infra)).
It tears the consumer resources to baseline but **preserves** the Registry entry
and the `<slug>-infra` network slice (Req 7.7), and deletes the project's generated
inventory files once the teardown is verified (WS-C42):

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/project-consumer-bootstrap.yml \
  -e clean_slate=true -e clean_slate_confirm=force \
  -e cluster_env_file=cluster.dev.env \
  -e project_slug=<slug> \
  -e consumer_proxmox_host=<proxmox-lan-ip> \
  -e consumer_workload_vmid=<vlan_id * 1000 + 1>
```

`consumer_workload_vmid` is required when the manifest declares a workload guest (it is the confirmation token
for destroying it); `consumer_proxmox_host` lets the teardown run `pct` on the node. The DB VMID is read from the
project's generated inventory; if that file is gone, the teardown stops and asks for `-e consumer_svc01_vmid=<n>`. The
project teardown also removes the project's OpenBao tree `secret/proj-<slug>/` (all versions; never `secret/proj-shared-*`), its
ZITADEL organisation and its buckets, and gates on no residue in OpenBao.

**The whole platform.** After every project is torn down, the platform clean-slate removes every platform guest, the SDN zone
and VNets, and this platform's workstation route, SSH pin, DNS files and `~/.ssh/known_hosts.d/thepudding-<N>` (never another
platform's):
<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/platform-bootstrap.yml \
  -e cluster_env_file=cluster.dev.env \
  -e clean_slate=true -e clean_slate_confirm=force \
  -e platform_clean_slate_proxmox_host=<proxmox-lan-ip> -e platform_clean_slate_reboot=true \
  -e platform_clean_slate_remove_zone_occupants=true
```
It leaves the Proxmox API token working on the host (another clone may use it); add
`-e platform_clean_slate_revoke_host_access=true` to remove it on the host and from the cluster env file. The next
`apply --install-missing` from a clone without a token mints a new one (it replaces a token of the same name).
