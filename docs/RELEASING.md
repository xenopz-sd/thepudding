# Releasing The Pudding

Internal: this document is not part of the public release (it is listed in `scripts/release/private-paths.txt`).

A release is a tag `vX.Y.Z` on `main` of this primary repository. CI builds and tests an **allowlist export** of the tagged tree
(`release:export`). **Publishing is automatic:** creating the GitLab release of the tag publishes one snapshot commit per release
("Release vX.Y.Z") to the public repository `github.com/xenopz-sd/thepudding` (see "Publication" below). Today the published tree is
the tagged tree minus `.kiro/` and `kiro-prompts/`, not the export (backlog WS-C89).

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
`release:export` also runs on every **main push pipeline** (never on merge requests or schedules). There it exports the pushed
commit as a test export and runs the same suites inside it, so an export problem shows up right after the merge that causes it, not
only on the tag (v0.23.0's tag job failed on two tests that imported private test modules). **An export always uses the exporter and
lists of the commit it exports:** the lists and the private names are read from that commit, and `export_public.py` refuses (exit 3,
`refused_tooling`, naming the files) when the running exporter or its lists differ from the commit's copies. Run it from a checkout or
worktree of that commit.


On a tag `vX.Y.Z`, `release:export` (`.gitlab-ci.yml`) exports the tagged commit from git objects by the tag name, runs the release tests, then runs the
export's four offline suites inside the export (deselecting the branch scope-guard meta-test, which needs a `main` branch). It keeps the export and its
report as artifacts for 30 days. It holds no token and pushes nothing.
The `tests/installer` run inside the export includes the two tests that run the consumer path for real under ansible-core, not against a golden:
`test_delegated_connection_vars.py` (apply STEP 2 and 3 at platform index 1 and 0, with the delegated connection vars templated as Ansible does)
and `test_teardown_partial_state.py` (the project clean-slate, strict, after a run that stopped at each consumer step). The job sets
`THEPUDDING_REQUIRE_ANSIBLE=1`, so a missing `ansible-playbook` fails them instead of skipping them (`test_release_export.py` checks this).

## Release checklist
The flow (owner decision 2026-12-18): **one release MR, merged fast-forward, tagged on its green pipeline; the tag pipeline is the
release gate.** Two pipelines per release: the MR's and the tag's. The project merges fast-forward only, so the commit the MR pipeline
tested is the commit on main and the tag.
1. **One release MR** from a branch on the current `main`: the version's `CHANGELOG.md` section (move `[Unreleased]`, with upgrade
   notes), `skills/thepudding/SKILL.md`'s version, and any last fix the release needs. Run `export_public.py --check` from that
   branch (its own exporter, see above) before pushing.
2. **Merge it fast-forward as soon as its pipeline is green**, then **tag** the merged commit (`git tag -a vX.Y.Z <commit>`, the notes
   as the message, `--cleanup=verbatim` so the Markdown headings stay) and push the tag. Do not wait for the main pipeline of the same
   commit: it tests the same commit.
3. **The tag pipeline is the gate:** every job plus `release:export` (the export and its four suites inside it). If it is red,
   nothing is published: do not create the release; fix it in a new release MR and a new patch version (the failed tag stays, recorded
   in the CHANGELOG as "tagged, not published").
4. When the tag pipeline is green, create the GitLab release of the tag (`glab release create vX.Y.Z --notes-file <notes>`), with a
   link to the `release:export` artifact of the tag pipeline. The release event is what publishes.
5. Publication is automatic, nobody needs to do anything. The release event triggers the webhook "Execute when new release is available",
   which runs the `publish-github-release` pipeline of `publication/releasepublication` on git.xenopz.com. That pipeline pushes one
   snapshot commit `Release vX.Y.Z` with the tag `vX.Y.Z` to `github.com/xenopz-sd/thepudding` (fast-forward on the default branch) and
   creates the GitHub release with the notes. It publishes the tagged tree minus `.kiro/` and `kiro-prompts/` (its
   `MIRROR_EXCLUDE_PATHS`), **not** the `release:export` tree: the other private paths and the maintainer's registry rows in
   `projects.yaml` are published as they are. Aligning the two is backlog item WS-C89 (`PLANNING.md`).
6. Check that the publication succeeded:
   - the publisher's pipeline for the release is green: `https://git.xenopz.com/publication/releasepublication/-/pipelines` (source
     `trigger`, started a few seconds after the release);
   - the public tag exists and is the release snapshot: `git ls-remote --tags https://github.com/xenopz-sd/thepudding.git vX.Y.Z`,
     and its commit's subject is `Release vX.Y.Z`;
   - the GitHub release `vX.Y.Z` is listed at `https://github.com/xenopz-sd/thepudding/releases` with the notes;
   - the published tree is the tagged one: `CHANGELOG.md` has the `[X.Y.Z]` section and `skills/thepudding/SKILL.md` the version
     `X.Y.Z`.
A fresh-agent run on a throwaway cluster, for every release that changes `skills/thepudding/` or the bootstrap, is added to this checklist by the spec
`agent-bootstrap-path`.

## Publication
The publisher lives in its own project, `publication/releasepublication` (`ci/publish-github-release.sh`), triggered by this project's
release webhook; its GitHub token and its GitLab read token are CI/CD variables of that project, never in its repository. It reads the release from the
GitLab API, clones this repository, builds the snapshot from the tag's tree without the excluded paths, and pushes it without
`--force`; a tag that already exists on GitHub is not pushed again. Backlog WS-C89: publish the `release:export` tree instead (its
exclusions and the `projects.yaml` → `projects: []` transformation), so that a fresh public clone no longer inherits the maintainer's
project rows.

## Earlier tags

Public tags `v0.1.0` to `v0.21.0` contain the maintainer's project registry and host-index rows. They are not rewritten (owner decision, 2026-12-12); the
release notes of the first release with the export say so without naming the projects.
