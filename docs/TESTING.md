# Testing Guide

The authoritative guide to testing this repository. It covers **what to run**,
**where it runs**, and — most importantly — **the two distinctions people keep
conflating**:

1. **Offline vs. live/acceptance tests.** This axis is about whether a **Proxmox
   SDN test cluster is available**, *not* about whether CI is involved.
2. **Tests vs. GitLab/CI operational workflows.** GitLab/CI shows up in this
   project for the project-onboarding *merge-request* flow and the Terraform
   *state backend* — those are operational workflows, **not test tiers**. Neither
   of them makes the live/acceptance **tests** require CI.

If you take one thing from this document: **you can run every test in this
repository without CI.** The offline tier needs only a Python venv; the
live/acceptance tier needs a throwaway Proxmox SDN cluster and a local `.env`.

> **Offline-by-construction:** the live tests are marked `requires_infra` and are
> **deselected by default** via `addopts = -m "not requires_infra"` in the root
> `pytest.ini`. So the offline command below is safe to run **even with a
> live-test `.env` loaded in your shell** — the live tests are never collected,
> never run, and cannot hang on an unroutable endpoint or hit a real cluster.
> Running the live tier is an explicit opt-in with `-m requires_infra` (below).
>
> **Determinism (WS-C46):** `addopts` also carries `-rf`, so every failed test is named in the summary, and each
> test root's `conftest.py` loads a Hypothesis profile with no per-example deadline, so a slow or loaded machine
> cannot fail a property test on timing alone.

---

## The two test tiers at a glance

| Tier | Needs a Proxmox cluster? | Needs CI? | Command entry point |
|---|---|---|---|
| **Offline** (`doctest: offline`) | No | No | `pytest infra/platform-foundation/scripts/tests/ infra/tests/` |
| **Live / acceptance** (`doctest: requires-infra`) | Yes — an **ephemeral** SDN test cluster | **No** — local `.env` is the primary path; CI is *one* option | `set -a && . ./.env && set +a` then scoped `pytest -m requires_infra` |

The live tier reads **plain environment variables** (from a local `.env` or,
equivalently, from CI-injected variables). It has **no GitLab/CI dependency of
its own**.

---

## Offline tests (no cluster)

> **In CI:** this offline suite is also the automated merge gate. On every merge
> request targeting `main` (and on `main` after merge) `.gitlab-ci.yml` runs the
> same checks — the pytest roots, `yamllint`, `ansible-playbook --syntax-check`,
> and `terraform fmt`/`validate` — so a green pipeline is the offline gate. The
> commands below are the local equivalents; running them reproduces what CI runs.
> The authoritative conventions behind the gate (the separate-invocation rule, the
> offline-by-construction default, the two known-non-defect meta-tests) live in
> `.kiro/steering/testing-strategy.md` → "Offline gate — how CI runs it"; the
> pipeline spec is `.kiro/specs/ci-offline-test-pipeline/`.

### Prerequisites

