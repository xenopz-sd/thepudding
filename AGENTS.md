# AGENTS.md

Instructions for a coding agent that works **on** The Pudding itself.

> **Building or deploying an app _on_ The Pudding?** This file is not for you. Use the skill in
> [`skills/thepudding/`](./skills/thepudding/SKILL.md): it works from the app's own repository and never edits this one.

## What this repository is

Infrastructure as code for a developer platform on Proxmox VE: Terraform roots under `infra/`, Ansible roles and playbooks under
`ansible/`, and the Python installer and consumer tools under `scripts/installer/` (the apply entry point `consumer_apply.py`, the
manifest validator `consumer_manifest.py`, the wizard `cluster_env_wizard.py`). Human documentation starts at [`README.md`](./README.md)
and [`docs/README.md`](./docs/README.md); test rules are in [`docs/TESTING.md`](./docs/TESTING.md).

## Setup

Python 3.12, Terraform 1.6 or newer (below 2.0), git. The virtualenv path `~/venv/devinfra` is fixed in the tools.

```bash
python3 -m venv ~/venv/devinfra
~/venv/devinfra/bin/python -m pip install -r requirements.txt
~/venv/devinfra/bin/ansible-galaxy collection install -r ansible/requirements.yml
```

## Checks (the CI runs the same ones)

Run the checks for what you changed before you open a merge request; all of them before a release.

```bash
~/venv/devinfra/bin/python -m pytest -n 4 tests/installer
~/venv/devinfra/bin/python -m pytest -n 4 infra/tests
~/venv/devinfra/bin/python -m pytest -n 4 ansible/inventory/tests
~/venv/devinfra/bin/python -m pytest -n 4 infra/platform-foundation/scripts/tests
~/venv/devinfra/bin/python -m yamllint ansible/roles ansible/playbooks
terraform fmt -check -recursive infra/
```

- All of them are offline: no cluster, no network beyond package installs.
- On a feature branch, two branch-context meta-tests of `infra/tests` fail locally (`test_git_diff_scope_guard`,
  `test_no_pre_existing_test_fails`); the merge-request pipeline deselects them. Every other failure is real.
- The public release carries the offline tests that do not depend on the maintainer's fixtures (the primary repository has the rest). Releases are
  built by an allowlist export (`scripts/release/`, primary repository only).
- `-n 4` runs a suite on four processes (pytest-xdist, in `requirements.txt`), as CI does. A test that shares a resource across
  processes must get its own copy per worker (example: the Terraform plugin cache in `infra/tests/conftest.py`).
- Pass a timeout to long commands, and run one test file at a time when you investigate (`pytest <file> -x`).
- After editing a section of `docs/AI-MANIFEST-AUTHORING.md` marked `<!-- skill:... -->`, or `examples/notes-app/`, regenerate the
  skill's references: `~/venv/devinfra/bin/python scripts/docs/skill_refs.py`. The tests fail until you do.

## How changes are made

1. **A spec first** for any behaviour change: requirements, design and tasks, agreed with the operator before code. Small fixes too:
   a short `fix-*` spec with the cause and the regression test.
2. **Tests first.** A behaviour change comes with an offline test that fails without it.
3. **One branch and one merge request per change**, off an up-to-date `main`. Branch names: `feature/<area>/<what>`,
   `fix/<area>/<what>`, `docs/<area>/<what>`, `chore/<area>/<what>`, `spec/<feature>`. Titles follow Conventional Commits
   (`feat(apply): ...`, `fix(svc06): ...`, `docs(readme): ...`).
4. **Never commit to `main`**, never force-push, never rewrite pushed history, never skip hooks or CI.
5. **Stage files by name**, not `git add -A`: the working tree may hold gitignored live state and other people's changes.
6. A merge request says what changed, why, which tests ran with their counts, and what was **not** verified.
7. Update `CHANGELOG.md` (`[Unreleased]`) for every user-visible change, and the spec's `tasks.md`.

## Rules that protect the platform

- **Secrets never go into code, tests, logs, commits or merge request text.** Cluster env files (`cluster.*.env`, `.env`,
  `.env.throwaway`) are gitignored and mode 0600; pass their path, never print a value from them. Tests use obvious fakes
  (`SENTINEL-...`) and assert that they never appear in output.
- **No secret on an argv.** Tools pass secrets through the environment of a child process or a file descriptor.
- **Live runs only on a throwaway cluster**, never on a shared or production one. Every destructive command needs
  `AGENT_LIVE_AUTHORIZED=1` in its own process environment (never in a file), and the throwaway guard
  (`scripts/installer/throwaway_guard.py`) must authorize the cluster from `scripts/installer/throwaway-clusters.yml`. If it refuses,
  stop: never work around it. Ask the operator before any live run.
- **Ask before anything hard to undo**: deleting guests or state, changing the registry (`infra/platform-foundation/projects.yaml`,
  `host-indices.yaml`), the consumer policy (`consumer-policy.yaml`), or the CI.
- **Fail closed.** A check that cannot decide stops with an error code and a remedy; it does not guess.
- **Keep the boundaries:** Traefik is the only HTTP ingress, OpenBao the only secret store for running services, one VLAN per project,
  one Terraform state per root, and Terraform hands over to Ansible only through files.

## Where things are

| Path | What |
|---|---|
| `scripts/installer/` | The apply entry point, validator, wizard, handoff builder, their JSON Schemas (`*.schema.json`) |
| `ansible/playbooks/`, `ansible/roles/` | One bootstrap playbook per service (`svc-NN-bootstrap.yml`) and the consumer orchestrator |
| `infra/platform-foundation/` | The SDN, the registry and host-index ledgers, the consumer policy |
| `infra/projects/_TEMPLATE/` | The Terraform roots every project gets |
| `tests/installer/`, `infra/tests/` | The offline suites |
| `docs/` | Reference documents (apply, manifest, handoff), the consumer journey, the AI guide, testing |
| `examples/notes-app/` | The quick-start app |
| `skills/thepudding/` | The Agent Skill for app builders (generated references: see Checks) |

The detailed engineering rules (spec lifecycle, git workflow, security standards, testing strategy) are the steering files in
`.kiro/steering/` of the primary repository; this public mirror does not include them. This file holds everything an agent needs.
