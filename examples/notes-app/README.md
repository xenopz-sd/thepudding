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
