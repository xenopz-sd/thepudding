---
name: thepudding
description: >-
  Deploy an application on The Pudding, a self-hosted developer platform on Proxmox: declare what the app needs (a PostgreSQL
  database, secrets, sign-in with OIDC roles, S3 buckets, a server and an HTTPS address) in one manifest, apply it, then deploy the
  app's own Docker Compose project onto the guest the platform provides. Use when the user wants to run, host or deploy an app on The
  Pudding or their Proxmox platform, or needs a database, login, object storage, secrets or a public URL for it there.
license: Apache-2.0
compatibility: Linux workstation with Python 3, ssh and git, and a clone of The Pudding (PUDDING_HOME) with its virtualenv.
metadata:
  version: "0.25.1"
  source: https://github.com/xenopz-sd/thepudding
---

# Deploy an app on The Pudding

**Install this skill** by copying or linking `skills/thepudding/` of The Pudding into your agent's skills directory (user level, or
the app repository's). Nothing else is installed.

You work in **the app's repository**. The platform's clone (`PUDDING_HOME`) owns the registry, the Terraform state and the platform
services; you never edit files there. The flow: write a manifest, validate it, apply it, read the handoff, write the app's Compose
file, deploy, check.

## 0. Find the platform

1. Read the environment variables `PUDDING_HOME` (the clone) and `PUDDING_CLUSTER_ENV` (the cluster env file; default
   `$PUDDING_HOME/cluster.dev.env`). If `PUDDING_HOME` is unset, **ask the user once** for the path of their thepudding clone, and
   suggest they export both variables.
