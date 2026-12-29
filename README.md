<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/the-pudding-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/the-pudding-logo.png">
    <img alt="The Pudding — The proof is in the deployment." src="docs/assets/the-pudding-logo.png" width="480">
  </picture>
</p>

<p align="center">
  <b>The Pudding: lab infrastructure your coding agent sets up, on Proxmox.</b>
</p>
<p align="center">
  <b>Using a coding agent?</b> Give it the skill <a href="./skills/thepudding/SKILL.md"><code>skills/thepudding/</code></a> to build and
  deploy an app on The Pudding; an agent that works on The Pudding itself starts with <a href="./AGENTS.md"><code>AGENTS.md</code></a>.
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
- [Quick start](#quick-start)
- [Use the platform from your project](#use-the-platform-from-your-project)
- [Design principles](#design-principles)
- [What's in the box](#whats-in-the-box)
- [Implemented services](#implemented-services)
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

## Quick start

> [!WARNING]
> The quick start **creates real infrastructure**. Run it on a throwaway Proxmox instance first, never on a shared or production one.

This takes a bare Proxmox VE host to a running example project, the [notes app](./examples/notes-app/README.md), with **one
apply command** and one deploy command. The project uses a PostgreSQL database, OpenBao secrets, ZITADEL sign-in, an S3 bucket, a
workload guest with Docker and an HTTPS route. On the throwaway test cluster, apply took 20 to 25 minutes from a bare host and deploy one
more minute.

**You need:** a Proxmox VE host (one node is enough) whose `root` password you know or that already accepts your SSH key, and a
Linux workstation on the same LAN with Python 3, git and [Terraform](https://developer.hashicorp.com/terraform/install) 1.6 or newer
(below 2.0). The workstation also needs **systemd-resolved** (it resolves the platform domain), **NetworkManager** managing its
LAN connection (recommended: apply then adds the platform route without sudo, and the route survives a reboot), and `sudo` once for
the one-time setup in step 4, which installs the DNS forwarder (`dnsmasq-base` on Debian and Ubuntu, `dnsmasq` on Fedora). If your
VPN or router already routes the platform domain to the platform DNS, set `PLATFORM_DNS_MODE=external` and none of the DNS
requirements in this paragraph applies (see step 4). The
platform uses one address block, `10.<N>.0.0/16`: the wizard picks the lowest `N` your workstation does not route
yet (`10.0.0.0/16` on most workstations; a company VPN or a second platform takes it) and writes it as `PLATFORM_INDEX`. A second
platform reachable from the same workstation gets the next index and needs its own domain.

> [!NOTE]
> **Already running a platform from v0.21?** Upgrade it with [docs/upgrading/v0.21-to-v0.22.md](./docs/upgrading/v0.21-to-v0.22.md)
> before you add a second one. A workstation that reaches a v0.21.0 platform first moves that platform's DNS to the local forwarder
> (the precondition in that guide). Then a new platform gets the next index and its own `PLATFORM_DOMAIN`.

> [!IMPORTANT]
> **Two Proxmox hosts on one switch:** the platform's VLANs leave the host tagged on `vmbr0`. If the switch between two platform hosts
> passes those VLAN tags, their VLAN 20 is one layer-2 segment, and traffic between the platforms does not pass either host's firewall.
> Put each host's `vmbr0` on an access port, or use a switch that does not forward the platform VLAN ids
> ([NET-00 §5](./requirements/NET-00-vlan-ip-addressing-plan.md)). A host whose `vmbr0` faces a provider network sets
> `PLATFORM_SDN_BRIDGE` (for example its internal `vmbr1`) and, when guest traffic leaves the host through another interface than
> that bridge, `PLATFORM_EGRESS_INTERFACE` (the interface through which guest traffic leaves the host) in the cluster env file
> before the first apply (`cluster.env.example`).

**1. Get the code and the tooling** (once). Run every later command from the repository root.

<!-- doctest: display-only -->
```bash
git clone https://github.com/xenopz-sd/thepudding.git && cd thepudding
python3 -m venv ~/venv/devinfra
~/venv/devinfra/bin/pip install -r requirements.txt
~/venv/devinfra/bin/ansible-galaxy collection install -r ansible/requirements.yml
```

If Galaxy is unavailable, install the same collections from PyPI instead, into the same venv: the package `ansible` bundles all of
them. `ensurepip` comes first because a venv made without pip (for example with `uv venv`) has none.

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python -m ensurepip --upgrade
~/venv/devinfra/bin/python -m pip install ansible==14.7.0
```

`apply --install-missing` and `platform-bootstrap.yml` check the collections first and stop with `workstation_collections_missing`
(exit 2), naming the missing ones and giving both commands, before they contact the host.

**2. Describe your Proxmox instance.** The wizard reads it over SSH and writes `cluster.dev.env` without asking questions. Use
your Proxmox host's LAN IP and the domain your platform services will use.

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python scripts/installer/cluster_env_wizard.py --discover \
  --host <proxmox-ip> --domain lab.example.test --env-file cluster.dev.env
```

- If the host does not accept your SSH key yet, the wizard asks for the `root` password once, installs the key with it and
  forgets it. Nothing stores the password.
- It then checks that the host has the packages `sudo` and `iputils-arping` (a host installed from the Proxmox ISO has neither). The
  wizard installs `sudo` and `iputils-arping` itself if they are missing, over the same root SSH, and nothing else (no upgrade); it
  replaces Debian's `arping` package if the host has it, and says so. If the package lists are stale it refreshes them once; a 401
  from the Proxmox enterprise repository (no subscription) is only a warning, and the wizard never changes the host's repositories.
  Pass `--no-install-prerequisites` to install them yourself: the wizard then stops before writing anything and prints the one
  command, for example `ssh root@<proxmox-ip> 'apt-get install -y sudo iputils-arping'`.
- It reads the node, storage and template, and downloads the newest Debian 12 standard template when the host has none
  (`--no-template-download` stops instead).
- It chooses the platform index and prints why (`--platform-index N` sets it; `--json` prints the result), and refuses a domain your
  workstation already resolves through another address.
- It allows admin access from your workstation's address only (`ADMIN_SOURCE_CIDR`, a /32; `--admin-source-cidr CIDR` writes another
  IPv4 network, for example the address your VPN gives you), and writes `PLATFORM_ENVIRONMENT=dev`
  and `REGISTRATION_MODE=local`. **Local mode** is for one developer on one workstation: apply registers projects and installs
  platform services itself. A team sharing the cluster uses GitLab mode instead (see the end of this section).
- A host whose provider-facing bridge is not `vmbr0` (for example an internal bridge `vmbr1` behind a firewall VM): `--sdn-bridge NAME`
  writes `PLATFORM_SDN_BRIDGE` and `--egress-interface NAME` writes `PLATFORM_EGRESS_INTERFACE`. The wizard checks over the same SSH
  session (`ip -j link`) that the interface exists on the host and stops before writing anything if it does not. Without them the
  keys are not written and the platform uses `vmbr0`. `--json` reports the chosen `admin_source_cidr`, `sdn_bridge` and `egress_interface`.
- The file is gitignored and stays mode 0600. Apply later adds the API token, the OpenBao admin token and the platform CA path to it.

**3. Take the example manifest.** It asks for every block: `database`, `secrets`, `sso` (an OIDC web application with the roles
`editor` and `reader`), `object_storage`, `workload` and `expose` (`https://notes.<PLATFORM_DOMAIN>`).

<!-- doctest: display-only -->
```bash
mkdir -p infra/projects/notes
cp examples/notes-app/consumer-manifest.yml infra/projects/notes/
```

**4. Set up the workstation once, then apply** (about 20 to 25 minutes the first time). The one-time setup needs sudo; it
installs a small root-owned helper, one sudoers rule for that helper alone and the local DNS forwarder (dnsmasq on `127.0.0.153`,
its own unit `thepudding-dns.service`). Run it once per workstation, before the first apply. **Skip it with
`PLATFORM_DNS_MODE=external`** (the wizard proposes it when `--route-mode external` is chosen and `auth.<PLATFORM_DOMAIN>` already
resolves; or pass `--dns-mode external`) if your route is external too or NetworkManager adds it: the setup is then not needed, because
apply sets up no workstation DNS.
<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
sudo python3 scripts/installer/workstation_setup.py install
```
Then apply:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_apply.py apply --install-missing \
  --manifest infra/projects/notes/consumer-manifest.yml --cluster-env cluster.dev.env
```

For this manifest apply installs, in order: the platform prerequisites (API token, template, SDN, gateway), SVC-07 secrets, SVC-10
DNS, SVC-08 PKI, SVC-07 again (to trust the new CA), SVC-09 reverse proxy, SVC-06 identity and SVC-03 object storage. Then it
registers `notes` in your clone (its VLAN, host-index rows and the `_TEMPLATE/` copy, uncommitted) and creates the project's
resources. The result lists every install.

- Exit code 0 means done. Run apply again after any change to the manifest; with an unchanged manifest it installs nothing.
- The first apply creates the Proxmox API token and writes it into `cluster.dev.env`. It replaces an earlier token of the same name
  on the host, so another clone that used that token must copy the new one.
- If an install fails, the result names it (exit 5). Fix the cause and run the same command: what is installed is skipped.
- Your workstation needs one route to the platform, `10.<N>.0.0/16` via the Proxmox host, and an SSH identity pin for its guests.
  A host you reach through a VPN or a router (for example behind OPNsense) sets `PLATFORM_ROUTE_MODE=external` (the wizard detects
  it): the VPN or router carries the route, apply adds none and checks that the platform answers once its first guest is up.
  Apply writes the pin itself, and adds the route itself when NetworkManager manages your network connection (no sudo; it stays
  after a reboot). Otherwise the helper from the one-time setup adds it, without a password (not persistent: after a reboot, apply adds
  them again; the setup wizard warns about this). Trade-off: any process of your user can then add or remove the platform routes via
  a directly connected host or their DNS files, and nothing else. Undo: `sudo python3 scripts/installer/workstation_setup.py remove`.
  Apply never asks for a password. Without the setup, apply stops with `workstation_route_missing` or `workstation_dns_missing`
  (exit 2) before it installs anything, and gives the setup command; run it and the same apply again. `plan` warns about the same.
- Your workstation resolves the platform's domain through the local DNS forwarder from the setup. After SVC-10, apply gives each
  platform its own two files (`thepudding-<N>.conf`), so two platforms on one workstation each reach their own DNS server.
  With `PLATFORM_DNS_MODE=external` (default `managed`) the platform domain is routed to the platform DNS (`10.<N>.20.25`) outside
  thepudding, through your VPN or router: apply writes no DNS file and needs no one-time setup for DNS. Once SVC-10 answers, it
  resolves `auth.<PLATFORM_DOMAIN>` through your normal resolver and stops with `workstation_dns_unresolved` (exit 2) unless it gives
  the platform's ingress `10.<N>.20.12`: route the platform domain to the platform DNS through your VPN or router, then run apply again.
- The other exit codes are in the [apply reference](./docs/CONSUMER-APPLY-REFERENCE.md#exit-codes).

Apply writes [`infra/projects/notes/consumer-handoff.yml`](./docs/CONSUMER-HANDOFF-REFERENCE.md): the status of each block, the
guests' addresses and the secret paths, never secret values. `expose` stays `pending` until an app answers behind the route.

**5. Deploy the app and use it.** The deploy tool copies the app to the workload guest, starts it with Docker Compose (its
configuration comes only from the secrets file the platform renders on the guest), waits until it answers, creates the user `demo`
with the role `editor` and updates the handoff (`expose` becomes `created`). It asks for the password of `demo` when stdin is a
terminal, or reads it from `NOTES_USER_PASSWORD`. An agent passes `--generate-password`: the tool generates the password and stores
it in OpenBao at `secret/proj-notes/first-user` (field `password`), never printed. Without a terminal and without either, it stops
at once with `user_password_missing`, before it deploys anything. From a release unpacked from an archive (no `.git`), add `--no-git`: it copies the whole `examples/notes-app`
directory instead of git's tracked files.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python examples/notes-app/deploy.py --slug notes --cluster-env cluster.dev.env
```

The tool prints the app URL and the address of the platform ingress (`10.<N>.20.12`). Your workstation resolves
`notes.<PLATFORM_DOMAIN>` and `auth.<PLATFORM_DOMAIN>` to it through the forwarder from step 4; without it, a line in `/etc/hosts`
works, for example `10.0.20.12 notes.lab.example.test auth.lab.example.test`. The platform's certificates are signed by its
own CA, `.pki/platform-root-ca.pem`. Pass it to curl, and import it into your browser or accept the browser's warning on a test
cluster.

<!-- doctest: display-only -->
```bash
curl --cacert .pki/platform-root-ca.pem https://notes.lab.example.test/db-check      # {"ok": true, "nonce": "..."}
curl --cacert .pki/platform-root-ca.pem https://notes.lab.example.test/bucket-check  # {"ok": true, "nonce": "..."}
```

`/db-check` writes a row to the database and reads it back, and `/bucket-check` does the same with an object in the bucket. Open
`https://notes.lab.example.test/auth/login` in your browser and sign in as `demo`: ZITADEL sends you back to `/whoami`, which shows
your user ID and the role `editor`.

**6. Your own project.** Copy the notes manifest to `infra/projects/<your-slug>/`, change the slug (lowercase letters,
digits and single hyphens, at most 20 characters), drop the blocks you do not need and run step 4 with it. Your app reads its
configuration from the file `/opt/compose/<slug>-openbao-agent/rendered/secrets.env` on the workload guest, as
[`deploy.py`](./examples/notes-app/deploy.py) shows; the [consumer journey, Step 7](./docs/CONSUMER-JOURNEY.md#step-7--deploy-the-application)
describes the deployment.

**7. Tear it down** (a throwaway platform, or before a fresh start). Remove the projects first, then the platform; both are
destructive and ask for `clean_slate_confirm=force`. The project's workload VMID is `<vlan_id> * 1000 + 1` (`100001` for the first
project, VLAN 100).
<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml ansible/playbooks/project-consumer-bootstrap.yml \
  -e cluster_env_file=cluster.dev.env -e clean_slate=true -e clean_slate_confirm=force -e project_slug=notes \
  -e consumer_proxmox_host=<proxmox-ip> -e consumer_workload_vmid=100001
~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml ansible/playbooks/platform-bootstrap.yml \
  -e cluster_env_file=cluster.dev.env -e clean_slate=true -e clean_slate_confirm=force \
  -e platform_clean_slate_proxmox_host=<proxmox-ip> -e platform_clean_slate_reboot=true \
  -e platform_clean_slate_remove_zone_occupants=true
```
The project teardown removes the project's guests, its OpenBao tree `secret/proj-notes/`, its ZITADEL organisation and its
buckets, and keeps its registry row (the VLAN is never reused). The platform teardown removes every platform guest, the SDN zone
and this platform's workstation route, SSH pin and DNS files (never another platform's). It leaves the Proxmox API token working
on the host; add `-e platform_clean_slate_revoke_host_access=true` to remove it there and in `cluster.dev.env`. Details:
[consumer journey, Reset](./docs/CONSUMER-JOURNEY.md#reset) and the [install runbook](./infra/platform-foundation/INSTALL-RUNBOOK.md).

**A team sharing one cluster?** Set `REGISTRATION_MODE=gitlab` in the cluster env file. Steps 1 to 3 stay the same; step 4 changes:

- **Platform services** are installed by whoever runs the platform. Apply refuses `--install-missing` in this mode (exit 2). Without
  it, apply stops with exit 4 and gives the install command of each missing service, in order.
- **A new project is registered first**, with `consumer_apply.py register --manifest ... --cluster-env ... --wait 1800`. It needs the
  GitLab API variables `CI_API_V4_URL`, `CI_PROJECT_ID` and `GITLAB_TOKEN`, and opens one merge request that the required
  `registry:gate` CI job checks. The request merges without a human only after the operator sets up the scheduled `registry:merge`
  job and its protected `REGISTRY_MERGE_TOKEN`; otherwise a person merges it. Until it merges, apply exits 7.
- Then run `apply` (without the flag) as in step 4.

Details: [local mode and GitLab mode](./docs/CONSUMER-APPLY-REFERENCE.md#local-mode-and-gitlab-mode) and
[registration](./docs/CONSUMER-APPLY-REFERENCE.md#registration).

## Use the platform from your project

A project gets everything it needs from **one file, the consumer manifest**: `infra/projects/<slug>/consumer-manifest.yml`.
Only `slug` is mandatory. Each block is optional, and each one needs some platform services:

| Block | What you get | Platform services it needs |
|---|---|---|
| `database` | A PostgreSQL guest on the project's VLAN; the connection URL in OpenBao | platform prerequisites, SVC-07 |
| `secrets` | An OpenBao path, a policy and the credential your app reads it with | SVC-07 |
| `workload` | A guest with Docker, the platform CA and an OpenBao agent sidecar that renders your secrets into a file | platform prerequisites (with `secrets`) |
| `expose` | An HTTPS route `https://<host>.<PLATFORM_DOMAIN>` to the workload | SVC-09 |
| `sso` | A ZITADEL organization, project, roles and OIDC applications | SVC-06 (and SVC-07) |
| `object_storage` | S3 buckets and a key scoped to them; optional static-website buckets | SVC-03 (and SVC-07; SVC-09 for websites) |

You never have to work out the order yourself. In local mode, `apply --install-missing` installs what is missing in the proven
order, and also installs DNS (SVC-10) and PKI (SVC-08) when the manifest has `expose` or `sso`. Without the flag, and always in GitLab
mode, apply stops before it changes anything and gives the install command for each missing service, in order (exit code 4).

- **Write the manifest:** the [manifest reference](./docs/CONSUMER-MANIFEST-REFERENCE.md) lists every field, default and limit.
  The [worked examples](./docs/examples/consumer-manifests/README.md) show each block, with the handoff apply writes for each one.
- **Commands:** `register`, `plan`, `apply`, `status`, `refresh-credential` and `deploy` are in the
  [apply reference](./docs/CONSUMER-APPLY-REFERENCE.md). `plan` is read-only: it lists what apply would register and install,
  so you can check a changed manifest before you apply it. `deploy` copies your app's own Compose project to the workload guest,
  adds the platform's values (secrets file, sign-in and bucket settings, CA, DNS) and waits until it answers.
- **Keep the manifest in your app's repository** if you like, for example `thepudding/consumer-manifest.yml`: every command
  accepts a manifest outside the clone, copies it into the clone on apply and writes the handoff beside it.
- **Who does what, step by step:** the [consumer journey](./docs/CONSUMER-JOURNEY.md).
- **Using a coding agent?** Install the [Agent Skill](./skills/thepudding/SKILL.md): copy or link `skills/thepudding/` into the
  agent's skills directory (Claude Code, Codex, Copilot, Cursor, Gemini CLI, Kiro and other clients of the open Agent Skills format),
  and export `PUDDING_HOME` (this clone) and `PUDDING_CLUSTER_ENV` (your cluster env file). The agent then works from the app's
  repository: manifest, apply, Compose file, deploy. The full guide behind it is
  [`docs/AI-MANIFEST-AUTHORING.md`](./docs/AI-MANIFEST-AUTHORING.md); an AI agent given only that guide and the manifest schema
  wrote a manifest, applied it and deployed an app on a throwaway cluster (the end-to-end scenario of v0.19.0). The skill itself has
  not had that trial yet. An agent that works on The Pudding itself reads [`AGENTS.md`](./AGENTS.md).

## Design principles

| | Principle | In practice |
|---|---|---|
| 🇪🇺 | **Self-hosted, open source, EU-first** | The default for every service is the most credible option with European governance. Where none exists, it is flagged explicitly — never silently swapped for a non-EU SaaS. |
| 🧱 | **Proxmox VM/LXC only** | Every guest is provisioned with the [`bpg/proxmox`](https://registry.terraform.io/providers/bpg/proxmox/latest/docs) Terraform provider and configured by Ansible. **No Kubernetes, k3s or k0s.** |
| 🐳 | **Docker Compose is the deployment unit** | One Compose stack per service, exposed only through Traefik. |
| 🔒 | **VLAN-per-project multi-tenancy** | Each project gets its own dedicated VLAN with fully computed addressing. No shared "projects VLAN". |

The binding rules are in [`project-constitution.md`](./.kiro/steering/project-constitution.md).

## What's in the box

The platform foundation and eight shared services are released, plus a dev-only mail catcher, all live-validated on a throwaway cluster: SVC-07 (secrets), SVC-10 (internal DNS), SVC-08 (internal PKI), SVC-09 (reverse proxy), SVC-01 (SQL database), SVC-06 (identity provider), SVC-03 (object storage) and SVC-17/18 (observability). In local mode `apply --install-missing` installs the ones a manifest needs, in order (quick start, step 4); to install them by hand, use the order in [docs/TESTING.md](./docs/TESTING.md#dependency-order-the-spine). To consume them from a project, see the [quick start](#quick-start) and [Use the platform from your project](#use-the-platform-from-your-project).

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

## Architecture at a glance

The Proxmox instance is split into numbered VLANs. Each VLAN is a `/24` subnet
whose third octet **is** its VLAN ID (`10.<N>.<vlan_id>.0/24`, where `N` is the platform index, 0 in the examples
below), and nobody ever picks a VLAN ID, IP or hostname by hand.

| VLAN | Subnet | Example address | Purpose |
|---|---|---|---|
| **10** | `10.0.10.0/24` | `10.0.10.x` | Management — Proxmox hosts and API only, never workloads |
| **20** | `10.0.20.0/24` | `10.0.20.10` | Shared platform services — one instance each of SSO, secrets, Traefik, registry, observability… |
| **30–99** | `10.0.30.0/24` … `10.0.99.0/24` | — | Reserved |
| **100** | `10.0.100.0/24` | `10.0.100.10` | First project, e.g. `acmefleet` |
| **101** | `10.0.101.0/24` | `10.0.101.10` | Second project, e.g. `acmevideo` — and so on, one VLAN per project, never reused |

```mermaid
graph TD
    subgraph mgmt["VLAN 10 · management"]
        HOST["Proxmox host / API"]
    end
    subgraph shared["VLAN 20 · shared services"]
        SEC["Secrets manager (OpenBao)"]
        SSO["Identity provider (SSO)"]
    end
    subgraph proj["VLAN 100 · project 'acmefleet'"]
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
each subnet (`.2`–`.9` are reserved). Say `acmefleet` is the first project
onboarded, so it gets VLAN 100, and its first host is a PostgreSQL database
(catalog service SVC-01):

| Part | Value | Where it comes from |
|---|---|---|
| `svc-code` | `svc01` | Catalog slot SVC-01 (SQL database) |
| `vlan_id` | `100` | `acmefleet` was the first project onboarded |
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

The script allocates the next free VLAN ID and appends it to `projects.yaml`; without `--no-mr` it opens a merge request so a
human reviews the record. You rarely need it: in local mode (the default) `apply` registers a new project in your clone itself,
with a VLAN above every one in the registry and on the cluster. In GitLab mode, `consumer_apply.py register` opens one merge
request with the registry row, the host-index rows and the `_TEMPLATE/` copy, and the `registry:gate` CI job checks it
([registration](./docs/CONSUMER-APPLY-REFERENCE.md#registration)). Details on the registry are in
the [foundation README](./infra/platform-foundation/README.md#onboarding-a-new-project).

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
| [Consumer journey runbook](./docs/CONSUMER-JOURNEY.md) | End-to-end: declare a manifest → validate → (GitLab mode: register) → plan → apply → read the handoff → deploy the app |
| [Consumer manifest reference](./docs/CONSUMER-MANIFEST-REFERENCE.md) | The Consumer_Manifest schema (fields + enumerated consumable services) |
| [AI manifest authoring guide](./docs/AI-MANIFEST-AUTHORING.md) | For an AI agent: write a manifest, validate, apply, read the handoff, deploy the app |
| [Consumer apply reference](./docs/CONSUMER-APPLY-REFERENCE.md) | `register`, `plan`, `apply`, `status`, `refresh-credential`: arguments, exit codes, locking |
| [Consumer handoff reference](./docs/CONSUMER-HANDOFF-REFERENCE.md) | Every field of `consumer-handoff.yml`, the file apply writes |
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
