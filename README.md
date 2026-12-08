<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/the-pudding-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/the-pudding-logo.png">
    <img alt="The Pudding — The proof is in the deployment." src="docs/assets/the-pudding-logo.png" width="480">
  </picture>
</p>

<p align="center">
  <b>Self-hosted, EU-first developer services on Proxmox — provisioned with Terraform, configured with Ansible, shipped as Docker Compose.</b>
</p>

<p align="center">
  <a href="./LICENSE.md"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <img alt="Proxmox VE" src="https://img.shields.io/badge/Proxmox%20VE-VM%20%2F%20LXC-E57000?logo=proxmox&amp;logoColor=white">
  <img alt="Terraform 1.6+" src="https://img.shields.io/badge/Terraform-1.6%2B-7B42BC?logo=terraform&amp;logoColor=white">
  <img alt="Ansible" src="https://img.shields.io/badge/Ansible-config-EE0000?logo=ansible&amp;logoColor=white">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose%20only-2496ED?logo=docker&amp;logoColor=white">
  <img alt="No Kubernetes" src="https://img.shields.io/badge/Kubernetes-none-lightgrey">
</p>

---

## Table of contents

- [What is The Pudding?](#what-is-the-pudding)
- [Design principles](#design-principles)
- [What's in the box](#whats-in-the-box)
- [Quick start](#quick-start)
- [Architecture at a glance](#architecture-at-a-glance)
  - [Addressing by example](#addressing-by-example)
  - [How Terraform keeps projects apart](#how-terraform-keeps-projects-apart)
  - [Onboarding a project](#onboarding-a-project)
- [Roadmap](#roadmap)
- [Documentation](#documentation)
- [Contributing](#contributing)
- [License](#license)

## What is The Pudding?

**The Pudding** is a catalog of standard, hardened developer services — SQL and
NoSQL databases, an identity provider, a secrets manager, reverse proxy, VPN mesh,
CI runners, container registry, observability, MQTT, model serving, OTA updates,
backup — that a platform operator stands up **once** on a Proxmox instance and
reuses for every new project. A **project** is your own custom-developed software,
deployed on that same Proxmox instance.

Instead of every team re-inventing a database, an IDP or a message broker, each
project gets its own isolated VLAN and consumes the shared services it needs.
Everything is infrastructure-as-code.

**The proof is in the deployment.** Because these services are already running,
you can build your software against real, deployed services from day one — not
mocks or a stack on your laptop. Your project proves it works correctly where it
will actually run, from the very start of its development lifecycle.

> [!NOTE]
> **This GitHub repository is a read-only mirror of tagged releases.** Development
> happens on the private primary repository at [git.xenopz.com](https://git.xenopz.com).
> See [Contributing](#contributing) for how to get involved.

## Design principles

| | Principle | In practice |
|---|---|---|
| 🇪🇺 | **Self-hosted, open source, EU-first** | The default for every service is the most credible option with European governance. Where none exists, it is flagged explicitly — never silently swapped for a non-EU SaaS. |
| 🧱 | **Proxmox VM/LXC only** | Every guest is provisioned with the [`bpg/proxmox`](https://registry.terraform.io/providers/bpg/proxmox/latest/docs) Terraform provider and configured by Ansible. **No Kubernetes, k3s or k0s.** |
| 🐳 | **Docker Compose is the deployment unit** | One Compose stack per service, exposed only through Traefik. |
| 🔒 | **VLAN-per-project multi-tenancy** | Each project gets its own dedicated VLAN with fully computed addressing. No shared "projects VLAN". |

The binding rules are in [`project-constitution.md`](./.kiro/steering/project-constitution.md).

## What's in the box

The platform foundation and eight shared services are released, plus a dev-only mail catcher, all live-validated on a throwaway cluster: SVC-07 (secrets), SVC-10 (internal DNS), SVC-08 (internal PKI), SVC-09 (reverse proxy), SVC-01 (SQL database), SVC-06 (identity provider), SVC-03 (object storage) and SVC-17/18 (observability). Install them in the order given in [docs/TESTING.md](./docs/TESTING.md#dependency-order-the-spine). To consume them from a project, see [Use the platform from your project](#use-the-platform-from-your-project).

| Component | Status | What it does | Runbook | Spec |
|---|---|---|---|---|
| **Platform prerequisites** | ✅ Released | Bootstraps the `terraform@pve` identity and token, the base LXC/VM template, the Proxmox SDN VLAN zone and shared VLAN 20, and the host L3 gateway / firewall / routing. | [Install runbook](./infra/platform-foundation/INSTALL-RUNBOOK.md) | [`platform-prerequisites-bootstrap`](./.kiro/specs/platform-prerequisites-bootstrap/) |
| **Network foundation** | ✅ Released | Per-project VLAN onboarding with computed VLAN IDs, subnets, host IPs and hostnames, backed by an append-only `projects.yaml` registry. | [Foundation README](./infra/platform-foundation/README.md) | [`platform-prerequisites-bootstrap`](./.kiro/specs/platform-prerequisites-bootstrap/) |
| **SVC-07 — Secrets manager** ([OpenBao](https://openbao.org)) | ✅ Released | OpenBao primary plus a Transit auto-unsealer on two LXCs, with automated install, init/unseal, onboarding and live contract tests. | [Install runbook](./infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md) | [`svc-07-secrets-manager`](./.kiro/specs/svc-07-secrets-manager/) |
| **SVC-09 — Reverse proxy** ([Traefik](https://traefik.io)) | ✅ Released | The shared HTTP/HTTPS ingress + TLS-termination edge on one LXC: Docker-label auto-discovery, HTTP→HTTPS redirect, an internal-only SSO-gated dashboard, and ownership of the shared `edge` network. Ships default-off mock stand-ins for the not-yet-built CA (SVC-08) and SSO (SVC-06). | [Install runbook](./infra/projects/svc-09-reverse-proxy/INSTALL-RUNBOOK.md) | [`svc-09-reverse-proxy`](./.kiro/specs/svc-09-reverse-proxy/) |
| **SVC-01 — SQL database** ([PostgreSQL](https://www.postgresql.org)) | ✅ Released | The dedicated-per-project relational database, delivered as a reusable Terraform root + Ansible role: `postgres:17` + a `postgres_exporter` sidecar, a least-privilege per-project app role, per-flag pgvector/PostGIS/TimescaleDB, nightly `pg_dump`, and credentials stored in OpenBao. MariaDB is a selectable strict-EU alternative. | [Install runbook](./infra/projects/svc-01-sql-database/INSTALL-RUNBOOK.md) | [`svc-01-sql-database`](./.kiro/specs/svc-01-sql-database/) |
| **SVC-06 — Identity provider** ([ZITADEL](https://zitadel.com)) | ✅ Released | The shared OIDC/SAML SSO backbone: one ZITADEL LXC on VLAN 20 fronted by Traefik, backed by its own dedicated SVC-01 PostgreSQL instance; masterkey + OIDC client secrets in OpenBao; idempotent per-project org/OIDC-app onboarding via a pure-Python management-API helper, with the provisioning token auto-minted at first-init and stored in OpenBao so a from-scratch bring-up onboards the first org with no human-minted token. | [Install runbook](./infra/projects/svc-06-identity-provider/INSTALL-RUNBOOK.md) | [`svc-06-identity-provider`](./.kiro/specs/svc-06-identity-provider/) |
| **SVC-17/18 — Observability** ([Prometheus](https://prometheus.io) + [Grafana](https://grafana.com) + [Loki](https://grafana.com/oss/loki/)) | ✅ Released | The shared metrics/dashboards/logs stack on three VLAN-20 LXCs: Prometheus (+ Alertmanager) with 30-day local TSDB and `file_sd`-generated scrape targets, Grafana fronted by Traefik, and Loki with Promtail shipping fleet-wide logs. Its v1 scrape set wires up the four already-built services (SVC-01/06/07/09). Ships default-off mock stand-ins for the not-yet-built CA (SVC-08), the un-registered Grafana OIDC client (SVC-06) and the GPU host (SVC-23). | [Install runbook](./infra/projects/svc-17-18-observability/INSTALL-RUNBOOK.md) | [`svc-17-18-observability`](./.kiro/specs/svc-17-18-observability/) |
| **SVC-03 — Object storage** ([Garage](https://garagehq.deuxfleurs.fr)) | ✅ Released (v0.17.0) | The shared S3-compatible store: a three-node Garage cluster (replication factor 3) on three VLAN-20 LXCs, each with a dedicated data volume; S3 through Traefik at `s3.<domain>`; cluster secrets in OpenBao; `garage-bucket-provision.yml` gives a project its buckets and one bucket-scoped key stored at `secret/proj-<slug>/garage`; Prometheus scrapes every node. Projects declare buckets and static websites (`<bucket>.web.<domain>`) in their consumer manifest. | [Install runbook](./infra/projects/svc-03-object-storage/INSTALL-RUNBOOK.md) | [`svc-03-object-storage`](./.kiro/specs/svc-03-object-storage/) |
| **SVC-10 — Internal DNS** ([PowerDNS](https://www.powerdns.com)) | ✅ Released (v0.17.0) | The platform's own zone `<domain>` (set once as `PLATFORM_DOMAIN` in the cluster env file, which every installer then uses): a PowerDNS authoritative server and recursor on one VLAN-20 LXC. `*.<domain>` and `*.web.<domain>` point to Traefik; one record per guest, synced from the generated inventories (re-run after adding or removing a service). Guests keep their own resolver; developer machines use split DNS (the installer prints the command). API key in OpenBao, API firewalled; Prometheus scrapes both servers. Prerequisite for SVC-08's ACME. | [Install runbook](./infra/projects/svc-10-internal-dns/INSTALL-RUNBOOK.md) | [`svc-10-internal-dns`](./.kiro/specs/svc-10-internal-dns/) |
| **SVC-08 — Internal PKI** ([OpenBao PKI engine](https://openbao.org/docs/secrets/pki/)) | ✅ Released (v0.17.0); listener-cert renewal mechanism on the backlog (WS-C61) | Root and issuing CA on the SVC-07 OpenBao (keys never leave it), per-service issuance roles with 5-minute scoped tokens, public root published at `.pki/platform-root-ca.pem` and installed in guest trust stores, CRL on VLAN 20, self-test on every run. Traefik serves a CA-issued wildcard by ACME DNS-01; OpenBao listeners and the seal client verify against the root. | [Install runbook](./infra/projects/svc-08-internal-pki/INSTALL-RUNBOOK.md) | [`svc-08-internal-pki`](./.kiro/specs/svc-08-internal-pki/) |
| **Shared dev mail catcher** ([Mailpit](https://mailpit.axllent.org)) | ✅ Implemented, **live-validated** (dev-only mock) | A dev-only permanent mock on one VLAN-20 LXC so ZITADEL self-registration and password-reset mail has somewhere to go on a cluster with no SMTP; read verification codes in its Traefik-fronted, access-controlled web UI. Off by default; ZITADEL is only pointed at it by an explicit opt-in. Offline-tested and live-validated on a throwaway cluster (WS-C16, WS-C17, WS-C19, WS-C30); pinned to Mailpit `v1.33.1`. | [Install runbook](./infra/projects/mailcatcher/INSTALL-RUNBOOK.md) | [`dev-mail-catcher`](./.kiro/specs/dev-mail-catcher/) |

## Implemented services

This index lists the catalog services that are actually **built** — each with
provisioning code, install/config automation, and a spec with validation — and
links each to how to install it and where it was specced (per
[`structure.md`](./.kiro/steering/structure.md)). The shared platform services
are in [What's in the box](#whats-in-the-box) above; the table below adds the
**per-project consumer path** built by the project-consumer-onboarding feature.

| Implemented path | What it is | Install runbook | Spec |
|---|---|---|---|
| **Per-project SVC-01 consumer DB + consumer onboarding orchestrator** | A per-project PostgreSQL guest on the project's own VLAN (100+) via the `db/` SVC01_Consumer_Root, plus the manifest-driven `project-consumer-bootstrap.yml` orchestrator that wires a project's declared DB + SSO + secrets by composing the per-service onboarders. First per-project-VLAN SVC-01 consumer; validated end-to-end live (per-project DB coexisting with the shared VLAN-20 services, OpenBao isolation triple + workload AppRole, and a two-client SSO org — public SPA + API — in one ZITADEL org/project). | [Install runbook](./infra/projects/dronefleet/INSTALL-RUNBOOK.md) | [`project-consumer-onboarding`](./.kiro/specs/project-consumer-onboarding/) |

## Use the platform from your project

Once the shared services are running, a project gets its own database, SSO organization and apps, OpenBao secrets, S3 buckets
and a workload guest from **one file: the consumer manifest**, `infra/projects/<slug>/consumer-manifest.yml`.

1. **Declare what you need** in the manifest. Only `slug` is mandatory, and every block (`database`, `sso`, `secrets`,
   `object_storage`, `workload`, `expose`) is optional: [manifest reference](./docs/CONSUMER-MANIFEST-REFERENCE.md), with worked
   examples in [`docs/examples/consumer-manifests/`](./docs/examples/consumer-manifests/README.md).
2. **Validate it offline**, before anything changes:

   <!-- doctest: offline -->
   <!-- cwd: . -->
   ```bash
   ~/venv/devinfra/bin/python scripts/installer/consumer_manifest.py \
     --check infra/projects/dronefleet/consumer-manifest.yml
   ```

3. **Apply it.** Today the platform operator reserves the slug (see [Onboarding a project](#onboarding-a-project)) and runs
   `project-consumer-bootstrap.yml`; the [consumer journey](./docs/CONSUMER-JOURNEY.md) starts with who does what, the services that
   must already be running and the cluster env keys the run reads. **New (implemented on `main`, unreleased, offline-tested only):** `register`, `plan` and one `apply`
   command, [documented here](./docs/CONSUMER-APPLY-REFERENCE.md).
4. **Consume the result.** Today: where the DB URL, the OIDC client credentials and the workload AppRole live, and how the OpenBao
   agent sidecar renders them ([consumer journey, Steps 6 and 7](./docs/CONSUMER-JOURNEY.md#step-6--read-the-handoff)). **New (implemented on `main`, unreleased, offline-tested only):**
   apply writes a machine-readable [handoff file](./docs/CONSUMER-HANDOFF-REFERENCE.md) with the status, endpoints and secret
   paths (never values) of everything it installed.
5. **Tear down or reset**: [consumer journey, Reset](./docs/CONSUMER-JOURNEY.md#reset).

**Using an AI agent?** Give it [`docs/AI-MANIFEST-AUTHORING.md`](./docs/AI-MANIFEST-AUTHORING.md) (implemented on `main`, unreleased, offline-tested only) and the manifest
JSON Schema. The guide is written to be the agent's only context: the minimal manifest, the error codes and their fixes, what apply
does, how to read the handoff, and where the platform stops and the app begins.

The worked example project is `dronefleet`: its
[install runbook](./infra/projects/dronefleet/INSTALL-RUNBOOK.md) runs every step on a throwaway cluster and its
live test suite.

## Quick start

> [!WARNING]
> The quick start **creates real infrastructure**. Try it first on a throwaway
> Proxmox instance — never on a shared or production one.

**Requirements:** a reachable Proxmox VE instance (1–3 nodes), Terraform 1.6 or newer,
Python 3, and Ansible.

**1. Create the tooling virtualenv** (one time — the tooling calls it by absolute path):

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
python3 -m venv ~/venv/devinfra
~/venv/devinfra/bin/pip install --upgrade pip
~/venv/devinfra/bin/pip install pytest hypothesis pyyaml
```

**2. Describe your Proxmox instance** with the guided wizard:

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/cluster_env_wizard.py --env-file cluster.dev.env
```

**3. Bootstrap the platform prerequisites** (identity, template, SDN fabric, gateway).
On a completely clean Proxmox instance, `bootstrap_pve_identity=true` creates the `terraform@pve` token for you:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/platform-bootstrap.yml \
  -e cluster_env_file=cluster.dev.env \
  -e bootstrap_scope=all \
  -e bootstrap_pve_identity=true
```

**4. Deploy a service** — SVC-07, the secrets manager:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/svc-07-bootstrap.yml \
  -e cluster_env_file=cluster.dev.env
```

For the full provision-then-test walkthrough, clean-slate reset and troubleshooting,
see the [platform install runbook](./infra/platform-foundation/INSTALL-RUNBOOK.md)
and the [SVC-07 install runbook](./infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md).

## Architecture at a glance

The Proxmox instance is split into numbered VLANs. Each VLAN is a `/24` subnet
whose third octet **is** its VLAN ID (`10.0.<vlan_id>.0/24`), and nobody ever picks
a VLAN ID, IP or hostname by hand.

| VLAN | Subnet | Example address | Purpose |
|---|---|---|---|
| **10** | `10.0.10.0/24` | `10.0.10.x` | Management — Proxmox hosts and API only, never workloads |
| **20** | `10.0.20.0/24` | `10.0.20.10` | Shared platform services — one instance each of SSO, secrets, Traefik, registry, observability… |
| **30–99** | `10.0.30.0/24` … `10.0.99.0/24` | — | Reserved |
| **100** | `10.0.100.0/24` | `10.0.100.10` | First project, e.g. `dronefleet` |
| **101** | `10.0.101.0/24` | `10.0.101.10` | Second project, e.g. `mlvideo` — and so on, one VLAN per project, never reused |

```mermaid
graph TD
    subgraph mgmt["VLAN 10 · management"]
        HOST["Proxmox host / API"]
    end
    subgraph shared["VLAN 20 · shared services"]
        SEC["Secrets manager (OpenBao)"]
        SSO["Identity provider (SSO)"]
    end
    subgraph proj["VLAN 100 · project 'dronefleet'"]
        DB["Postgres"]
        WEB["Web server"]
    end
    HOST -.->|provisions| shared
    HOST -.->|provisions| proj
    WEB -->|login| SSO
    WEB -->|secrets| SEC
    WEB --> DB
```

- Project VLANs **cannot** reach VLAN 10, so a compromised workload never touches the hypervisor control plane.
- Projects **cannot** talk to each other; they share only through services on VLAN 20.

### Addressing by example

Hostnames follow `<svc-code>-<vlan_id>-<instance>`, and host IPs start at `.10` in
each subnet (`.2`–`.9` are reserved). Say `dronefleet` is the first project
onboarded, so it gets VLAN 100, and its first host is a PostgreSQL database
(catalog service SVC-01):

| Part | Value | Where it comes from |
|---|---|---|
| `svc-code` | `svc01` | Catalog slot SVC-01 (SQL database) |
| `vlan_id` | `100` | `dronefleet` was the first project onboarded |
| `instance` | `01` | First instance of this service in the project |
| **Hostname** | **`svc01-100-01`** | |
| **IP address** | **`10.0.100.10`** | Subnet `10.0.100.0/24`, first host → `.10` |

The next host in the same project gets `10.0.100.11`. The shared SSO on VLAN 20
works the same way: `svc06-20-01` at `10.0.20.10`. The hostname is tied to the
catalog slot, not the product, so swapping the technology behind a service never
forces a rename.

The full rules are in [`NET-00-vlan-ip-addressing-plan.md`](./requirements/NET-00-vlan-ip-addressing-plan.md).

### How Terraform keeps projects apart

You don't need to know Terraform to use The Pudding, but two of its terms explain
why one project can never break another:

- A **root** is a folder of Terraform code that describes one self-contained piece
  of infrastructure and is applied as a unit.
- A **state** is Terraform's ledger of what that root actually created. Terraform
  only changes or deletes what is listed in its own ledger.

Think of an apartment building. The **`platform-foundation`** root is the building
itself — the shared structure every apartment plugs into (the network zone and the
register of which project owns which VLAN). Each **project** is an apartment with
its own key and its own inventory list (its own root and state). Clearing out one
apartment only touches the items on that apartment's list, so it can never damage
the building or a neighbour's apartment.

### Onboarding a project

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
# Dry run against a scratch copy of the registry — nothing real changes
cp infra/platform-foundation/projects.yaml /tmp/projects.scratch.yaml
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/python infra/platform-foundation/scripts/onboard_project.py \
  --slug my-project --registry /tmp/projects.scratch.yaml --no-mr
```

The script allocates the next free VLAN ID, appends it to `projects.yaml`, and —
without `--no-mr` — opens a merge request so a human reviews the record. Then copy
`infra/projects/_TEMPLATE/` to `infra/projects/<slug>/`, add the project's host-index rows to
`infra/platform-foundation/host-indices.yaml`, write its `consumer-manifest.yml` and run the consumer orchestrator,
as described in the [consumer journey](./docs/CONSUMER-JOURNEY.md). (New, implemented on `main`, unreleased, offline-tested only: `register` opens this merge request without a human step; a person still merges it until the gate is required.) Details on the registry are in the
[foundation README](./infra/platform-foundation/README.md#onboarding-a-new-project).

## Roadmap

Services are delivered in tiers from the [service catalog](./00-developer-services-catalog.md)
(32 entries). Tier 1 is the next set of targets:

| Area | Tier-1 services (default technology) |
|---|---|
| Data | **SVC-01 SQL — PostgreSQL ✅** · SVC-02 Cache — Redis 🚩 · **SVC-03 Object storage — Garage ✅** |
| Identity & secrets | **SVC-06 IDP — ZITADEL ✅** · **SVC-07 Secrets — OpenBao ✅** |
| Networking | **SVC-09 Reverse proxy — Traefik ✅** · **SVC-10 Internal DNS — PowerDNS ✅** · SVC-11 Mesh VPN — NetBird |
| CI/CD | SVC-13 CI runners — GitLab Runner 🚩 · SVC-14 Registry — Zot 🚩 |
| Observability | **SVC-17 Prometheus + Grafana ✅** · **SVC-18 Loki ✅** |
| Messaging | SVC-21 MQTT — Mosquitto |
| ML / AI | SVC-23 Model serving — vLLM + Triton 🚩 |
| Embedded | SVC-28 OTA updates — Mender |
| Resilience | SVC-32 Backup — Proxmox Backup Server |

🚩 = no European option of comparable maturity found; flagged deliberately. See the catalog for the reasoning behind each choice.

## Documentation

| Document | Covers |
|---|---|
| [Service catalog](./00-developer-services-catalog.md) | All 32 services, tenancy, technology origin, rollout order |
| [Requirements](./requirements/) | Platform foundation, network plan and per-service requirements |
| [Platform install runbook](./infra/platform-foundation/INSTALL-RUNBOOK.md) | Prerequisites bring-up, reset and troubleshooting |
| [All-services walkthrough](./docs/TESTING.md#deploy-every-implemented-service-from-scratch-all-services-walkthrough) | Dependency-ordered from-scratch bring-up + teardown of every implemented service |
| [SVC-07 install runbook](./infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md) | OpenBao provision-then-test |
| [SVC-06 install runbook](./infra/projects/svc-06-identity-provider/INSTALL-RUNBOOK.md) | ZITADEL (+ backing DB) provision-then-test |
| [SVC-17/18 install runbook](./infra/projects/svc-17-18-observability/INSTALL-RUNBOOK.md) | Observability stack (Prometheus + Grafana + Loki) provision-then-test |
| [Consumer DB install runbook](./infra/projects/dronefleet/INSTALL-RUNBOOK.md) | Per-project SVC-01 consumer database provision-then-test |
| [Consumer journey runbook](./docs/CONSUMER-JOURNEY.md) | End-to-end: declare a manifest → validate → register → plan → apply → read the handoff → deploy the app |
| [Consumer manifest reference](./docs/CONSUMER-MANIFEST-REFERENCE.md) | The Consumer_Manifest schema (fields + enumerated consumable services) |
| [AI manifest authoring guide](./docs/AI-MANIFEST-AUTHORING.md) | For an AI agent: write a manifest, validate, apply, read the handoff, deploy the app (implemented on `main`, unreleased, offline-tested only) |
| [Consumer apply reference](./docs/CONSUMER-APPLY-REFERENCE.md) | `register`, `plan`, `apply`, `status`, `refresh-credential`: arguments, exit codes, locking (implemented on `main`, unreleased, offline-tested only) |
| [Consumer handoff reference](./docs/CONSUMER-HANDOFF-REFERENCE.md) | Every field of `consumer-handoff.yml`, the file apply writes (implemented on `main`, unreleased, offline-tested only) |
| [Manifest examples](./docs/examples/consumer-manifests/README.md) | Valid and invalid manifests with their expected handoffs and errors |
| [Maintainer README](./docs/README.md) | The in-depth Developer-A guide: quick starts, principles, network foundation, onboarding, docs map |
| [TESTING.md](./docs/TESTING.md) | Offline and live test tiers, and the CI offline merge gate (`.gitlab-ci.yml`) |
| [Steering docs](./.kiro/steering/) | Constitution, tech choices, structure, security standards |
| [Specs](./.kiro/specs/) | Per-feature requirements, design, tasks, validation |

## Contributing

This mirror only receives tagged releases, and the primary repository at
[git.xenopz.com](https://git.xenopz.com) is private, so merge requests are not
accepted yet. Contributions are still welcome — see [`CONTRIBUTING.md`](./CONTRIBUTING.md)
for how to get involved.

Found a security issue? Please **do not** open a public issue — follow [`SECURITY.md`](./SECURITY.md).

## License

Licensed under the [Apache License 2.0](./LICENSE.md).
