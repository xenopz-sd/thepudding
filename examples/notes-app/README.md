# Notes app: the quick-start project

A small web app that uses every block of the consumer manifest: a PostgreSQL database, OpenBao secrets, ZITADEL sign-in, an S3
bucket, a workload guest and an HTTPS route. It is the project of the README quick start, and the fixed app of the end-to-end AI
scenario (`.kiro/specs/manifest-apply-entrypoint/e2e-ai-scenario.md`, decision TM-10), where the agent under test deploys it.

| File | What it is |
|---|---|
| `consumer-manifest.yml` | The manifest (slug `notes`). Copy it to `infra/projects/notes/consumer-manifest.yml`. |
| `app.py`, `Dockerfile` | The app. It reads its configuration from the environment the platform hands over. These two files are all the end-to-end AI scenario gives the agent under test. |
| `compose.yaml` | The app's own Compose project. `consumer_apply.py deploy` adds the platform's values to it. |
| `deploy.py` | The quick start's deploy: `consumer_apply.py deploy` with `compose.yaml`, then the first app user. |

The contract (environment names, endpoints, the start condition) is tested offline in `tests/installer/test_e2e_sample_app_contract.py`.

| Endpoint | Behaviour |
|---|---|
| `GET /healthz` | 200 once started. |
| `GET /db-check` | Writes a row with a nonce and reads it back (`DATABASE_URL`). |
| `GET /bucket-check` | Puts and gets an object with a nonce, path-style (`AWS_*`, `S3_BUCKET`). |
| `GET /auth/login`, `GET /auth/callback` | Authorization-code flow against `OIDC_ISSUER` with `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_REDIRECT_URI`. |
| `GET /whoami` | The signed-in user's subject and project roles. |

It starts only when the rendered secrets file exists (`APP_SECRETS_FILE`). It trusts the platform CA only through `SSL_CERT_FILE`.

## What `deploy.py` writes, and what the project teardown removes

The project teardown is `project-consumer-bootstrap.yml -e clean_slate=true` (see `docs/TESTING.md`). `S` is the slug.

| Written by `deploy.py` | Where | After the teardown |
|---|---|---|
| The first user's password (`--generate-password`) | OpenBao `secret/proj-S/first-user` (`password`, `username`) | Removed: every record under `secret/proj-S/` is removed, all versions (`kv metadata delete`), with an exact tree match: `proj-S/` never reaches `proj-S2/`, and `secret/proj-shared-*` is never touched |
| The ZITADEL user (`demo` by default) | Org `proj-S` | Removed with the org (`zitadel-org-provision` teardown deletes the org with its users, projects, roles and grants) |
| The user's `editor` role grant | Org `proj-S` | Removed with the org |
| The app: `src/`, `compose.pudding.yaml`, the image, the container `S-app-app-1`, the network `S-app_default` | The workload guest | Removed with the guest (`pct destroy --purge`) |
| Rows the app writes (`e2e_check`, from `/db-check`) | The project database | Removed with the database guest (SVC-01 clean-slate) |
| Objects the app writes (`e2e-check/<nonce>`, from `/bucket-check`) | The project bucket | Removed: the bucket teardown empties and deletes the buckets |
| `expose` in the handoff (`pending` to `created`) | `infra/projects/S/consumer-handoff.yml` | Removed with the handoff |

Persisting on purpose:

- The handoff copy beside a manifest that lives outside the clone: the teardown changes nothing outside the clone. It holds
  references and paths, never a secret value. Delete it with the manifest.
- `.apply-state/consumer-apply.lock` and `.apply-state/facts/`: shared by every project of the clone, gitignored, no project
  data (the run's temporary files are removed at its end).
- The guests' host keys in `~/.ssh/known_hosts.d/thepudding-<N>`: the platform's file, removed by the platform teardown; an
  apply that recreates a guest refreshes its key (`known_hosts_refresh`).
- The workload and database guests' A records in the platform zone (from apply, not from `deploy.py`): the next SVC-10 record
  sync deletes them (`dns_records_sync` removes stale records). The app name itself resolves through the zone's wildcard to
  the ingress and needs no record.
- The registry row and the project's network slice: kept by the teardown by design (Req 7.7); a decommission removes them.
