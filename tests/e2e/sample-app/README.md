# Sample app of the end-to-end AI scenario

The fixed app of `.kiro/specs/manifest-apply-entrypoint/e2e-ai-scenario.md` (decision TM-10). The agent under test does not write
this app. It builds the image, writes the Compose file and the environment from `consumer-handoff.yml`, and deploys it to its ready
workload guest. The contract (environment names, endpoints, the start condition) is tested offline in
`tests/installer/test_e2e_sample_app_contract.py`.

| Endpoint | Behaviour |
|---|---|
| `GET /healthz` | 200 once started. |
| `GET /db-check` | Writes a row with a nonce and reads it back (`DATABASE_URL`). |
| `GET /bucket-check` | Puts and gets an object with a nonce, path-style (`AWS_*`, `S3_BUCKET`). |
| `GET /auth/login`, `GET /auth/callback` | Authorization-code flow against `OIDC_ISSUER` with `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_REDIRECT_URI`. |
| `GET /whoami` | The signed-in user's subject and project roles. |

It starts only when the rendered secrets file exists (`APP_SECRETS_FILE`). It trusts the platform CA only through `SSL_CERT_FILE`.