A Python virtual environment at `~/venv/devinfra/` with `pytest`, `hypothesis`,
and `pyyaml` installed (see the root [`README.md`](./README.md#prerequisites) for
the one-time venv creation). Kiro's convention is to invoke the venv binaries by
absolute path rather than relying on shell activation.

### Run the offline suite

The repository has **four** pytest roots, each shipping its own
`sys.path`-injecting `conftest.py`. Two of them (`ansible/inventory/tests` and
`infra/platform-foundation/scripts/tests`) resolve to the same `tests.conftest`
module name, so collecting all four in ONE `pytest` command raises
`ImportPathMismatchError`. Run each root as its **own** invocation — this is what
the CI gate does (one job per root), and why there is no single "run everything"
command:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/pytest infra/tests -q
~/venv/devinfra/bin/pytest tests/installer -q
~/venv/devinfra/bin/pytest ansible/inventory/tests -q
~/venv/devinfra/bin/pytest infra/platform-foundation/scripts/tests -q
```

**In parallel:** add `-n 4` (or `-n auto`) to any of these commands (pytest-xdist, in `requirements.txt`). CI runs every root with
`-n $PYTEST_WORKERS`. Workers are separate processes: a test that shares a resource across processes gets its own copy per worker
(the Terraform plugin cache, `infra/tests/conftest.py`).

**What it covers:**

- the pure-Python VLAN/CIDR/host-IP/hostname **derivation layer** + its
  **Hypothesis property tests**, and the **onboarding-script** tests;
- the **static IaC-shape** tests over the Terraform sources;
- the **installer** drift-guards, swap-gate, secret-hygiene and agent-live-wiring
  tests (`tests/installer`);
- the **offline `terraform fmt`/`validate`/`plan`** checks — gated on a
  `terraform` binary and **skip cleanly** when it is absent, so the suite stays
  green on a machine with no Terraform installed.

**Offline by construction:** the live tier is `requires_infra`-marked and
deselected by default (`addopts = -m "not requires_infra"` in `pytest.ini`), so
none of the commands above touch a cluster even with a live `.env` loaded.

**On a feature branch** two `infra/tests` meta-tests
(`test_git_diff_scope_guard` and
`TestPreExistingSuiteBaseline::test_no_pre_existing_test_fails`) fail *by
construction* on any non-documentation branch — the CI gate deselects exactly
those two on MR pipelines and runs the full suite on `main`. To mirror that
locally on a feature branch, add `-k "not scope_guard"` (and deselect the
preservation-baseline test) to the `infra/tests` command. See
`.kiro/steering/testing-strategy.md` → "Offline gate — how CI runs it".

### Local slices for `infra/tests` (run the whole tree within budget)

`infra/tests` is large enough (60+ files) that a whole-tree
`pytest infra/tests` run exceeds a routine ~120s local command budget — so
instead of hand-picking files, run it as a set of named **slices**. The slices
**partition** the tree (their union is exactly the whole `infra/tests` tree,
enforced offline by `infra/tests/test_slice_completeness.py`), and each runs
within budget except the single-file `plan-preservation` slice (a full child
pytest + terraform-plan baseline that legitimately takes a few minutes).

The authoritative slice→files mapping lives in `infra/tests/slices.py`
(the single source of truth). CI is unaffected — the `pytest:infra` job still
runs the whole tree in one invocation; the slices are a **local convenience
only** (spec `.kiro/specs/ci-offline-gate-hardening/`).

| Slice | Covers | Command |
|---|---|---|
| `svc07a` | SVC-07 OpenBao (first half) | `~/venv/devinfra/bin/pytest $(python -c "import infra.tests.slices as s; print(' '.join('infra/tests/'+f for f in s.SLICES['svc07a']))") -q` |
| `svc07b` | SVC-07 OpenBao (second half) | …`s.SLICES['svc07b']`… |
| `svc06` | SVC-06 ZITADEL | …`s.SLICES['svc06']`… |
| `obs` | SVC-17/18 observability | …`s.SLICES['obs']`… |
| `svc01-09` | SVC-01 DB, SVC-03 Garage, SVC-09 Traefik, SVC-10 DNS, mail catcher | …`s.SLICES['svc01-09']`… |
| `core` | fast cross-cutting (discovery, slice-completeness, readme-links) | …`s.SLICES['core']`… |
| `tfplan-a` | heavy terraform apply/destroy/idempotency | …`s.SLICES['tfplan-a']`… |
| `tfplan-b` | terraform plan/shape/degraded | …`s.SLICES['tfplan-b']`… |
| `plan-preservation` | the offline-plan-preservation baseline (SLOW — minutes; use a longer timeout) | …`s.SLICES['plan-preservation']`… |
| `address-plan` | the platform index in every Terraform root: N = 0 golden, N = 1, parity, guard | …`s.SLICES['address-plan']`… |

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
# Run one slice (single-root invocation — preserves the four-root rule). The
# helper expands the slice to its file list from the committed slices.py mapping:
~/venv/devinfra/bin/python -m pytest -q \
  $(~/venv/devinfra/bin/python -c "import sys; sys.path.insert(0,'infra/tests'); import slices; print(' '.join('infra/tests/'+f for f in slices.SLICES['svc07a']))")
```

**Feature-branch meta-test deselect.** The two branch-context meta-tests
(`test_accessible_root_readme_links.py` → `core`,
`test_offline_plan_preservation.py` → `plan-preservation`) fail *by construction*
off `main`. On a feature branch, add the same `--deselect` the CI gate uses when
running the `core` and `plan-preservation` slices:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
# core slice on a feature branch:
~/venv/devinfra/bin/python -m pytest -q \
  $(~/venv/devinfra/bin/python -c "import sys; sys.path.insert(0,'infra/tests'); import slices; print(' '.join('infra/tests/'+f for f in slices.SLICES['core']))") \
  -k "not scope_guard"
# plan-preservation slice on a feature branch (longer timeout — it is slow):
~/venv/devinfra/bin/python -m pytest -q infra/tests/test_offline_plan_preservation.py \
  --deselect "infra/tests/test_offline_plan_preservation.py::TestPreExistingSuiteBaseline::test_no_pre_existing_test_fails"
```

On `main` run every slice with **no** deselection (the meta-tests pass on an empty
`main...HEAD` diff). See `.kiro/steering/testing-strategy.md` → "Offline gate —
how CI runs it" and "When a CI pipeline becomes relevant (threshold)".

### Offline Terraform format / validate / plan loop

`terraform fmt -recursive` is repo-wide, but `init` and `validate` act on a
**single root module** and are **not recursive** — run them **from inside each
Terraform root**, once per root. The roots are `infra/platform-foundation/`,
`infra/projects/_TEMPLATE/`, and one per implemented service
(`infra/projects/svc-01-sql-database/`, `svc-06-identity-provider/`,
`svc-07-secrets-manager/`, `svc-09-reverse-proxy/`). The CI gate's
`terraform:fmt-validate` job loops all of them; locally, run the two foundation
roots below and the service roots the same way. Use `init -backend=false` so
`validate` installs provider schemas without ever touching the GitLab-managed
remote state.

Formatting check (repo-wide, from the repo root):

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
terraform fmt -check -recursive
```

Validate the shared foundation root:

<!-- doctest: offline -->
<!-- cwd: infra/platform-foundation -->
```bash
cd infra/platform-foundation
terraform init -backend=false
terraform validate
```

Validate the per-project template root:

<!-- doctest: offline -->
<!-- cwd: infra/projects/_TEMPLATE -->
```bash
cd infra/projects/_TEMPLATE
terraform init -backend=false
terraform validate
```

An offline `terraform plan` (placeholder vars, `-refresh=false`) is documented in
the [platform-foundation README](../infra/platform-foundation/README.md#plan-offline-tier-1).

---

## Live / acceptance tests (requires a Proxmox test cluster)

**CI is NOT required to run these tests.** They read plain environment variables,
so the **primary, fully-supported path is running them locally** against an
ephemeral Proxmox SDN cluster with a local `.env`. CI is simply *one other place*
you can run the same tests, with the same variables injected as CI variables.

These tests run real `terraform apply`/`destroy` against a Proxmox SDN cluster and
prove the foundation + project roots provision, coexist with distinct VLANs,
isolate on `terraform destroy`, and fail correctly when the `SDN.Allocate`
privilege is missing.

> **Beyond SVC-07.** This walkthrough uses SVC-07 as the reference live/acceptance
> path. The other implemented services (SVC-01 PostgreSQL, SVC-06 ZITADEL, SVC-09
> Traefik) each ship their own provision-then-test walkthrough in their
> `INSTALL-RUNBOOK.md` and their own `requires-infra`/health acceptance — including
> SVC-06's **zero-human-token** org-provision mint (the provisioning PAT is minted
> at ZITADEL first-init and stored in OpenBao; see
> [`svc06-org-provision-token-wiring`](../.kiro/specs/svc06-org-provision-token-wiring/validation.md)).
> They follow the same interlock + throwaway-guard rules as the SVC-07 tier below.

## Provision-then-test: the whole path in order

This is the authoritative end-to-end order — from an empty throwaway cluster to a
passing SVC-07 live-test run — and each step links to its exact command block.
Follow it top to bottom; every SVC-07 env-var table and run block below is per-step
detail for one of these six steps.

1. Apply the platform-foundation root first — it creates the shared VLAN-20 VNet
   `p20` that every service attaches to; skip it and the SVC-07 containers fail at
   start with `bridge 'p20' does not exist`. See
   [platform-foundation README → Apply (Tier-2, requires-infra)](../infra/platform-foundation/README.md#apply-tier-2-requires-infra).
2. Apply the SVC-07 Terraform root to create the two OpenBao LXCs (primary +
   Transit unsealer). See
   [INSTALL-RUNBOOK → 1. Provision the two LXCs](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md#1-provision-the-two-lxcs).
3. **Satisfy the ADR-0004 reachability prerequisite** — a Proxmox SDN VLAN zone
   is Layer-2 only, so an off-VLAN control host (e.g. a developer workstation) has
   no route to the VLAN-20 guests (`10.0.20.10` / `10.0.20.11`) and every Ansible
   step below would SSH-time-out. This requires the Proxmox host to route +
   firewall VLAN 20 (a host VLAN sub-interface owning `10.0.20.1/24` + `ip_forward`
   + a `pve-firewall` allow rule for the dev host → VLAN 20 on tcp/22 and 80/443)
   plus a static route on the developer machine
   (`sudo ip route add 10.0.20.0/24 via <proxmox-lan-ip>`). The host-gateway half
   is host-level config outside the Terraform-managed SDN and is a separate
   follow-up step — this prerequisite must be satisfied; see
   [`.kiro/decisions/0004-ansible-control-node-placement-and-sdn-reachability.md`](../.kiro/decisions/0004-ansible-control-node-placement-and-sdn-reachability.md)
   and the
   [INSTALL-RUNBOOK reachability note](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md#1b-install-docker--compose-on-the-two-lxcs-the-common-role).
4. Generate the Ansible inventory from the SVC-07 Terraform outputs
   (`~/venv/devinfra/bin/python ansible/inventory/generate_inventory.py --root infra/projects/svc-07-secrets-manager`,
   writing the gitignored `ansible/inventory/svc-07-secrets-manager.generated.yml`),
   then install Docker + Compose on both LXCs by running the `common` role from the
   repo root against that generated inventory
   (`~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/svc-07-secrets-manager.generated.yml ansible/playbooks/common.yml`)
   — the stock template ships no Docker. See
   [INSTALL-RUNBOOK → 1b. Install Docker + Compose](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md#1b-install-docker--compose-on-the-two-lxcs-the-common-role).
5. Bring up OpenBao by running the `openbao_install` → `openbao_init_unseal` →
   `openbao_project_onboard` roles in order — from the repo root against the same
   generated inventory
   (`~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/svc-07-secrets-manager.generated.yml ansible/playbooks/openbao.yml --tags "install,init"` then `... --tags onboard`).
   See
   [INSTALL-RUNBOOK → 2. Install & bring up OpenBao](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md#2-install--bring-up-openbao).
6. Derive the `OPENBAO_TEST_*` variables from the instance you just built and write
   the throwaway `.env`. See
   [INSTALL-RUNBOOK → 3. Derive the test environment](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md#3-derive-the-test-environment-from-the-instance-you-just-built).
7. Run the SVC-07 live tests with `-m requires_infra` against what you built. See
   [INSTALL-RUNBOOK → 4. Run the requires_infra tests](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md#4-run-the-requires_infra-tests-against-what-you-built).

> **Run these ONLY against an ephemeral / throwaway Proxmox SDN cluster.** They
> create and tear down real SDN zones, VNets, and subnets. Never point them at a
> shared or production cluster; an interrupted `destroy` can orphan SDN objects.

### 1. Provide credentials via a local `.env` (never committed)

Copy the committed, placeholder-only template and fill in your test-cluster
values:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
cp .env.example .env
```

`.env` is gitignored; `.env.example` is the committed template. The variables:

| Variable | Used by | Notes |
|---|---|---|
| `PROXMOX_SDN_TEST_ENDPOINT` | apply-coexistence, destroy-isolation, applier/degraded tests | Test-cluster API URL. |
| `PROXMOX_SDN_TEST_TOKEN` | same tests | Token **with** `SDN.Allocate` — performs real apply/destroy. |
| `PROXMOX_TEST_ENDPOINT` | missing-`SDN.Allocate` negative test | Test-cluster API URL. |
| `PROXMOX_TEST_TOKEN_NO_SDN_ALLOCATE` | missing-`SDN.Allocate` negative test | Token **without** `SDN.Allocate`. The test asserts the apply fails and provisions nothing, so this token must **genuinely lack** `SDN.Allocate` — a privileged token here makes the test fail. |
| `PROXMOX_TEST_PROJECT_SLUG` | missing-`SDN.Allocate` negative test | A slug registered in `projects.yaml`; defaults to `acmefleet`. |

Never commit `.env` and never paste real tokens into `.env.example`.

#### SVC-07 OpenBao engine/auth/audit contract tests

**These tests need a live throwaway OpenBao to point at.** The tests below are
`requires_infra`, so they assume an OpenBao instance already exists. The full
ordered path from an empty cluster to a passing run is the
[Provision-then-test walkthrough](#provision-then-test-the-whole-path-in-order)
above — follow it as the authoritative sequence; the per-step build detail lives
in the [SVC-07 install runbook](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md).
The environment-variable table alone assumes an OpenBao that already exists; the
walkthrough above and the runbook are how you create that OpenBao in the first
place and derive the `OPENBAO_TEST_*` variables (below) from the instance you
just built.

The SVC-07 secrets-manager contract tests
(`infra/tests/test_svc07_openbao_engine_contract.py`, spec task 7.4) assert what a
**live OpenBao mount shape** actually stores and emits for the `jwt` role, the
`database` role, the `aws` role, and the file audit device (Req 2.2, 2.3, 3.2,
3.3, 4.2, 4.3, 7.1). They are `requires_infra` (deselected by default) and skip
cleanly when the OpenBao variables below are absent — the same clean-skip
contract as the Proxmox live tests. They reach a live OpenBao over its HTTP API
(stdlib `urllib`, no `bao` binary needed on the runner).

| Variable | Used by | Notes |
|---|---|---|
| `OPENBAO_TEST_ADDR` | all SVC-07 live tests (contract + auto-unseal) | Live **throwaway** OpenBao **primary** API base URL (e.g. `https://127.0.0.1:8200`). The contract tests WRITE disposable `ctest-*` policies/roles and enable a file audit device, then tear them down; the auto-unseal test STOPS/STARTS its container — point this at an ephemeral instance only, never production. |
| `OPENBAO_TEST_TOKEN` | same tests | A `platform-admin`-scoped (or root) token on the throwaway instance, able to write+read `sys/policies/acl/*`, `auth/jwt/role/*`, `database/roles/*`, `aws/roles/*`, and enable+read a `file` audit device; the auto-unseal test uses it to read `sys/health`. Threaded only into request headers, never logged. |
| `OPENBAO_TEST_SKIP_TLS_VERIFY` | same tests | Optional. `1`/`true` (default) skips TLS verification for the ephemeral instance's self-signed cert; set `0` to enforce. |
| `OPENBAO_TEST_AUDIT_HOST_DIR` | audit-line contract test only | Optional. A directory the live OpenBao writes `/openbao/audit` into **and** the test runner can read back, needed for the Req 7.1 one-JSON-object-per-line assertion. When unset, only that one assertion skips (the role-shape tests still run). |
| `OPENBAO_TEST_UNSEALER_ADDR` | auto-unseal test only (`test_svc07_openbao_autounseal.py`) | The Transit **unsealer's** API base URL (e.g. `https://127.0.0.1:8201`). Used to confirm the unsealer is healthy before the round-trip (Req 5.3) and to seal it for the Req 5.7 present-but-sealed swap-gate arm. |
| `OPENBAO_TEST_PRIMARY_CONTAINER` | auto-unseal test only | The docker container **name/id** of the primary OpenBao container, cycled with `docker stop`/`start`/`restart` to trigger auto-unseal and read its logs (Req 5.3, 5.6, 5.7). Requires a `docker` CLI on the runner. |
| `OPENBAO_TEST_UNSEALER_CONTAINER` | auto-unseal test only | The docker container **name/id** of the Transit unsealer container, stopped for the Req 5.6 "unsealer unreachable" swap-gate arm and restarted afterwards. Requires a `docker` CLI on the runner. |
| `OPENBAO_TEST_PRIMARY_DOCKER_HOST` / `OPENBAO_TEST_UNSEALER_DOCKER_HOST` | auto-unseal test only (optional) | The docker endpoint of each guest (for example `ssh://root@<guest-ip>`), applied to the commands for that container, because the primary and the unsealer run on different guests (WS-C40). Unset keeps the ambient docker context. |
| `OPENBAO_TEST_ALLOW_SEAL` (auto-unseal arms) | auto-unseal negative arms | Opt-in for the "unsealer stopped" and "unsealer sealed" arms. **Destructive on the throwaway cluster:** the unsealer comes back Shamir-sealed and the bring-up keeps no Shamir keys, so SVC-07 (and its dependents) need a clean-slate and re-bootstrap afterwards (WS-C40). |
| `OPENBAO_TEST_ONBOARD_DELEGATE_HOST` | onboard idempotency test (optional) | The primary guest address (for example `10.0.20.10`). The fixture then delegates the role's `docker exec` calls there, as the consumer flow does; needed when the tests run on a workstation rather than on the primary guest (WS-C40). |

Run the SVC-07 contract tier against a live throwaway OpenBao:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
set -a && . ./.env && set +a
~/venv/devinfra/bin/pytest -m requires_infra \
  infra/tests/test_svc07_openbao_engine_contract.py -v
```

Run the SVC-07 auto-unseal round-trip + swap-gate seal tier (needs the primary +
unsealer APIs, a `docker` CLI, and both container names — it stops/starts
containers, so use a throwaway stack only):

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
set -a && . ./.env && set +a
~/venv/devinfra/bin/pytest -m requires_infra \
  infra/tests/test_svc07_openbao_autounseal.py -v
```

### 2. Run the live tests locally (primary path)

Load `.env` into the **same shell** that runs `pytest` — the variables must be
present in the process environment, not merely exported in a different terminal:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
set -a && . ./.env && set +a
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/pytest -m requires_infra \
  infra/tests/test_degraded_sdn_use.py \
  infra/tests/test_integration_apply.py \
  infra/tests/test_destroy_isolation.py \
  infra/tests/test_degraded_modes.py -v
```

The `-m requires_infra` flag is required: it opts into the live tier, overriding
the default `-m "not requires_infra"` deselection in the root `pytest.ini`.
Without it, the live tests would be deselected and nothing live would run.

**Run the safest test first.** The negative-auth test *expects* the apply to fail,
so it provisions nothing — start there before running any test that creates real
SDN objects:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
set -a && . ./.env && set +a
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/pytest -m requires_infra \
  infra/tests/test_degraded_sdn_use.py::TestMissingSdnUseAuthorizationFailure -v
```

If a live apply appears to hang or error partway through, stop and inspect the
cluster's SDN state before re-running — do not blindly re-run a `destroy`, which
could orphan objects.

### 3. Running the same tests in CI (an alternative, not a requirement)

The same tests run unchanged in CI when the five variables above are supplied as
CI variables instead of a local `.env` (and the run opts into the live tier with
`-m requires_infra`). CI is just another environment that happens to have the
variables present; it is **not** a precondition for the live/acceptance tier.
When the variables are absent (no cluster, no CI creds), the live tests **skip**
— they never fail for lack of infrastructure. And because the live tests are
deselected by default (`-m "not requires_infra"`), a run that forgets to opt in
simply never touches them rather than accidentally running them.

---

## Deploy every implemented service from scratch (all-services walkthrough)

The [Provision-then-test walkthrough](#provision-then-test-the-whole-path-in-order)
above is the per-service deep-dive for **OpenBao (SVC-07)**. This section zooms out
to the whole platform: the dependency-ordered, top-to-bottom from-scratch bring-up
of **every** implemented service (per the root
[README "Implemented services" index](../README.md)) on an empty throwaway Proxmox
cluster, followed by teardown in reverse. It is the one document a new operator
follows to take a bare cluster to a fully-deployed, health-gated platform without
reconstructing the order from four separate runbooks. Each service step links to
its own `INSTALL-RUNBOOK.md` for depth.

Every command block below mirrors a command actually executed against the live
the throwaway cluster during this spec's validation — the walkthrough is
proven, not asserted.

> **PREREQUISITES — read before running any live step.**
>
> <!-- doctest: display-only -->
> ```text
> 1. Live-run interlock (every destructive command).
>    - Arm AGENT_LIVE_AUTHORIZED=1 in the PROCESS ENVIRONMENT of each destructive
>      command (as shown inline below) — never a committed file key.
>    - Cluster identity is resolved from the gitignored .env.throwaway.
>    - The fail-closed throwaway guard (scripts/installer/throwaway_guard.py) must
>      AUTHORIZE: the resolved identity (<proxmox-lan-ip> / node <node>) must be on
>      scripts/installer/throwaway-clusters.yml. If it REFUSES, stop — never work
>      around it.
>    - Run ONLY against a throwaway / ephemeral cluster, never shared/acceptance/prod.
>
>
> 2. OPENBAO_ADMIN_TOKEN — resolved from the cluster env file by every installer.
>    - SVC-07's own bootstrap writes OPENBAO_ADMIN_TOKEN into .env.throwaway by name
>      (the value is never echoed), so it is present in the cluster env file once
>      SVC-07 has run.
>    - Every installer takes the PROCESS ENV first, then the cluster env file
>      (WS-C45; SVC-06 joined on 2026-11-18). Do NOT keep an exported token across a
>      SVC-07 rebuild: the stale exported value wins over the freshly written file and
>      every OpenBao call is denied. Source the env file in a subshell if you need it:
>          ( set -a; . ./.env.throwaway; set +a; <command> )
>
> 3. SDN reachability (ADR-0004) must already be satisfied.
>    - A Proxmox SDN VLAN zone is Layer-2 only; an off-VLAN control node needs a
>      static route to 10.0.20.0/24 via the Proxmox host before any live Ansible or
>      health step will connect instead of timing out. See the
>      "SDN VLAN reachability" section below for the full two-part prerequisite.
> ```

See [SDN VLAN reachability](#sdn-vlan-reachability-before-any-live-ansibletest-step-against-a-served-vlan)
for the control-node static route and host-gateway detail that prerequisite 3 refers to.

### Dependency order (the spine)

Stand the services up in this order — it is dependency-driven, so each step's
prerequisites are satisfied by the steps above it:

1. **platform-foundation** — creates the shared VLAN-20 SDN VNet `p20` and the host
   L3 gateway every service attaches to. Skip it and every service fails at
   container start with `bridge 'p20' does not exist`.
2. **SVC-07 (OpenBao)** — the secrets manager. Every later service stores its
   generated credentials in OpenBao, so it comes up first.
3. **SVC-10 (PowerDNS)** — the platform zone `PLATFORM_DOMAIN`. SVC-08's ACME checks
   DNS-01 records through it.
4. **SVC-08 (internal PKI)** — the CA on SVC-07. It publishes the root and issues the
   OpenBao listener certificates. Everything installed after it trusts the root.
5. **SVC-07 again** — the re-run switches the primary's transit seal client and its
   in-container CLI to verify against the root (`changed=1`, then `changed=0`).
6. **SVC-09 (Traefik)** — owns the real `edge` network; with the root published it
   gets the `internal` ACME resolver and serves a CA-issued wildcard from the start.
7. **SVC-06 (ZITADEL)** — the identity provider, with its own backing SVC-01 DB.
8. **Mail catcher**, then **SVC-03 (Garage)** — routes behind Traefik, secrets in OpenBao.
9. **SVC-17/18 (observability)** — last of the shared services; scrapes everything above.
   No TLS mock: Grafana's route gets the CA certificate from Traefik.
10. **SVC-10 again** — syncs one A record per guest from every generated inventory.
11. **A project** — `project-consumer-bootstrap.yml` (acmefleet) and its
    `hello-workload-deploy.yml`; then SVC-10 and SVC-17/18 once more, so the project
    guests get DNS records, exporters, log shipping and scrape targets (WS-C58).

This order was proven by a from-scratch rebuild on 2026-11-18 (spec
`.kiro/specs/svc-08-internal-pki/`, validation R1-R12). If SVC-08 is installed later on
an existing platform instead, re-run SVC-07, SVC-09 and SVC-17/18 afterwards.

**SVC-01 (PostgreSQL) has no standalone step here** — it is covered and validated by
the dedicated backing DB that SVC-06 stands up as its child `svc-01-bootstrap` run
(`shared-zitadel`), a real, healthy SVC-01 instance on VLAN 20. Onboarding a sample
project (e.g. `acmefleet` on VLAN 100) with a standalone per-project SVC-01 is
**out of scope** — deferred to its own future spec.

### 1. platform-foundation — create `p20` + the host gateway

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/localhost.yml \
  ansible/playbooks/platform-bootstrap.yml \
  -e cluster_env_file=.env.throwaway -e bootstrap_scope=all -e bootstrap_pve_identity=true
```

Gate — confirm the shared VNet `p20` now exists on the cluster SDN:

<!-- doctest: display-only -->
```bash
pvesh get /cluster/sdn/vnets   # p20 is listed
```

Depth: [platform-foundation install runbook](../infra/platform-foundation/INSTALL-RUNBOOK.md).

### 2. SVC-07 (OpenBao) — secrets manager

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/localhost.yml \
  ansible/playbooks/svc-07-bootstrap.yml \
  -e cluster_env_file=.env.throwaway
```

Gate — `bao status` on the primary reports an initialised, unsealed, active node:

<!-- doctest: display-only -->
```bash
bao status   # Initialized=true, Sealed=false, HA Mode=active
```

SVC-07's bootstrap writes `OPENBAO_ADMIN_TOKEN` into `.env.throwaway` by name (value
never echoed) — this is the token prerequisite 2 above relies on: SVC-01 and SVC-17/18
resolve it from the cluster env file automatically, while SVC-06 requires it exported
into the process env. For the per-step OpenBao deep-dive see the
[Provision-then-test walkthrough](#provision-then-test-the-whole-path-in-order) above
and the [SVC-07 install runbook](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md).

### 2a. SVC-10 (PowerDNS), SVC-08 (internal PKI), SVC-07 re-run

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
for pb in svc-10-bootstrap.yml svc-08-bootstrap.yml svc-07-bootstrap.yml; do
  AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook \
    -i ansible/inventory/localhost.yml ansible/playbooks/$pb \
    -e cluster_env_file=.env.throwaway || break
done
```

Gate — OpenBao verifies against the published root:

<!-- doctest: display-only -->
```bash
BAO_ADDR=https://10.0.20.10:8200 BAO_CACERT=.pki/platform-root-ca.pem bao status   # Sealed false
```

Depth: [SVC-10](../infra/projects/svc-10-internal-dns/INSTALL-RUNBOOK.md),
[SVC-08](../infra/projects/svc-08-internal-pki/INSTALL-RUNBOOK.md) install runbooks.

### 3. SVC-09 (Traefik) — ingress; owns the real `edge` network

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/localhost.yml \
  ansible/playbooks/svc-09-bootstrap.yml \
  -e cluster_env_file=.env.throwaway \
  -e traefik_dashboard_auth_disabled=true
```

`traefik_dashboard_auth_disabled=true` is the default-off dev stand-in
(ADR-0014 / mock-stand-ins) required during the pre-ZITADEL window — the dashboard
is internal-only on VLAN 20 regardless, and flips to **real** ZITADEL forward-auth
once SVC-06 is up and its forward-auth address is set. Without this flag SVC-09 fails
**CLOSED** (it refuses to serve an anonymous dashboard) — that is correct behaviour,
not a bug.

Gate — the HTTP listener redirects to HTTPS (301):

<!-- doctest: display-only -->
```bash
curl -s -o /dev/null -w '%{http_code}' http://10.0.20.12/   # 301
```

Depth: [SVC-09 install runbook](../infra/projects/svc-09-reverse-proxy/INSTALL-RUNBOOK.md).

### 4. SVC-06 (ZITADEL) — identity; stands up its own backing SVC-01

The orchestrator resolves `OPENBAO_ADMIN_TOKEN` from the cluster env file (prerequisite 2):

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/localhost.yml \
  ansible/playbooks/svc-06-bootstrap.yml \
  -e cluster_env_file=.env.throwaway \
  -e svc06_zitadel_vmid=1103
```

The SVC-06 bootstrap stands up its own backing SVC-01 PostgreSQL child
(`shared-zitadel`) as a `svc-01-bootstrap` run, with its mocks OFF against the real
Traefik `edge` network.

Gates — the backing DB accepts connections and ZITADEL's OIDC discovery answers 200
through Traefik:

<!-- doctest: display-only -->
```bash
pg_isready -h 10.0.20.14               # backing SVC-01 accepting
curl -sk -H 'Host: auth.platform.example.test' \
  https://10.0.20.12/.well-known/openid-configuration   # HTTP 200
```

Depth: [SVC-06 install runbook](../infra/projects/svc-06-identity-provider/INSTALL-RUNBOOK.md).

### 4a. Mail catcher and SVC-03 (Garage)

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
for pb in mailcatcher-bootstrap.yml svc-03-bootstrap.yml; do
  AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook \
    -i ansible/inventory/localhost.yml ansible/playbooks/$pb \
    -e cluster_env_file=.env.throwaway || break
done
```

### 5. SVC-17/18 (observability) — last; scrapes everything above

Observability comes up last, after everything it observes is running. The orchestrator
resolves `OPENBAO_ADMIN_TOKEN` from the cluster env file automatically (prerequisite 2),
so no manual export is required for this step:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/localhost.yml \
  ansible/playbooks/svc-17-18-bootstrap.yml \
  -e cluster_env_file=.env.throwaway
```

With the SVC-08 root published the installer selects the real-CA path for Grafana
(Traefik's ACME certificate). Without SVC-08, pass `-e obs_tls_self_signed=true`
(the default-off dev stand-in); otherwise SVC-17/18 fails **CLOSED**. Passing the mock
while the root is published also fails closed.

Gates — Grafana answers 200 through Traefik, Loki is ready, and the V1 Prometheus
scrape set is up:

<!-- doctest: display-only -->
```bash
curl -sk -H 'Host: grafana.platform.example.test' \
  https://10.0.20.12/api/health     # HTTP 200
curl -s http://10.0.20.20:3100/ready                     # Loki ready (200)
# Prometheus V1 scrape set up==1 for zitadel / openbao / postgres / traefik + prometheus self
```

Depth: [SVC-17/18 install runbook](../infra/projects/svc-17-18-observability/INSTALL-RUNBOOK.md).

### 6. SVC-10 re-run, then a project

> **From v0.19.0:** the project step is `consumer_apply.py register` then `apply` (see the [apply reference](CONSUMER-APPLY-REFERENCE.md)), and the separate `hello-workload-deploy.yml` run no longer registers the route. The commands below are the v0.18.0 flow and still work. A registration merge request is checked by the CI gate described in the apply reference and merged by the scheduled `registry:merge` job when the operator has set it up, otherwise by a person.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/svc-10-bootstrap.yml -e cluster_env_file=.env.throwaway
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/project-consumer-bootstrap.yml -e cluster_env_file=.env.throwaway -e project_slug=acmefleet
~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/acmefleet-workload.generated.yml \
  ansible/playbooks/hello-workload-deploy.yml -e cluster_env_file=.env.throwaway \
  -e project_slug=acmefleet -e hello_workload_enabled=true
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/svc-10-bootstrap.yml -e cluster_env_file=.env.throwaway
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/svc-17-18-bootstrap.yml -e cluster_env_file=.env.throwaway
```

Gate — every route verifies against the root (`<domain>` = `PLATFORM_DOMAIN`):

<!-- doctest: display-only -->
```bash
curl --cacert .pki/platform-root-ca.pem https://grafana.<domain>/   # 302, no -k
```

### Mocks & degraded-mode

Two default-off dev stand-ins are relevant here (only the first is used in the chain above). Both exist only to let a service come up
before its real dependency does; both **fail CLOSED when off and the real dependency
is absent** — by design, so a misconfiguration surfaces loudly rather than silently
degrading to no-auth or no-TLS:

| Mock flag | Service | Stand-in behaviour (when `true`) | Flips to real when |
|---|---|---|---|
| `traefik_dashboard_auth_disabled=true` | SVC-09 | Dashboard served without forward-auth (internal-only on VLAN 20) | SVC-06 forward-auth is wired (flag back to its default `false`) |
| `obs_tls_self_signed=true` | SVC-17/18 | Grafana served a self-signed cert via SVC-09's file provider | not needed once SVC-08 publishes the root; set together with the root it fails closed |

In production both flags stay at their default (`false`): Traefik owns real TLS + the
real `edge` network, and the real dependencies are present.

### Teardown (reverse order)

Tear projects down first with their own clean-slate, then let the platform clean-slate
discover every shared service (its `platform_clean_slate_services` catalog, SVC-08
included) and run each one's own clean-slate in turn before the fabric:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/project-consumer-bootstrap.yml -e cluster_env_file=.env.throwaway \
  -e clean_slate=true -e clean_slate_confirm=force -e project_slug=acmefleet \
  -e consumer_proxmox_host=<proxmox-lan-ip> -e consumer_workload_vmid=100001

AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/platform-bootstrap.yml -e cluster_env_file=.env.throwaway \
  -e clean_slate=true -e clean_slate_confirm=force \
  -e platform_clean_slate_proxmox_host=<proxmox-lan-ip> -e platform_clean_slate_reboot=true \
  -e platform_clean_slate_remove_zone_occupants=true
```

`platform_clean_slate_remove_zone_occupants=true` removes project VNets (here `p100`)
that the consumer clean-slate leaves in the zone; it only removes VNets with no guest
attached. Without it the platform teardown halts with that remedy. A single service can
still be reset on its own with its bootstrap's `-e clean_slate=true -e clean_slate_confirm=force`.

End-state gate — no service guests survive and every root's Terraform state is empty:

<!-- doctest: display-only -->
```bash
pct list                 # no svc guests remain
terraform state list     # empty, per root
```

If a Terraform step fails with `fork/exec .terraform/providers/.../terraform-provider-proxmox_...: permission
denied`, the repository sits on a filesystem that dropped the provider binary's execute bit (seen on an NFS copy of
the tree). Put the provider cache on local disk with `plugin_cache_dir = "$HOME/.terraform.d/plugin-cache"` in
`~/.terraformrc` and re-run `terraform init -upgrade` in the affected root; the provider is then linked from the cache
and keeps its execute bit.

Two known teardown gotchas:

- If a root was left after an offline `terraform init -backend=false`, a live state
  op will refuse until you re-initialise the real backend with
  `terraform init -reconfigure`.
- The SDN zone/bridge can survive `terraform destroy` until the host re-reads its
  SDN config. The platform clean-slate now applies the (empty) cluster SDN config
  itself (`pvesh set /cluster/sdn`, WS-C25) and re-checks; only if the bridge still
  survives does it halt and offer the host reboot (`-e platform_clean_slate_reboot=true`,
  default OFF, ADR-0011). Set `-e platform_clean_slate_sdn_apply=false` to skip the
  automatic apply on a host with other pending SDN changes (it applies the whole
  cluster SDN config). The
  gateway-side teardown and its reboot-persistence behaviour are covered in
  [Gateway operator walkthrough → decommission-teardown](#gateway-operator-walkthrough--configure--reach--decommission-teardown--reboot-persistence).

---

## Two platforms on one LAN: the address-plan acceptance (AC-11)

The live acceptance of `platform-address-plan`: a fresh platform with `PLATFORM_INDEX=1` on the throwaway host, next to a platform with
index 0 on another host, from one workstation. **Only the throwaway host is changed**; the other platform is only read (its `status`, a
route and HTTPS probe). Every changing command runs with `AGENT_LIVE_AUTHORIZED=1` in its own environment, after the throwaway guard
authorized the cluster. Below, `<throwaway-host>` is the throwaway host (index 1, domain `throwaway.example.test`) and `<other-host>` the
platform with index 0, which is never in `throwaway-clusters.yml`.

**Before.** The throwaway host is a pristine Proxmox VE install and is the only entry of `scripts/installer/throwaway-clusters.yml`
(check its node name after a reinstall). The workstation already routes `10.0.0.0/16 via <other-host>`.

<!-- doctest: display-only -->
```bash
ip -j route show | python3 -c 'import json,sys; [print(r["dst"], r.get("gateway","")) for r in json.load(sys.stdin) if r["dst"].startswith("10.")]'
ssh root@<throwaway-host> 'command -v arping || echo "arping missing (package iputils-arping): the duplicate check will say unknown"'
```

**1. The env file, the index and the guard.** The wizard must choose index 1 by itself (the reason names the route via
`<other-host>`); stop if it does not. The guard authorizes only with `AGENT_LIVE_AUTHORIZED=1` in its environment and exits 0;
any other exit code stops the run (after a reinstall, check the allowlist's `node_name`).

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/cluster_env_wizard.py --discover --host <throwaway-host> \
  --domain throwaway.example.test --env-file cluster.throwaway.env --json
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/python scripts/installer/throwaway_guard.py --service platform \
  --env-file cluster.throwaway.env --allowlist scripts/installer/throwaway-clusters.yml
```

**2. Install and deploy** (the quick start's steps 3 to 5, with this env file). Apply asks for the one workstation route
`10.1.0.0/16 via <throwaway-host>`.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
mkdir -p infra/projects/notes && cp examples/notes-app/consumer-manifest.yml infra/projects/notes/
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/python scripts/installer/consumer_apply.py apply --install-missing \
  --manifest infra/projects/notes/consumer-manifest.yml --cluster-env cluster.throwaway.env --format json
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/python examples/notes-app/deploy.py --slug notes --cluster-env cluster.throwaway.env
```

**3. Check.** `status` converges, its `platform.address_plan` says index 1, block `10.1.0.0/16`, `duplicate_gateway: none`; every
address in the handoff is in `10.1.0.0/16`; the workstation has exactly the two platform routes and reaches both services VLANs and
both DNS servers; the other platform's `status` is the same before and after.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/consumer_apply.py status \
  --manifest infra/projects/notes/consumer-manifest.yml --cluster-env cluster.throwaway.env --format json
grep -oE '10\.[0-9]+\.[0-9]+\.[0-9]+' infra/projects/notes/consumer-handoff.yml | sort -u     # all 10.1.x.x
curl -sk -o /dev/null -w '%{http_code}\n' https://10.0.20.12/ ; curl -sk -o /dev/null -w '%{http_code}\n' https://10.1.20.12/
dig +short @10.1.20.25 notes.throwaway.example.test     # the index-1 ingress, 10.1.20.12
```

**4. Teardown** (the throwaway host only): the project's clean-slate, then the platform's. The platform's clean-slate also removes
the workstation's host keys of its guests (`~/.ssh/known_hosts.d/thepudding-<N>`, and the entries an earlier release wrote for
`10.<N>.*` into `~/.ssh/known_hosts`), so a reinstall with new host keys meets no stale key.
The installer's API token (`PROXMOX_API_TOKEN` in the cluster env file) keeps working on the host after the teardown; add
`-e platform_clean_slate_revoke_host_access=true` to the platform's clean-slate to remove it on the host and from the env file
(another clone that uses the same token then loses access too).

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/project-consumer-bootstrap.yml -e cluster_env_file=cluster.throwaway.env \
  -e clean_slate=true -e clean_slate_confirm=force -e project_slug=notes \
  -e consumer_proxmox_host=<throwaway-host> -e consumer_workload_vmid=100001
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/ansible-playbook -i ansible/inventory/localhost.yml \
  ansible/playbooks/platform-bootstrap.yml -e cluster_env_file=cluster.throwaway.env \
  -e clean_slate=true -e clean_slate_confirm=force \
  -e platform_clean_slate_proxmox_host=<throwaway-host> -e platform_clean_slate_reboot=true \
  -e platform_clean_slate_remove_zone_occupants=true
```
The platform's clean-slate ends with `workstation_network.py undo` for its platform on this workstation (the route by the path
it was added with, the SSH pin, the DNS files; never another platform's) and reports what it removed and left. A route added by
hand before workstation-networking is not recorded: remove it yourself (`sudo ip route del 10.1.0.0/16 via <throwaway-host>`).

## AC-12: the reinstalled throwaway host without a manual step

The live check of `host-prerequisites-auto-install` (its AC-9) and, in the later steps, of `workstation-networking`. Same roles as
AC-11: `<throwaway-host>` is reinstalled from the Proxmox VE ISO and is the only entry of `throwaway-clusters.yml`; the other platform
is only read. **No package is installed by hand on the host.**

**Before.** The host is pristine: neither `sudo` nor iputils `arping` (record what the check says; Debian's `arping` may be there).

<!-- doctest: display-only -->
```bash
ssh root@<throwaway-host> 'command -v sudo; arping -V 2>&1 | head -1; dpkg-query -W -f="\${Status}\n" arping iputils-arping 2>&1'
```

**1. The wizard installs the prerequisites.** Its `--json` result must show `host_prerequisites.action: installed` with both packages
in `installed` (and `replaced: ["arping"]` when the host had Debian's `arping`), and the run continues to the env file. Record
`refreshed` and every `warnings` entry (`package_repository_unauthorized` names the enterprise repository on a host without a
subscription; that is expected and does not stop the run). A second run must say `action: none` and install nothing. Stop on
`host_prerequisites_install_failed` and record its `context` (exit status, last lines).

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/cluster_env_wizard.py --discover --host <throwaway-host> \
  --domain throwaway.example.test --env-file cluster.throwaway.env --json
~/venv/devinfra/bin/python scripts/installer/cluster_env_wizard.py --discover --host <throwaway-host> \
  --domain throwaway.example.test --env-file cluster.throwaway.env --json      # action: none
ssh root@<throwaway-host> 'command -v sudo && arping -V 2>&1 | head -1'          # sudo, iputils
```

**Workstation (workstation-networking AC-9).** On the owner's desktop with NetworkManager, CITADEL (N = 0) side by side.
Before: record `ip -j route show`, `nmcli -g ipv4.routes connection show <profile>`, `ls /etc/systemd/resolved.conf.d /etc/thepudding/dnsmasq.d`
and `~/.ssh/config`, and remove the AC-11 leftovers by hand (the `10.1.0.0/16` route, the manual `Host 10.1.*` block if you want to
see it replaced, the `tp-n1` dummy link).

**Precondition: a workstation with a v0.21.0 platform** (here CITADEL, N = 0, `lab.meridian.test`). v0.21.0 configured the
workstation's DNS as global systemd-resolved drop-ins (`DNS=10.0.20.25`; on the owner's workstation `citadel-lab-dns.conf` and
`platform-dns.conf`). Global servers share one list, so resolved would also send N = 1's domain to `10.0.20.25` and accept its
NXDOMAIN. Before AC-12 that platform moves to the local forwarder. This is a precondition, not an intervention: the owner runs it
by hand, from the clone at `main`.

> **Timing.** These steps change this workstation's DNS for that platform. Do not run them while a live step on that platform
> depends on name resolution (an apply, a deploy, a status run, a browser login); run them between such steps.

Run **one step at a time**: paste one block, read its output, and go on only when the output is what the step says. Do not paste
several steps together. Run every block from the clone's root (the directory that holds `scripts/installer/workstation_setup.py`),
at `main`. These steps changed a workstation's DNS once while an earlier step had failed (the AC-12 precondition finding of
2026-12-15); the checks below are there so that cannot happen again.

(1) The one-time setup (the one announced stop per workstation, with the sudo password once). The first line stops at once when you
are not in the clone:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
test -f scripts/installer/workstation_setup.py || { echo "run from the thepudding clone"; exit 1; }
sudo python3 scripts/installer/workstation_setup.py install
```

Check the output before you go on: no error, and the last line is `Undo: sudo python3 scripts/installer/workstation_setup.py remove`.

<!-- doctest: requires-infra -->
```bash
systemctl is-active thepudding-dns.service      # active (the forwarder's own unit; dnsmasq.service is never enabled)
ss -lunp | grep ':53 '                          # 127.0.0.153 (dnsmasq) and 127.0.0.53/127.0.0.54 (resolved), nothing on 0.0.0.0
```

Check the output before you go on: `active`, and the three listeners named.

(2) Check each legacy drop-in before it goes: is its domain still served by the server the file names? A non-empty SOA answer
means served; an empty one means the domain is gone. On the owner's workstation `lab.meridian.test` is served and
`lab.thepudding.eu` is not (no SOA from `10.0.20.25`).

<!-- doctest: requires-infra -->
```bash
for f in /etc/systemd/resolved.conf.d/citadel-lab-dns.conf /etc/systemd/resolved.conf.d/platform-dns.conf; do
  dns=$(sed -n 's/^DNS=//p' "$f"); dom=$(sed -n 's/^Domains=~//p' "$f")
  echo "$f: $dom via $dns: $(dig +short +time=2 +tries=1 @"$dns" "$dom" SOA | head -1 || true)"
done                                            # citadel-lab-dns.conf: an SOA line; platform-dns.conf: nothing
```

Check the output before you go on: you know which domains are served. Only those are registered in the next three steps.

(3) Register every domain that is still served through the helper, for its own platform index, before its legacy file goes. Here
only N = 0, `lab.meridian.test` → `10.0.20.25`; a domain that is not served is not registered. Three blocks, one after the other.

(3a) The forwarder's file:

<!-- doctest: requires-infra -->
```bash
sudo -n /usr/local/libexec/thepudding/workstation-helper dns-forward 0 lab.meridian.test 10.0.20.25
```

Check the output before you go on: no error.

(3b) The forwarder must answer:

<!-- doctest: requires-infra -->
```bash
dig +short @127.0.0.153 auth.lab.meridian.test  # 10.0.20.12
```

Check the output before you go on: `10.0.20.12`. If it is empty, stop here: do not run (3c) or (4).

(3c) The resolved drop-in, only once the forwarder answers:

<!-- doctest: requires-infra -->
```bash
sudo -n /usr/local/libexec/thepudding/workstation-helper dns-resolve 0 lab.meridian.test
```

Check the output before you go on: no error, and `/etc/systemd/resolved.conf.d/thepudding-0.conf` exists.

(4) Back the legacy files up instead of deleting them, with one setup command. It moves each earlier release's global drop-in (one
that sets `DNS=` and routes a domain with `~`) to `/root/thepudding-dns-backup/` and restarts resolved, but **only** if, for every
domain its server still answers, the forwarder answers too and the platform's `thepudding-<N>.conf` files exist. Otherwise it stops
with the reason, the command that fixes it, and the words "nothing was moved". If resolved does not restart, or the forwarder stops
answering after the move, it puts the files back. A domain that its server no longer answers (here `lab.thepudding.eu`) needs no
forwarder and goes with the rest.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
sudo python3 scripts/installer/workstation_setup.py migrate-legacy-dns
```

Check the output before you go on: one `moved ...` line per legacy file, `restarted systemd-resolved`, and the `Rollback:` line. If it
stopped, fix what it names and run it again.

Rollback, in one line (the legacy files back, resolved restarted; the helper's `thepudding-0.conf` files stay and do no harm):

<!-- doctest: display-only -->
```bash
sudo sh -c 'mv /root/thepudding-dns-backup/*.conf /etc/systemd/resolved.conf.d/ && systemctl restart systemd-resolved'
```

(5) Verify: CITADEL's name through `127.0.0.153`, a public name, and the first lookup after a reset without a stall:

<!-- doctest: requires-infra -->
```bash
resolvectl dns | head -1; resolvectl domain | head -1   # Global: 127.0.0.153 only; Global: ~lab.meridian.test
dig +short @127.0.0.153 auth.lab.meridian.test          # 10.0.20.12, through the forwarder
resolvectl query auth.lab.meridian.test                 # 10.0.20.12
resolvectl query debian.org                             # answered (a public name)
sudo resolvectl reset-server-features
time resolvectl query auth.lab.meridian.test            # first lookup after the reset: answered, under 1 s
time resolvectl query debian.org                        # under 1 s
```

**2. The phase 0.2 gates with the forwarder in place** (the one-time setup already ran in the precondition; on a workstation
without a v0.21.0 platform, run `sudo python3 scripts/installer/workstation_setup.py install` first):

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
dig @127.0.0.153 debian.org | grep status               # REFUSED at once: the forwarder has no upstream
resolvectl query debian.org                              # public names still resolve, without delay
```

**3. Apply** (`--install-missing`, no further workstation stop): the result's `workstation.route.path` is `nm` (persistent),
`workstation.ssh_pin.written` is true, `workstation.dns.path` is `helper`; record every `workstation.warnings` entry.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
AGENT_LIVE_AUTHORIZED=1 ~/venv/devinfra/bin/python scripts/installer/consumer_apply.py apply --install-missing \
  --manifest infra/projects/notes/consumer-manifest.yml --cluster-env cluster.throwaway.env --format json
```

**4. Both platforms side by side, and the first lookup after a reset** (under 1 s each; the dummy link took 20 s):

<!-- doctest: requires-infra -->
```bash
dig +short @127.0.0.153 auth.throwaway.example.test     # 10.1.20.12
resolvectl reset-server-features
time resolvectl query auth.throwaway.example.test        # 10.1.20.12, under 1 s
time resolvectl query auth.<citadel-domain>              # 10.0.20.12, under 1 s
ssh 10.1.20.10 true && ssh 10.0.20.10 true               # both pins work
```

**5. Undo for N = 1 leaves CITADEL working:** the platform's clean-slate ends with the workstation undo; afterwards check that
N = 1's profile route, `Host 10.1.*` block and `thepudding-1.conf` files are gone, and that CITADEL's route, pin and lookups work.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/workstation_network.py status --cluster-env cluster.throwaway.env --format json
resolvectl query auth.<citadel-domain>                   # still 10.0.20.12
```

## What actually needs GitLab/CI (and what doesn't)

Neither test tier *requires* CI **to run** — you can run both locally. The
distinction below is about what a check *depends on*, not where it executes. (The
offline tier does ALSO run automatically as the CI merge gate — see the "In CI"
note under [Offline tests](#offline-tests-no-cluster) — but that gate just runs
the same local commands; it is not a precondition for running them.)

| Concern | Involves GitLab/CI? | Offline / no-CI alternative |
|---|---|---|
| **Offline tests** | Runs locally AND as the CI merge gate | Run the per-root commands locally — identical to what CI runs |
| **Live / acceptance tests** | No | Local `.env` + ephemeral cluster |
| **Project-onboarding MR flow** (`onboard_project.py` *without* `--no-mr`) | Yes — opens a real GitLab merge request | Use `--no-mr` to allocate + append locally and open **no** MR |
| **Terraform state backend** | Yes — GitLab-managed HTTP state (`terraform init` with `-backend-config`) | Use `terraform init -backend=false` for offline fmt/validate/plan |

So: you can use the platform and run **all** tests without CI — pass `--no-mr` to
the onboarding script and use `-backend=false` (or local state) for Terraform work
that does not need the shared remote state.

```mermaid
---
config:
  layout: elk
---
graph TD
    subgraph tests["Test tiers — no CI required"]
        Offline["Offline tier<br/>venv only"]
        Live["Live / acceptance tier<br/>ephemeral cluster + local .env"]
    end
    subgraph ops["GitLab/CI operational workflows (not test tiers)"]
        MR["Onboarding MR flow<br/>onboard_project.py (no --no-mr)"]
        State["Terraform state backend<br/>GitLab-managed HTTP state"]
    end
    Live -.->|"CI is just one place<br/>to inject the same env vars"| CIrun["CI (optional)"]
    MR -->|"opens"| CIrun
    State -->|"init -backend-config"| CIrun
    Live -->|"--no-mr / -backend=false<br/>keep everything local"| Local["Local, no CI"]
```

---

## SDN VLAN reachability (before any live Ansible/test step against a served VLAN)

A Proxmox SDN **VLAN zone is Layer-2 only** — it tags traffic onto the bridge and
isolates segments, but **nothing on the host answers at the subnet's advertised
gateway** (`10.0.<vlan_id>.1`). The `gateway = "10.0.20.1"` set on the SDN subnet
is inert metadata handed to guests. So an **off-VLAN control host** (a developer
workstation, *not* the Proxmox node itself) has **no route** to a served VLAN's
guests, and any `ansible ... -m ping` / `ssh` against them **times out** — a
missing network *path*, not a credential or provisioning defect. This is exactly
the connect-timeout that motivated
[ADR-0004](../.kiro/decisions/0004-ansible-control-node-placement-and-sdn-reachability.md).

Reaching a served VLAN off-host is a two-part prerequisite. **Both** parts must be
satisfied before the live SVC-07 steps
([Provision-then-test walkthrough](#provision-then-test-the-whole-path-in-order),
steps 3–7) will connect instead of timing out:

### (a) The Proxmox host must route + firewall the VLAN — the host-gateway half

A served VLAN needs its **host gateway configured before it is reachable
off-host.** The Proxmox host must hold the gateway address `10.0.<vlan_id>.1/24`
on the SDN VNet bridge `p<vlan_id>` (the interface the guests attach to — not a
`vmbr0.<vlan>` sub-interface; see the ADR-0004 addendum), with
`net.ipv4.ip_forward=1`, a scoped `pve-firewall` ALLOW rule (dev/admin source →
the VLAN on tcp/22, and 80/443 for services), and a scoped egress masquerade (so
guests reach the internet for `apt`/Docker pulls) — while the isolation DENY rules
(→ management VLAN 10; cross-project VLAN→VLAN) stay in force. This is **host-level config OUTSIDE the
Terraform-managed SDN** — the deliberate L2 (SDN) / L3 (host) seam — converged by
the `sdn_gateway` Ansible role from the `status: active` desired-state view of
`projects.yaml`.

> **If you run Ansible directly on the Proxmox node**, it reaches `10.0.<vlan_id>.x`
> natively over the bridge and **neither the host gateway nor the developer static
> route below is needed** (ADR-0004 Option A). The two parts here apply only to an
> **off-VLAN** control host.

Offline preflight — confirm the gateway playbook and static host inventory are sane
without touching any cluster (structural syntax check + host-group resolution):

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook --syntax-check \
  -i ansible/inventory/proxmox-hosts.yml \
  ansible/playbooks/sdn-gateway.yml
~/venv/devinfra/bin/ansible-playbook --list-hosts \
  -i ansible/inventory/proxmox-hosts.yml \
  ansible/playbooks/sdn-gateway.yml
```

Converge the host gateway + firewall for the served VLANs (`requires-infra` — it
mutates real host networking and `pve-firewall` on the live Proxmox node). The
active/decommissioned VLAN sets come from the desired-state JSON emitter (one
reader of truth over `projects.yaml`).

**Before you run this, replace the two example values in the command below with
your own — the command as written will not work as-is:**

- **`sdn_gateway_admin_source_cidr=192.0.2.0/24`** — set this to **the network your
  own computer is on**, written in CIDR form. This is the network that will be
  allowed to reach the served VLAN. For example, if your workstation's IP is
  `192.168.1.42`, your network is almost certainly `192.168.1.0/24`, so you would
  pass `sdn_gateway_admin_source_cidr=192.168.1.0/24`. (`192.0.2.0/24` is only a
  documentation example and reaches nothing.)
- **`ansible_host=198.51.100.10`** — set this to **the real LAN IP address of the
  Proxmox host** (the throwaway cluster's node) that Ansible should SSH into. The committed inventory
  (`ansible/inventory/proxmox-hosts.yml`) ships with the placeholder `<proxmox-lan-ip>`
  on purpose (no real IPs are committed to the repo), and Ansible cannot connect to
  a literal `<proxmox-lan-ip>` — it fails immediately with `hostname contains invalid
  characters`. Overriding `ansible_host` here supplies the real IP without editing
  (or committing) the inventory file. For example, if the node is at `10.1.1.5`, pass
  `ansible_host=10.1.1.5`.

**SSH key first (one time).** Ansible logs into the Proxmox host as `root` over SSH
using **key-based** auth, not a password. If your public key is not yet on the host,
this run fails with `Permission denied (publickey,password)`. Install it once with
`ssh-copy-id root@<real-proxmox-lan-ip>` (you will be asked for the host's `root`
password this one time). The ordered walkthrough's
[Step 1](#step-1--configure-the-host-gateway--firewall-for-vlan-20) has the full
copy-and-verify commands.

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/python \
  infra/platform-foundation/scripts/registry_status.py \
  --json --ansible-vars --out /tmp/vlan-status.json
~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/proxmox-hosts.yml \
  ansible/playbooks/sdn-gateway.yml \
  --extra-vars "@/tmp/vlan-status.json" \
  --extra-vars "sdn_gateway_admin_source_cidr=192.0.2.0/24" \
  --extra-vars "ansible_host=198.51.100.10"
```

### (b) The developer adds one static route — the client-side half
**Usually you do not add it by hand.** `apply --install-missing` (and `workstation_network.py apply --cluster-env <file>`) adds the
platform's one route `10.<N>.0.0/16` itself: through NetworkManager when it manages the interface toward the Proxmox host and allows
`settings.modify.system` and `network-control` without a password (persistent, no sudo), else through the root-owned workstation
helper after the one-time setup (`sudo python3 scripts/installer/workstation_setup.py install`; not persistent), else it stops once
with that setup command. `workstation_network.py undo --cluster-env <file>` removes it by the same path. The manual steps below
remain for a workstation without either.

This is the **single client-side step**, and it lives **entirely on the
developer's own machine**: it requires **no** change to any shared router, switch,
or firewall appliance, and **no** VLAN-capable LAN gear. Add a static route so the
workstation's traffic to the VLAN subnet is sent via the Proxmox host's LAN IP
(`requires-infra` — it changes real routing and needs the host gateway from part
(a) to already exist). Substitute the placeholders — never a real host IP:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
sudo ip route add 10.0.<vlan_id>.0/24 via <proxmox-lan-ip>
```

**Prefer one `/24` per VLAN over a single `10.0.0.0/16` route.** A VPN or other
network that also routes part of `10.0.0.0/16` (a common private range) at a better
metric silently takes over a `/16` platform route, and every guest becomes unreachable.
A `/24` per VLAN always wins over such a `/16` by prefix length. Every service installer
now checks this in its preflight (`scripts/installer/route_check.py`, WS-C64) and stops
before changing anything, naming the interface that took the traffic. Check it by hand:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/python scripts/installer/route_check.py --env-file cluster.env --vlan 20
```

Then confirm the control host can now reach a served-VLAN guest over SSH before
running any playbook (`requires-infra` — needs the live guest, the host gateway,
and the route above). A clean exit means the path is up; a timeout means part (a)
or the route is still missing:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
ssh -o ConnectTimeout=5 root@10.0.<vlan_id>.10 true
```

**Make the route persistent (Debian/Ubuntu workstation).** The `ip route add`
above is lost on reboot. Which mechanism to use depends on what manages your LAN
interface — check once:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
systemctl is-active NetworkManager
```

**If that prints `active` (the usual case on a Debian/Ubuntu desktop or laptop),
use NetworkManager.** Add the route to the active connection — one command, no
files. Find the connection name with `nmcli connection show` (e.g. the default
wired connection is often `"Wired connection 1"`):

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
nmcli connection modify "Wired connection 1" \
  +ipv4.routes "10.0.<vlan_id>.0/24 <proxmox-lan-ip>"
nmcli connection up "Wired connection 1"
```

That persists across reboots and re-applies whenever the connection comes up. To
remove it later, use `-ipv4.routes "10.0.<vlan_id>.0/24 <proxmox-lan-ip>"` (note
the leading `-`).

**Only if NetworkManager is NOT active (an `ifupdown`-managed host)** — persist it
with an `up`/`down` hook under that interface's `iface` stanza. Find the interface
(the device after `dev` in `ip route show default`), then create the drop-in
(making the directory first, since a minimal host may not have it). Replace
`<iface>` and `<proxmox-lan-ip>`:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
sudo mkdir -p /etc/network/interfaces.d
sudo tee /etc/network/interfaces.d/sdn-route-<vlan_id>.cfg >/dev/null <<'EOF'
iface <iface> inet manual
    up   ip route add 10.0.<vlan_id>.0/24 via <proxmox-lan-ip>
    down ip route del 10.0.<vlan_id>.0/24 via <proxmox-lan-ip>
EOF
```

(The `up`/`down` lines must sit under an `iface <iface>` stanza — a file with bare
`up ...` lines and no `iface` stanza never fires. And `/etc/network/interfaces.d/`
only takes effect if `ifupdown` manages the interface, which is why the
NetworkManager path above is preferred on a workstation.)

Either way, without persistence the route is lost on reboot and part (b) must be
re-run.

> **Degraded-mode symptoms.** If the **host gateway** (part a) is not configured,
> an off-VLAN host cannot reach the VLAN and the failure is a **connect timeout**
> (no path). If the **static route** (part b) is missing, the control host cannot
> reach the VLAN **even after** the host gateway exists — the cause is the missing
> client-side route, not a host-side failure. If a project's row was flipped to
> `decommissioned` but the `sdn_gateway` role has **not yet been re-run**, that
> VLAN's gateway + firewall opening **persist until the next converge** — the
> decommission is only fully effected once the role runs.

### (c) One-time SSH client config — pin the right key for the platform hosts
**Apply writes this block itself** (`apply --install-missing`, or `workstation_network.py apply`), on every route path, before any
`Host *` block, with one backup of the previous file; a manual block with the same `Host 10.<N>.*` pattern is replaced in place and
reported in the result (`workstation.ssh_pin.replaced_manual_block`). The text below explains what it contains.

Both you (interactive `ssh`) and Ansible connect to the Proxmox host and to the
VMs/LXCs over SSH. If your SSH agent holds several keys, SSH offers them one at a
time and a guest's `sshd` (default `MaxAuthTries 6`) **disconnects before it
reaches the authorized key** — the symptom is
`Received disconnect ... Too many authentication failures`, even though the
correct key is loaded. The fix is `IdentitiesOnly yes` plus the one identity that
is actually authorized on the platform hosts, set once in `~/.ssh/config`.

Because the platform's addressing is known upfront — every VLAN's guests live in
`10.0.<vlan_id>.0/24` (NET-00), so the whole guest space is `10.0.0.0/16` — a
**single wildcard block** covers VLAN 20 shared services *and* every future
project VLAN (100+); no per-IP or per-VLAN entries are ever needed. Add one block
for the guests and one for the Proxmox host (over the LAN). Replace the
placeholders with your own identity file and the real Proxmox LAN IP:

<!-- doctest: display-only -->
```
# ~/.ssh/config — platform SSH access (developer workstation)

# All SDN guests (VLAN 20 shared services + every project VLAN 100+):
# 10.0.<vlan>.0/24 per NET-00, so 10.0.0.0/16 covers them all in one block.
Host 10.0.*
    User root
    IdentitiesOnly yes
    IdentityFile ~/.ssh/git.xenopz.com_id_ed25519

# The Proxmox host itself (reached over the LAN, not via 10.0.*):
Host <proxmox-lan-ip> <node>
    User root
    IdentitiesOnly yes
    IdentityFile ~/.ssh/git.xenopz.com_id_ed25519
```

Notes:

- **`IdentitiesOnly yes` is the actual fix** — it stops SSH from cycling every
  agent key and on-disk default identity (which is what trips `MaxAuthTries`). The
  `IdentityFile` selects the authorized key; the agent still supplies the private
  half, so only the **public** key file needs to exist at that path. Use whichever
  identity is injected into the guests' `root` account (the same key the Proxmox
  `user_account.keys` / cloud-init mechanism installed).
- **Scope caveat.** `Host 10.0.*` is deliberately broad. If this workstation also
  SSHes to unrelated `10.0.x.x` hosts, that block would force this identity for
  them too. At homelab/office scale that is usually fine; if not, narrow the
  pattern (e.g. `Host 10.0.20.* 10.0.10?.*`) to just the platform's VLANs.
- This block also makes the plain `ssh root@10.0.<vlan>.10` reachability check in
  part (b) — and every `ansible-playbook` run against the generated inventory —
  use the right key automatically, with no `-o IdentitiesOnly=...` on the command
  line and no per-host `ansible_ssh_*` overrides.

**Onward:** for the full SVC-07 provision-then-test path that consumes this
reachability (provisioning the LXCs, installing Docker, bringing up OpenBao, and
running the live tests), follow the
[SVC-07 install runbook](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md).

### Gateway operator walkthrough — configure → reach → decommission-teardown → reboot-persistence

Parts (a) and (b) above give the *individual* commands; this is the **ordered,
end-to-end operator walkthrough** that ties them into one provision-then-test flow
and proves the two behaviours the design's
[Testing Strategy §5](../.kiro/specs/sdn-vlan-gateway-reachability/design.md)
calls for on a live throwaway node: (1) the connect-timeout that motivated
[ADR-0004](../.kiro/decisions/0004-ansible-control-node-placement-and-sdn-reachability.md)
is closed — both OpenBao LXCs (`10.0.20.10` / `10.0.20.11`) answer `-m ping` — and
(2) a `status: active → decommissioned` flip, on the next converge, *removes* that
VLAN's gateway + firewall opening (Req 6.3, FD.4), with the gateway address on the
SDN VNet bridge `p<vlan>` surviving a networking reload (Req 1.1 persistence).

Every mutating command here is **`requires-infra`**: it runs against the live
Proxmox node and the live VLAN-20 guests, and is **operator-run only** — do not run
it in an environment without the throwaway cluster's node and its credentials. The
`requires-infra` doctest tier is deselected by default and **skips cleanly when the
infra/creds are absent** (the same clean-skip contract as the rest of this file's
live tier); the offline preflight below is the only part that runs everywhere.

> **Project VLANs whose network slice is not applied yet (WS-C26).** `platform-bootstrap.yml` serves every
> registry-active project VLAN by default. For a VLAN whose bridge `p<vlan>` does not exist yet it now **skips it with a
> warning** (printed in the run output, naming the VLAN and the remedy: apply the project's network-slice root, then re-run)
> and still configures the shared VLAN 20. Running `sdn-gateway.yml` yourself for a project VLAN keeps the strict behavior:
> it **fails closed** and writes nothing for that VLAN. Set `sdn_gateway_skip_unrealized_project_vlans=true|false` to choose.

> **Off-VLAN control host assumed.** This whole walkthrough is for the case ADR-0004
> calls Option B — an off-VLAN control host (a developer workstation). If you run
> Ansible **directly on the Proxmox node** (Option A), it reaches `10.0.20.x`
> natively; the CONFIGURE step still applies (the host must still own the gateway
> for *other* off-VLAN hosts and for the firewall isolation floor), but the
> developer static route and the off-host reachability re-check are unnecessary.

> **Throwaway / non-shared cluster only for the decommission step.** The
> decommission-teardown check (step 3) flips a **scratch** project row and mutates
> real host networking + `pve-firewall`; run it only against an ephemeral or
> non-shared throwaway cluster, never a cluster whose VLANs other people depend on.

#### Step 0 — offline preflight (runs everywhere)

Confirm the gateway playbook and static host inventory are structurally sane and
the `proxmox` host group resolves, without touching any cluster. This is the same
offline preflight from part (a) above — run it first so a typo fails fast before
any live step:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible-playbook --syntax-check \
  -i ansible/inventory/proxmox-hosts.yml \
  ansible/playbooks/sdn-gateway.yml
~/venv/devinfra/bin/ansible-playbook --list-hosts \
  -i ansible/inventory/proxmox-hosts.yml \
  ansible/playbooks/sdn-gateway.yml
```

#### Step 1 — CONFIGURE the host gateway + firewall for VLAN 20

Converge the Proxmox host to own the VLAN-20 gateway — the address `10.0.20.1/24`
on the **SDN VNet bridge `p20`** (the interface the guests attach to; a `vmbr0.20`
sub-interface would be the wrong L2 segment — see the ADR-0004 addendum) — plus
`net.ipv4.ip_forward=1` and the scoped `pve-firewall` ALLOW rule, driven by the
desired-state JSON emitter (the one reader of truth over `projects.yaml`). This is
the same converge command as part (a) above.

The converge **also enables scoped guest egress**: a masquerade (SNAT) rule so the
VLAN's guests can reach the internet (needed for `apt` / Docker image pulls). It is
deliberately scoped to internet-bound traffic only (`! -d 10.0.0.0/16`), so
inter-VLAN and guest→LAN-internal flows are **not** NAT'd and the isolation model is
preserved (toggle: `sdn_gateway_enable_egress_nat`, default on — see the ADR-0004
egress addendum). Without it, guests reach the host gateway but have no route back
from the internet and `apt` fails.

**Replace the two example values before running** (see the fuller explanation in
part (a)): set **`sdn_gateway_admin_source_cidr`** to the CIDR of **your own
computer's network** (e.g. `192.168.1.0/24`) so that network is allowed to reach the
VLAN, and set **`ansible_host`** to the **real LAN IP of the Proxmox host** so Ansible
can SSH in. Leaving `ansible_host` as the inventory's `<proxmox-lan-ip>` placeholder
makes the run fail immediately with `hostname contains invalid characters`; the
`192.0.2.0/24` / `198.51.100.10` values shown are documentation examples only.

**One-time SSH-key setup (do this first, before the very first converge).** Ansible
logs into the Proxmox host over SSH as `root` (the `ansible_user` in the inventory)
using **key-based** auth — it does not prompt for a password. If your public key is
not yet installed in the host's `root` authorized-keys, the run fails with a
`Permission denied (publickey,password)` / authentication error. Copy your key to the
host once (you will be prompted for the host's `root` password this one time), using
the **same real Proxmox LAN IP** you pass as `ansible_host`:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
ssh-copy-id root@198.51.100.10
```

Then confirm key-based login works without a password prompt before running Ansible:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
ssh -o BatchMode=yes root@198.51.100.10 true && echo "key auth OK"
```

`ssh-copy-id` is idempotent — re-running it will not add a duplicate key — so it is
safe to run again if you are unsure. If your workstation has no SSH key yet, create
one first with `ssh-keygen -t ed25519`. (Replace `198.51.100.10` with your node's
real LAN IP — it is a documentation example.)

Now converge:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/python \
  infra/platform-foundation/scripts/registry_status.py \
  --json --ansible-vars --out /tmp/vlan-status.json
~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/proxmox-hosts.yml \
  ansible/playbooks/sdn-gateway.yml \
  --extra-vars "@/tmp/vlan-status.json" \
  --extra-vars "sdn_gateway_admin_source_cidr=192.0.2.0/24" \
  --extra-vars "ansible_host=198.51.100.10"
```

Confirm the host now owns the gateway address on the SDN VNet bridge, its persistent
stanza, and the egress masquerade (a converged first run adds `10.0.20.1/24` to `p20`
and writes the `/etc/network/interfaces.d/` file the role manages). On the Proxmox
node:

<!-- doctest: requires-infra -->
```bash
ip -brief addr show p20
ls -l /etc/network/interfaces.d/sdn-gw-20.cfg
sudo iptables -t nat -S POSTROUTING | grep '10.0.20.0/24'
```

`p20` should show `10.0.20.1/24`; the `sdn-gw-20.cfg` stanza should exist (its
`post-up` hook is what makes the address **survive a reboot** — a bare `ip addr add`
would not, and the same hook re-adds the masquerade); and the `iptables` line should
show `-s 10.0.20.0/24 ! -d 10.0.0.0/16 -o vmbr0 -j MASQUERADE`. The reboot-persistence
spot check in step 4 re-verifies the address.

**Idempotency:** re-run the same `ansible-playbook … sdn-gateway.yml` command once
more and confirm the play reports **`changed=0`** in the recap — a converged host
must not churn the gateway address, the firewall rule, or the masquerade
(Req 1.5, 6.5).

#### Step 2 — REACH: add the developer static route, then ping both LXCs

Add the client-side static route (part (b) above) so the workstation's VLAN-20
traffic is sent via the Proxmox host's LAN IP — placeholders only, never a real host
IP:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
sudo ip route add 10.0.20.0/24 via <proxmox-lan-ip>
```

Now re-run the SVC-07 generated-inventory ping and assert **both** OpenBao LXCs
answer — this is the exact `-m ping` that returned an SSH **connect timeout** before
the gateway existed, and a clean `SUCCESS`/`pong` from both `10.0.20.10` and
`10.0.20.11` is the closure of the ADR-0004 timeout (and unblocks
`terraform-ansible-handoff` Task 13). The generated inventory is produced by the
SVC-07 provisioning steps (see the
[SVC-07 install runbook](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md#1b-install-docker--compose-on-the-two-lxcs-the-common-role)):

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
~/venv/devinfra/bin/ansible -i ansible/inventory/svc-07-secrets-manager.generated.yml \
  all -m ping
```

Expect a `SUCCESS => { ... "ping": "pong" }` line for **both** hosts. A `UNREACHABLE`
/ connect-timeout for either host means the host gateway (step 1) or the static route
above is still missing — see the degraded-mode symptoms note in part (b).

#### Step 3 — DECOMMISSION-TEARDOWN: flip a scratch row, re-converge, assert removal

Prove the teardown direction. Onboard a **scratch** project so it gets a real project
VLAN, then flip its row to `status: decommissioned` and re-converge — the role must
*remove* that VLAN's gateway address, ALLOW rule, and egress masquerade (Req 6.3, 6.4, FD.4). Use a scratch
registry copy so the committed `projects.yaml` is never mutated (mirrors the dry-run
convention in [Project onboarding](#project-onboarding-dry-run-vs-real) below):

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
cp infra/platform-foundation/projects.yaml /tmp/projects.scratch.yaml
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/python \
  infra/platform-foundation/scripts/onboard_project.py \
  --slug scratch-teardown --registry /tmp/projects.scratch.yaml --no-mr
```

Note the VLAN it allocated (call it `<scratch-vlan>`). Serve it as an opted-in active
project VLAN and converge once so the gateway + ALLOW rule for `<scratch-vlan>` exist:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/python \
  infra/platform-foundation/scripts/registry_status.py \
  --registry /tmp/projects.scratch.yaml --json --ansible-vars --out /tmp/vlan-status.json
~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/proxmox-hosts.yml \
  ansible/playbooks/sdn-gateway.yml \
  --extra-vars "@/tmp/vlan-status.json" \
  --extra-vars "sdn_gateway_admin_source_cidr=192.0.2.0/24" \
  --extra-vars "ansible_host=198.51.100.10" \
  --extra-vars "sdn_gateway_served_project_vlan_ids=[<scratch-vlan>]"
```

Now flip that scratch row to `status: decommissioned` (a `status`-field edit on the
scratch registry — the row is retained, never removed, so the VLAN ID stays retired
per the append-only rule), re-emit the status, and re-converge. Because the row is no
longer `active`, the emitter puts `<scratch-vlan>` in `decommissioned_vlan_ids`, and
`tasks/teardown.yml` runs `state: absent` for that VLAN:

<!-- doctest: requires-infra -->
<!-- cwd: . -->
```bash
# Edit /tmp/projects.scratch.yaml: set the scratch-teardown row's
#   status: active  ->  status: decommissioned
# (retain the row; do not delete it — the ID stays retired).
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/python \
  infra/platform-foundation/scripts/registry_status.py \
  --registry /tmp/projects.scratch.yaml --json --ansible-vars --out /tmp/vlan-status.json
~/venv/devinfra/bin/ansible-playbook \
  -i ansible/inventory/proxmox-hosts.yml \
  ansible/playbooks/sdn-gateway.yml \
  --extra-vars "@/tmp/vlan-status.json" \
  --extra-vars "sdn_gateway_admin_source_cidr=192.0.2.0/24" \
  --extra-vars "ansible_host=198.51.100.10" \
  --extra-vars "sdn_gateway_served_project_vlan_ids=[<scratch-vlan>]"
```

Assert the gateway address, its stanza, the ALLOW rule, and the egress masquerade for
`<scratch-vlan>` are **gone**, so the retired project retains no live routed gateway,
firewall opening, or egress (Req 6.3, SEC.3). Note the SDN VNet bridge
`p<scratch-vlan>` itself is **not** removed (the SDN owns it, and the guests use it) —
teardown removes only *our* gateway address from it. Run **on the Proxmox node as
root** (prefix `sudo` if not root):

<!-- doctest: requires-infra -->
```bash
ip -o -4 addr show dev p<scratch-vlan> | grep -c '10.0.<scratch-vlan>.1/24'   # want 0
test ! -e /etc/network/interfaces.d/sdn-gw-<scratch-vlan>.cfg && echo "stanza gone (expected)"
iptables -t nat -S POSTROUTING | grep -c '10.0.<scratch-vlan>.0/24'           # want 0
pvesh get /cluster/firewall/rules --output-format json \
  | grep -c "sdn_gateway: ALLOW admin -> VLAN <scratch-vlan> (managed)"       # want 0
```

The gateway-address `grep -c` should print `0` (the `.1` is no longer on
`p<scratch-vlan>`), the stanza file should be absent, and both the masquerade and the
ALLOW-rule `grep -c` should print `0`. Confirm the VLAN is now **unreachable**
off-host (a connect timeout, not a refused connection — the path itself is gone),
then re-run the teardown converge once more and confirm the recap is **`changed=0`**
(idempotent teardown, Req 6.5). Discard the scratch registry when done; the committed
`projects.yaml` was never touched.

> **Decommission lag (FD.4):** flipping the row to `decommissioned` does **not**
> tear anything down until the role is re-run — the gateway + opening persist until
> the next converge. That is the expected, documented lag; the re-converge above is
> what actually effects the teardown.

#### Step 4 — REBOOT-PERSISTENCE spot check

Confirm the VLAN-20 gateway configured in step 1 survives a networking reload — the
design requires a *persistent* mechanism (the `/etc/network/interfaces.d/` stanza's
`post-up` hook) precisely so reachability survives a node reboot; a bare
`ip addr add` would not. Run these **on the Proxmox node as root** (prefix with
`sudo` if you are not root).

To make this a *real* persistence test, first **remove** the live gateway address,
then reload — otherwise `ifreload` just reconciles an address that never left and
proves nothing. The `post-up` hook in the stanza must re-add it:

<!-- doctest: requires-infra -->
```bash
ip addr del 10.0.20.1/24 dev p20        # drop it so the reload has to re-add it
ip -brief addr show p20                 # confirm .1 is now GONE
ifreload -a                             # applies the persistent stanza's post-up hook
ip -brief addr show p20                 # .1 must be BACK
iptables -t nat -S POSTROUTING | grep '10.0.20.0/24'   # masquerade re-added too
```

After `ifreload -a`, `p20` must show `10.0.20.1/24` again and the masquerade line
must reappear — both re-materialised from the persistent stanza's `post-up` hook,
not from any transient in-memory state. (If `p20` already showed `10.0.20.1/24`
*before* the `ip addr del`, that is just the still-live address from step 1 — the
`del` + `ifreload` cycle above is what actually exercises persistence.)

If you can afford a full node reboot on the throwaway cluster, reboot and re-run
`ip -brief addr show p20` and the step-2 `-m ping` to confirm end-to-end
reachability comes back with no manual re-configuration.

---

## Project onboarding (dry-run vs real)

### Dry run — see the VLAN a slug *would* get, change nothing real

This copies the registry to a scratch file and runs the onboarding script against
the copy with `--no-mr`, so the committed `projects.yaml` is untouched and no
merge request is opened:

<!-- doctest: offline -->
<!-- cwd: . -->
```bash
cp infra/platform-foundation/projects.yaml /tmp/projects.scratch.yaml
PYTHONPATH=infra/platform-foundation/scripts \
  ~/venv/devinfra/bin/python \
  infra/platform-foundation/scripts/onboard_project.py \
  --slug my-project \
  --registry /tmp/projects.scratch.yaml \
  --no-mr
```

Exact output (VLAN `<N>` and date depend on the current registry — see below):

<!-- doctest: display-only -->
```text
  (--no-mr) skipped opening a merge request for 'my-project'.
INFO: ALLOCATION: slug 'my-project' -> VLAN <N> (onboarding_date <YYYY-MM-DD>); registry updated; no merge request was opened.
Onboarded 'my-project': VLAN <N>, onboarding_date <YYYY-MM-DD>. Registry updated; no merge request was opened.
```

(The first and third lines are on **stdout**; the `INFO: ALLOCATION:` line is the
decision-trail entry on **stderr**.)

### Why `<N>` is 103 today, not 100

The allocated VLAN is **`max(existing vlan_ids, default 99) + 1`** — it is **not
always 100**. The committed `infra/platform-foundation/projects.yaml` currently
registers:

| slug | vlan_id |
|---|---|
| `acmefleet` | 100 |
| `acmevideo` | 101 |
| `acme-sensors` | 102 |

so a dry-run **today** allocates **VLAN 103** (`max(100, 101, 102) + 1`). The
"first project gets VLAN 100" worked examples elsewhere describe an **empty**
registry (`max(default 99) + 1 = 100`), not the current one. **The number you see
depends on the current registry contents.**

> **From v0.19.0:** `consumer_apply.py register` opens the merge request itself, with the derived host-index rows and the `_TEMPLATE/` copy, and the scheduled `registry:merge` job merges it when the gate's rules hold ([registration](CONSUMER-APPLY-REFERENCE.md#registration)). The dry run below is unchanged.

### `--no-mr` vs a real onboarding, and scratch vs real registry

- **`--no-mr`** allocates + appends locally and opens **no** merge request. A real
  onboarding drops `--no-mr` so the script opens the reviewable GitLab MR.
- **`--registry /tmp/projects.scratch.yaml`** points the script at a throwaway
  copy, so the committed registry is untouched. Note: `--no-mr` used **without**
  `--registry` pointed at a scratch copy would append to the **real**
  `projects.yaml` — the dry run above uses the scratch copy precisely to avoid
  that.

---

## Consumer manifest, handoff and apply tests

> **From v0.19.0.** The layers below are implemented and their tests pass offline in CI. The lock tests are in `test_consumer_apply_launcher.py`,
> the result tests in the launcher, register and resources test files, and the `plan`/`status` reader and read-only tests in `test_consumer_plan_contract.py`.
> The older consumer tests (`tests/installer/test_consumer_manifest.py`, `test_consumer_manifest_properties.py`, `test_consumer_expose_route_wiring.py`,
> `test_consumer_handoff_org_id.py`, `test_consumer_clean_slate_workload.py`, `test_consumer_preflight_zitadel_probe_retry.py`) still run unchanged (the
> shared-symbol rule). A failure there is a changed expectation to list in the spec's `tasks.md`, never a silent edit.

The authoritative plans are the three `test-matrix.md` files and the end-to-end scenario. This page only says where each layer runs.
Every row below is **offline** (no cluster, no network, no secret) and blocks merge, except the last two.

| Layer | What it proves | Files under `tests/installer/` |
|---|---|---|
| Unit and property tests of the validator | One positive and one negative case per cross-field rule and error code. Hypothesis: schema-built manifests validate, a single-field mutation gives exactly the expected code, injection strings (`{{ 7*7 }}`, `$(id)`, `../x`) are rejected in every string field, derivation is injective, output is deterministic. | `test_consumer_manifest_v2_rules.py`, `test_consumer_manifest_v2_properties.py`, `test_consumer_substitution.py`, `test_consumer_derivation_names.py` |
| JSON Schema conformance | The schemas are valid draft 2020-12, use no forbidden keyword, every keyword maps to a stable code, every produced code is in the catalogue and every catalogued code is produced, a baseline blocks removal or rename. Handoff fixtures validate, and a value-bearing key or an inconsistent status is rejected. | `test_consumer_manifest_schema.py`, `test_consumer_manifest_code_catalogue.py`, `test_consumer_handoff_schema.py` |
| Parity | Each derivation and each schema default equals the role default it mirrors. The slug accepts and rejects the same set in the three modules. The reserved hosts equal the hosts the handoff reports. | `test_consumer_derivation_parity.py`, `test_consumer_handoff_parity.py` |
| Golden examples | Every valid example in [`docs/examples/consumer-manifests/`](examples/consumer-manifests/README.md) validates, every invalid one fails with exactly the codes and paths in its `.errors.yml`, and the builder reproduces each `.handoff.yml` from facts. | `test_consumer_manifest_examples.py`, `test_consumer_handoff_build.py`, `test_consumer_handoff_example.py` |
| Negative and security | Reserved names, cross-project uniqueness, quotas, environment-gated flags, a missing or invalid policy fails closed, no secret value anywhere in the handoff (sentinel values placed in every role-facing fact), no token on argv. | `test_consumer_policy.py`, `test_consumer_handoff_secret_free.py`, `test_consumer_apply_no_token_on_argv.py` |
| CLI, output and compatibility | Exit codes 0 to 3 of the validator and 0 to 10 of apply, JSON-only stdout, byte-identical output on two runs, `acmefleet` stays valid as v1 and v2, preflight calls the CLI. | `test_consumer_manifest_cli.py`, `test_consumer_manifest_compat.py`, `test_consumer_apply_launcher.py` |
| Idempotent re-run, locking, plan and status | A second apply changes nothing and leaves the handoff unchanged. The lock uses a real `flock`: the same slug exits at once, a different slug waits, a killed holder leaves no stale lock. `plan` and `status` write nothing. | `test_consumer_plan_contract.py`, `test_consumer_handoff_write.py` |
| Dependencies and degraded mode | The closure is complete before any mutation, reports every missing service in install order with the exact command, never reports an internal dependency, and distinguishes "not installed" (exit 4) from "installed and silent" (exit 8) for each probe. | `test_consumer_closure.py`, `test_consumer_preflight_closure_wiring.py` |
| Runtime wiring and teardown parity | The apply entry point, the ready guest and `expose` at apply are wired to the real roles, the route has one writer, and the consumer clean-slate removes every resource class that apply creates. | `test_runtime_wiring_contract.py` (extended), `test_consumer_bootstrap_apply_wiring.py`, `test_consumer_expose_apply.py`, `test_consumer_ready_guest.py`, `test_apply_teardown_parity.py` |
| Registration gate | Each rule of the auto-merge gate rejects its failing case, including a changed `.tf` byte, against a fake GitLab. | `test_consumer_register.py`, `test_consumer_registry_gate.py` |
| Documentation | The manifest reference matches the schema, the AI guide has the sections the end-to-end scenario needs, every embedded example validates, its error-code table equals the result schema enum, and its reader snippet passes the reader contract. The handoff and apply references match their schemas and tables. | `test_consumer_manifest_reference_matches_schema.py`, `test_consumer_ai_guide.py`, `test_consumer_handoff_reader_contract.py` |
| **Live acceptance per block** (`requires-infra`) | A real apply on a throwaway cluster for each block and operation, the registration gate on a throwaway GitLab project, the refresh round trip. Not a merge gate. | status per row: `manifest-apply-entrypoint/validation.md` section 6 and `consumer-handoff-artifact/validation.md` section 7 (the matrices' "Live rows" |
| **End-to-end AI scenario** (`requires-infra`, needs a model) | A generative-AI agent given only the AI guide and the manifest schema writes a manifest, validates, applies, reads the handoff, deploys a supplied sample app, and the app reaches its database, signs a user in, writes to a bucket and answers on its exposed URL. Attempt budget, pass criteria and measurements are fixed in the scenario. | [`e2e-ai-scenario.md`](../.kiro/specs/manifest-apply-entrypoint/e2e-ai-scenario.md) |

Run a layer with the project virtualenv, one test root at a time:

<!-- doctest: display-only -->
```bash
~/venv/devinfra/bin/python -m pytest tests/installer/test_consumer_manifest_v2_rules.py tests/installer/test_consumer_manifest_cli.py
```

**Documentation checks that run today** (offline): the [handoff reference](CONSUMER-HANDOFF-REFERENCE.md#checking-this-page) checks its field tables and the example handoffs against the reviewed draft schema, and the
[examples README](examples/consumer-manifests/README.md#check-the-expected-handoffs) validates every `*.handoff.yml`.

**Live rows and authorization.** A live run follows the Agent Live-Test Authorization rules in
[`testing-strategy.md`](../.kiro/steering/testing-strategy.md): the cluster must be listed in `scripts/installer/throwaway-clusters.yml` and armed by a human, the parameters come only from `.env.throwaway`, and it never runs in CI,
acceptance or production. A live row is `requires_infra`, deselected by default by `pytest.ini`, and linked to a tracked backlog entry as `spec-lifecycle.md` requires. One open point remains: how to induce an
"installed but silent" service without a hand-driven state change. The registration-gate test ran on a throwaway GitLab project that the operator authorized for it (AT-LV-08).

---

## Where to go deeper

| Document | What it covers |
|---|---|
| [root `README.md`](./README.md) | Quick start, prerequisites, the network topology, and the onboarding flow. |
| [Deploy every implemented service from scratch](#deploy-every-implemented-service-from-scratch-all-services-walkthrough) | The dependency-ordered all-services bring-up (platform-foundation → SVC-07 → SVC-09 → SVC-06 → SVC-17/18) from an empty throwaway cluster, with per-service health gates and reverse-order teardown. |
| [`infra/platform-foundation/README.md`](../infra/platform-foundation/README.md) | The shared foundation root: Terraform workflow, offline vs. requires-infra tiers, and the full onboarding sequence. |
| [`infra/projects/_TEMPLATE/README.md`](../infra/projects/_TEMPLATE/README.md) | The per-project Terraform root template. |
| [SVC-07 install runbook](../infra/projects/svc-07-secrets-manager/INSTALL-RUNBOOK.md) | The reference provision-then-test walkthrough (OpenBao primary + Transit unsealer), consumed by the SVC-07 live-test steps above. |
| [SVC-06 install runbook](../infra/projects/svc-06-identity-provider/INSTALL-RUNBOOK.md) | ZITADEL bring-up incl. the zero-human-token org-provision mint (the provisioning PAT is minted at first-init and stored in OpenBao; §A.2). |
| [Consumer journey](CONSUMER-JOURNEY.md#provision-then-test-from-an-empty-cluster-to-a-working-app) | The provision-then-test walkthrough of the consumer path: declare, validate, register, plan, apply, read the handoff, deploy the app, check it. |
| [Consumer apply reference](CONSUMER-APPLY-REFERENCE.md) / [handoff reference](CONSUMER-HANDOFF-REFERENCE.md) | The commands, exit codes and the handoff file that the tests above prove. |
| [SVC-01](../infra/projects/svc-01-sql-database/INSTALL-RUNBOOK.md) / [SVC-09](../infra/projects/svc-09-reverse-proxy/INSTALL-RUNBOOK.md) install runbooks | The other implemented services' provision-then-test walkthroughs (PostgreSQL; Traefik reverse proxy). |
| `.kiro/specs/<feature>/validation.md` | Per-feature requirement→evidence maps and test-execution results. |
| [`.kiro/steering/testing-strategy.md`](../.kiro/steering/testing-strategy.md) | The authoritative testing-requirements policy (categories, coverage, determinism). |
| [`.kiro/steering/documentation-testing.md`](../.kiro/steering/documentation-testing.md) | The doctest tier annotations (`offline` / `requires-infra` / `display-only`) used throughout these docs. |
