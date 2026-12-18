# Releasing The Pudding

Internal: this document is not part of the public release (it is listed in `scripts/release/private-paths.txt`).

A release is a tag `vX.Y.Z` on `main` of this primary repository. The public repository receives one snapshot commit per release ("Release vX.Y.Z"),
built from an **allowlist export** of the tagged tree. CI builds and tests the export; **publishing is a manual operator step**.

## What the export contains

`scripts/release/export_public.py` copies a tracked file only when `scripts/release/public-allowlist.txt` matches it and
`scripts/release/private-paths.txt` does not (a private match wins). Each line of the two lists is a path, or a directory prefix ending in `/`; there
are no patterns. Every tracked file must match one of the two lists, so a new top-level file or directory needs a decision before the next release.
A new file inside an allowed directory (for example a new role under `ansible/`) is public by design.

The exporter changes content in two ways only, and a test (`test_every_other_exported_file_is_byte_identical_to_its_source`) asserts that nothing else
differs from the source:

1. `infra/platform-foundation/projects.yaml` keeps its header and becomes `projects: []`; `infra/platform-foundation/host-indices.yaml` keeps its header
   and the platform VLAN 20 block. A fresh installation allocates VLAN 100 first and serves no project VLAN.
2. In Markdown files, a link whose target is a private path (`.kiro/`, the example project roots) becomes its link text, because the target would be dead
   in the public tree.

Everything else is copied byte for byte. The output is deterministic.

Private, never exported: `.kiro/` (specs, steering, decisions), `docs/audit/`, this file, `PLANNING.md`, `MANIFEST-PLANNING.md`, `kiro-prompts/`,
`scripts/release/`, `scripts/installer/throwaway-clusters.yml` (without it the throwaway guard refuses every live run), the maintainer's example project
roots (`infra/projects/dronefleet/`, `e2e-*`), and the tests and fixtures that name those projects or read maintainer material. The follow-up
`generic-test-fixtures` renames those fixtures so the public release can carry the whole test suite.

`scripts/release/private-names.txt` lists names that must never appear in the export, in a file name or in content (case-insensitive). The leak check
reports a file path (with any private name in it masked) and the index of the name, never the name.

## Source of an export
An export with `--out` is made only from `origin/main` or a named tag. The exported commit (`--ref`, or `HEAD` of a clean working tree) must
equal `origin/main`, and `origin/main` must equal the remote's `main` (`git ls-remote`, read-only), so a stale local `main` or a stale
`origin/main` is refused (exit 3, `refused_source`) unless `--ref` names a tag. The release job exports `--ref "$CI_COMMIT_TAG"`.
For a test export of another commit (a branch on a throwaway host), pass `--test-export`; the report's `source.basis` then says
`test_export`. `--check` keeps nothing and is not restricted.
## Checks

```bash
~/venv/devinfra/bin/python scripts/release/export_public.py --check          # classification, leak and link check; keeps nothing
~/venv/devinfra/bin/python -m pytest tests/installer/test_release_export.py  # the same checks as tests, plus a seeded leak
```

Exit 0: clean. Exit 1: a leak, an unclassified file or a dangling link (the JSON report says which). Exit 2: the export could not be built (a ledger of
an unknown shape, a git error).

**Adding a path.** A new top-level file or directory fails `test_every_tracked_file_is_classified` until it is listed in one of the two lists. A new test
that needs a private fixture goes into `private-paths.txt` (the tag job runs the export's own suites, so a missing dependency shows up there).

## The tag job

`release:export` (`.gitlab-ci.yml`) runs on tags `vX.Y.Z` only. It exports the tagged commit from git objects, runs the release tests, then runs the
export's four offline suites inside the export (deselecting the branch scope-guard meta-test, which needs a `main` branch). It keeps the export and its
report as artifacts for 30 days. It holds no token and pushes nothing.
The `tests/installer` run inside the export includes the two tests that run the consumer path for real under ansible-core, not against a golden:
`test_delegated_connection_vars.py` (apply STEP 2 and 3 at platform index 1 and 0, with the delegated connection vars templated as Ansible does)
and `test_teardown_partial_state.py` (the project clean-slate, strict, after a run that stopped at each consumer step). The job sets
`THEPUDDING_REQUIRE_ANSIBLE=1`, so a missing `ansible-playbook` fails them instead of skipping them (`test_release_export.py` checks this).

## Release checklist

1. `main` is green; `CHANGELOG.md` has the version's section (move `[Unreleased]`), including upgrade notes.
2. `export_public.py --check` passes on `main`.
3. Tag `vX.Y.Z` on `main` and push the tag. Wait for the tag pipeline, including `release:export`, to be green.
4. Download the `release:export` artifact (`public-export/thepudding/`) of that pipeline. Do not build the public tree by hand.
5. Publish manually: in a clone of the public repository, replace the working tree with the artifact's tree (keep the public `.git/`), commit as
   `Release vX.Y.Z`, tag `vX.Y.Z`, push the branch and the tag.
6. Check the public tag: the registry is `projects: []`, the ledger holds VLAN 20 only, and `export_public.py`'s leak check on the published tree
   (with this repository's lists) finds nothing.

A fresh-agent run on a throwaway cluster, for every release that changes `skills/thepudding/` or the bootstrap, is added to this checklist by the spec
`agent-bootstrap-path`.

Follow-up `release-publish-job`: a manual, protected-tag-only CI publish job with a protected, masked token, once the export has proven itself.

## Earlier tags

Public tags `v0.1.0` to `v0.21.0` contain the maintainer's project registry and host-index rows. They are not rewritten (owner decision, 2026-12-12); the
release notes of the first release with the export say so without naming the projects.