2. Check that `$PUDDING_HOME/scripts/installer/consumer_apply.py` and `~/venv/devinfra/bin/python` exist. If not, the platform is not
   set up: tell the user to follow the quick start of `$PUDDING_HOME/README.md` and stop. The Proxmox host needs the packages `sudo`
   and `iputils-arping`: the setup wizard installs `sudo` and `iputils-arping` itself (replacing Debian's `arping`) and reports it in
   `host_prerequisites` of its `--json` result; relay a `package_repository_unauthorized` warning (the enterprise repository's 401)
   to the user without acting on it. Only when the wizard fails with `host_prerequisites_missing` (the user passed
   `--no-install-prerequisites`) or `host_prerequisites_install_failed`, give the user the one install command it prints (it needs
   root on the host, once) and do not run it yourself.
   The workstation needs the one-time setup `sudo python3 $PUDDING_HOME/scripts/installer/workstation_setup.py install` (route
   helper and DNS forwarder; it needs the user's sudo password, once per workstation). Do not run it yourself: if the first apply
   stops with `workstation_route_missing` or `workstation_dns_missing`, give the user that command. It is not needed when the
    cluster env file has `PLATFORM_DNS_MODE=external` (the platform domain is routed to the platform DNS through the user's VPN or
    router; apply sets up no workstation DNS) and the route is external too (`PLATFORM_ROUTE_MODE=external`) or NetworkManager adds it.
3. In every command below:
   - `<launcher>` is `~/venv/devinfra/bin/python $PUDDING_HOME/scripts/installer/consumer_apply.py`
   - `<validator>` is `~/venv/devinfra/bin/python $PUDDING_HOME/scripts/installer/consumer_manifest.py`
   - `<manifest>` is `thepudding/consumer-manifest.yml` in the app's repository
   - `<cluster-env-file>` is `"$PUDDING_CLUSTER_ENV"`

## Rules

1. **Use only the commands in this skill.** Run them from the app repository's root, always with `--format json`, and decide on the
   JSON result: `exit_code`, `outcome`, `errors[].code`, `errors[].context`, `errors[].remedy`. Never on message text.
2. **Never open the cluster env file.** Pass its path only. It holds admin tokens.
3. **Never write a secret value anywhere**: not in the manifest, the Compose file, the code, a log or a message. The platform puts
   secrets in a file on the guest; the app reads them from its environment.
4. **Never edit files in `$PUDDING_HOME`** and never edit `thepudding/consumer-handoff.yml`. Apply writes it.
5. **Never run `bao`, `terraform`, `pct`, `qm`, `ansible-playbook` or `docker` against a platform guest yourself**, and never run a
   per-service install command from an error. `deploy` is the way onto the guest.
6. **Install platform services only with `apply --install-missing`, and only when the result says `"registration_mode": "local"`.**
   In GitLab mode, report the commands in the error to the user and wait.
7. **Retry only what is `retryable: true`**, the same command, at most three times. Stop and report when a fix does not work after
   three honest attempts, and whenever the table in [references/errors.md](references/errors.md) says to stop or ask.

## 1. Write the manifest

Create `thepudding/consumer-manifest.yml`. Add `thepudding/consumer-handoff.yml` to the repository's `.gitignore` (it names the
environment's addresses). The slug is lowercase letters, digits and single hyphens, at most 20 characters. Add only the blocks the
app needs:

```yaml
# yaml-language-server: $schema=<PUDDING_HOME>/scripts/installer/consumer-manifest.schema.json
schema_version: 2
slug: my-app
database: {}                 # PostgreSQL; DATABASE_URL arrives in the secrets file
secrets: {}                  # needed whenever there is a workload
workload:
  enabled: true              # the guest your app runs on
expose:
  enabled: true              # https://my-app.<platform domain> to port 8080 of the app
  port: 8080
  health_path: /healthz
sso:                         # sign-in; leave out if the app has no users
  roles: [editor, reader]
  app_registrations:
    - name: web
      app_type: confidential-web
      redirect_uris: ["https://${expose.host}.${platform_domain}/auth/callback"]
object_storage:
  buckets: [attachments]     # S3 bucket proj-my-app-attachments
```

Every field, what the platform derives (leave it out), and the limits: [references/manifest.md](references/manifest.md). The JSON
Schema is `$PUDDING_HOME/scripts/installer/consumer-manifest.schema.json`. Never write an IP address, a VLAN, an image or a secret.

## 2. Validate

```bash
<validator> --check thepudding/consumer-manifest.yml --format json --cluster-env-file "$PUDDING_CLUSTER_ENV"
```

Exit 0: go on. Exit 1: fix **every** error from its `code`, `path` and `context`, then validate again. Exit 3: a policy denied
something; remove it or ask the user. The codes and fixes: [references/errors.md](references/errors.md).

## 3. Plan and apply

```bash
<launcher> plan  --manifest thepudding/consumer-manifest.yml --cluster-env "$PUDDING_CLUSTER_ENV" --format json
<launcher> apply --manifest thepudding/consumer-manifest.yml --cluster-env "$PUDDING_CLUSTER_ENV" --format json --install-missing
```

`plan` is read-only. Read its `changes`: `destructive: true` marks a removal; ask the user before you apply one. A
`workstation_route_missing` or `workstation_dns_missing` warning (`context.step: preflight`) means apply would stop on it before
installing anything: give the user `context.command` (the one-time setup) first. Leave out
`--install-missing` when the cluster is in GitLab mode. The first apply on a new platform can take 20 minutes or more: it installs the
platform services the manifest needs.

On a host shared with other automation, install in stages and check between them: add `--stop-after <name>` to the apply with
`--install-missing` (`prerequisites`, then `SVC-07`, `SVC-10`, `SVC-08`, `SVC-09`, `SVC-06`, `SVC-03`, in that order). Each run installs
up to and including `<name>` and exits 0 with `outcome: stopped_after_install`, without the apply playbook and without a handoff. Report
`installs` to the user, let them check the host, then run the next stage; the last apply runs without `--stop-after`. Exit 2
`usage_error`: the name is not one of those, or the cluster is not in local mode.

| Exit | What you do |
|---|---|
| 0 | Read the handoff (step 4). `outcome: stopped_after_install` (with `--stop-after`): no handoff yet; run the next stage. |
| 2 | Read `errors[0].code`. `workstation_route_missing` or `workstation_dns_missing`: give the user `remedy.command`, the one-time workstation setup (it needs their sudo password, once per workstation; do not run it yourself), then run apply again; `workstation.route` says why. `workstation_route_unreachable` (the cluster env file has `PLATFORM_ROUTE_MODE=external`): the platform does not answer through the user's VPN or router; give the user `errors[0].remedy.description` and the diagnosis in `remedy.command`, do not change the route yourself, then run apply again. `workstation_dns_not_routed` (the cluster env file has `PLATFORM_DNS_MODE=external`): the user's resolver gets the platform domain from the public DNS; give the user `errors[0].remedy.description` (route the domain to the platform DNS per domain, through their VPN client, a systemd-resolved routing domain or a Windows NRPT rule) and do not change their DNS yourself. `workstation_dns_unresolved` (the cluster env file has `PLATFORM_DNS_MODE=external`): `auth.<domain>` does not resolve to the platform's ingress through the user's normal resolver; give the user `errors[0].remedy.description` (route the platform domain to the platform DNS through their VPN or router) and the diagnosis in `remedy.command`, do not change their DNS yourself, then run apply again. `workstation_route_not_applied`: NetworkManager did not apply the route in 30 s; run the read-only commands of `remedy.command`, report what they show, then run apply again. `workstation_collections_missing`: an Ansible collection of the platform's venv is missing or too old (`context.collections`); give the user `remedy.command` (Galaxy, or the PyPI fallback during a Galaxy outage), do not run it yourself, then run apply again. Apply never asks for a password. `manifest_source_conflict`: tell the user the clone's copy was edited; do not edit the clone. Otherwise fix the argument or report. |
| 4 | Local mode: run the same apply with `--install-missing`. GitLab mode: report the install commands to the user and wait. |
| 5 | `retryable: true`: run `remedy.command`. Otherwise report `code` and `context`. |
| 6 | Another apply runs: wait a minute, run the same command. |
| 7 | **GitLab mode only:** `<launcher> register --manifest thepudding/consumer-manifest.yml --cluster-env "$PUDDING_CLUSTER_ENV" --wait 1800 --format json`, then apply again. In local mode do not run `register`: apply registers the slug itself (`register` there changes nothing and exits 0). |
| 8 | A platform service does not answer: wait a minute, retry, then report. |

Every other exit and every code: [references/errors.md](references/errors.md). Apply is idempotent: run it again after any change to the
manifest. It never deletes a block you remove.

## 4. Read the handoff

Apply writes `thepudding/consumer-handoff.yml`: the status of every block, addresses, client ids, bucket names and the names of the
secret variables, never a secret value. `expose` stays `pending` until your app answers. Where each value is:
[references/handoff.md](references/handoff.md).

## 5. Write the app and its Compose file

Write the app, a `Dockerfile` and a Compose file (for example `compose.yaml` at the repository root) with **only what the app itself
needs**: `build`, its own settings, and `ports: ["<expose.port>:<expose.port>"]`. `deploy` adds the platform's values: the secrets file
as `env_file`, the public values (`OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_REDIRECT_URI`, `AWS_ENDPOINT_URL_S3`, `AWS_REGION`,
`S3_BUCKET`, ...), the platform CA with `SSL_CERT_FILE`, and the platform DNS. The app must:

- listen on `0.0.0.0:<expose.port>` and answer `expose.health_path` with 200;
- read its secrets (`DATABASE_URL`, `OIDC_CLIENT_SECRET`, `AWS_SECRET_ACCESS_KEY`, ...) from the environment, and wait for
  `/run/pudding/secrets.env` to exist before it starts;
- trust the platform CA through `SSL_CERT_FILE`; use path-style S3 addressing; request the OIDC scope
  `urn:zitadel:iam:org:projects:roles` for the roles.

The full boundary and the override table: [references/boundary.md](references/boundary.md). A complete example:
[references/example-notes.md](references/example-notes.md). Commit the app; files git ignores (`.env`) are not copied. Outside a git work tree deploy stops with `context_not_git`; add
`--no-git` to copy the whole directory.

## 6. Deploy and check

```bash
<launcher> deploy --manifest thepudding/consumer-manifest.yml --cluster-env "$PUDDING_CLUSTER_ENV" --compose compose.yaml --format json
```

Exit 0 with `health: healthy`: the app answers at `app_url`, and the handoff's `expose` is `created`. Run deploy again after every change
to the app. Exit 5 `health_timeout` or `deploy_failed`: read `errors[0].context.output`, fix the app, deploy again. Exit 2
`ingress_unreachable`: the user's workstation does not reach the platform network; tell the user. The other codes:
[references/errors.md](references/errors.md).

Then confirm with the read-only status:

```bash
<launcher> status --manifest thepudding/consumer-manifest.yml --cluster-env "$PUDDING_CLUSTER_ENV" --format json
```

Every block should be `converged`. Tell the user the `app_url`. To sign in, they need a user in the project's organisation; the
platform does not create app users.

## Later

- **Change the app:** edit, commit, deploy again.
- **Change what the app needs:** edit the manifest, validate, plan, apply, then deploy.
- **A long-running app:** the guest's credential expires (`services.secrets.credential.secret_id.expires_at` in the handoff). Before
  that, run `<launcher> refresh-credential --manifest thepudding/consumer-manifest.yml --cluster-env "$PUDDING_CLUSTER_ENV" --format json`.
  Exit 5 `credential_refresh_unavailable`: report it to the user.
- **Remove the project:** only the platform operator can; tell the user (`$PUDDING_HOME/docs/CONSUMER-JOURNEY.md`, Reset).
