# consumer_bootstrap

Phase 3 of `project-consumer-bootstrap.yml`: composes the OpenBao and ZITADEL onboarders for a declared manifest.

| Step | Composes | Records step |
|---|---|---|
| 1, 2 | `openbao_project_onboard` (isolation) | `openbao_isolation` |
| 2a | DB credential bridge to `secret/<slug>/db` | `db_credential_bridge` |
| 3 | `openbao_workload_approle` | `workload_approle` |
| 4 | `zitadel-org-provision` (child run), project id and client ids captured | `sso_org` |
| 5 | `garage-bucket-provision` (child run) | `object_storage` |
| 6 | `tasks/bridge.yml`: S3 key to `secret/<slug>/s3`, each `confidential-web` client secret to `secret/<slug>/oidc/<app>` | `s3_bridge`, `oidc_bridge` |

`tasks/bridge.yml` copies fields of one record to another. It writes only when the destination is absent or different, never
changes the source, passes the admin token by name (`-e BAO_TOKEN`, the value as the first stdin line) and the values through
stdin after it. Its record variables do not end in `_secret_path` (the runtime-wiring guard reserves that shape).

`consumer_clean_slate` removes the bridged records and the control-node credential directory.
