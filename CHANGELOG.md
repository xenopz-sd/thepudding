# Changelog

All notable changes to the Developer Services Platform are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.25.1] — 2026-12-29
A fix release: `status` works with `PLATFORM_ROUTE_MODE=external`.

**Not yet enforced: cross-project isolation.** As in v0.25.0: do not rely on isolation between projects, and do not put customer data on a
platform shared with other projects, until WS-C91 (`platform-firewall-enable`) is released.
### Fixed
- **`consumer_apply.py status` with `PLATFORM_ROUTE_MODE=external`** exited 9 `internal_error`: the status result failed its own schema
  at `/workstation/route/path` (`external` was not allowed). The plan/status result schema now allows `external`, as the apply result
  does, and a test keeps the `workstation.route.path` values of every result schema equal.
### Known issues and upgrade notes
- No action is needed to upgrade. Otherwise as in `[0.25.0]`.

## [0.25.0] — 2026-12-29
This release makes `apply --install-missing` stop early, with a named cause and a remedy, for problems that used to surface late or
unnamed: missing Ansible collections, a platform domain the public DNS answers, and an SSH agent that refuses to sign. It also lets a
shared host be installed in stages, and makes `register` GitLab mode only.

**Not yet enforced: cross-project isolation.** As in v0.24.0: the isolation rules are written but the Proxmox VE firewall is not
switched on, so they are not enforced. Do not rely on isolation between projects, and do not put customer data on a platform shared
with other projects, until WS-C91 (`platform-firewall-enable`) is released.
### Added
- **`apply --install-missing --stop-after <name>`** (local mode) installs in stages. `<name>` is `prerequisites` or a service of the
  install order (`SVC-07`, `SVC-10`, `SVC-08`, `SVC-09`, `SVC-06`, `SVC-03`). Apply runs the installs in the usual order under the apply
  lock up to and including `<name>` (with the re-runs its install asks for, such as SVC-07 after SVC-08), skips the registration, the
  workstation DNS step (with `PLATFORM_DNS_MODE=external`, both DNS checks), the apply playbook and the handoff, and returns exit 0 with
  the new outcome `stopped_after_install`, `stopped_after` and the installs. An unknown name, or the option without `--install-missing`
  in local mode, is exit 2 `usage_error`. For a host shared with other automation: install a stage, check the host, run the next one.
- **A workstation collections preflight** in `apply --install-missing` and in the `platform_preflight` role of
  `platform-bootstrap.yml`. Before any host contact it reads `ansible/requirements.yml`, lists the collections with the same venv's
  `ansible-galaxy collection list --format json` (the copy Ansible loads: the first on its search path), and when one is missing or
  below its minimum stops with exit 2 and `workstation_collections_missing`. `context.collections` names them; `remedy.command` gives
  both install paths: `ansible-galaxy collection install -r ansible/requirements.yml`, or, during a Galaxy outage,
  `python -m ensurepip --upgrade` followed by `python -m pip install ansible==14.7.0`, both with the venv's own python.
- **`workstation_dns_not_routed`** (exit 2): with `PLATFORM_DNS_MODE=external`, the workstation preflight of `apply --install-missing`
  asks the workstation's normal resolver (the first `nameserver` of `/etc/resolv.conf`) for the SOA of `PLATFORM_DOMAIN` before any
  install, when the run takes the DNS step. NXDOMAIN or an SOA whose owner is a parent zone means "the platform domain is answered by
  the public DNS; route it to the platform DNS through your VPN or router": apply stops, nothing installed. The domain's own SOA
  passes; an undecided answer (the platform DNS not installed yet, a timeout) does not stop. `plan` reports it as a warning.
### Changed
- **`consumer_apply.py register` in local mode** (`REGISTRATION_MODE=local` or absent) no longer reads the cluster or writes the
  registry: it validates the manifest and exits 0 with `registration.registered_locally: false`, `mutated: false` and a message that
  apply registers the slug in local mode. `register` is GitLab mode only; in local mode `apply` registers the slug as before. GitLab mode
  is unchanged.
- **The `workstation_dns_unresolved` check of `auth.<PLATFORM_DOMAIN>`** runs as soon as SVC-10 answers: right after its install, or
  before the next install when it is installed already, not after the last install.
- **A failed install that the SSH agent refused** is reported as such: `apply --install-missing` scans the install's output (it still
  goes to stderr as before; it is never printed again or kept) for `agent refused operation` or `sign_and_send_pubkey: signing
  failed`, and then sets `context.reason: ssh_agent_refused` instead of `install_failed`, with `remedy.description` "the SSH agent
  refused to sign: unlock or approve it for the whole run, then run the same command". A timeout stays `install_timeout`.
- **`docs/CONSUMER-APPLY-REFERENCE.md` and `cluster.env.example`** explain that external DNS means per-domain routing (the VPN client's
  DNS setting, systemd-resolved routing domains, Windows NRPT), that a negative answer from the public DNS is final, and that a WireGuard
  tunnel inside WSL2 does not change the resolver WSL uses.
### Fixed
- **The Galaxy-outage fallback in the v0.24.0 notes** said `pip install ansible==14.7.0` into `~/venv/devinfra`. A venv made without
  pip (for example by `uv venv`) has no `pip`, so the command is `~/venv/devinfra/bin/python -m ensurepip --upgrade` first, then
  `~/venv/devinfra/bin/python -m pip install ansible==14.7.0`. The `[0.24.0]` entry below now says so.
### Known issues and upgrade notes
- No action is needed to upgrade. A script that called `register` in local mode to pre-register a slug now registers nothing; `apply`
  registers it, as it always did. A tool that matches only `outcome: succeeded` on exit 0 sees `stopped_after_install` only when it
  passes `--stop-after`.
- The new checks and `--stop-after` were checked offline only; no live run used them yet.
- Otherwise as in `[0.24.0]`.

## [0.24.0] — 2026-12-28
This release lets the operator's own network do three jobs thepudding did on the workstation and the host: enabling host forwarding,
resolving the platform domain, and choosing the admin address and the host bridges. The defaults are unchanged.

**Not yet enforced: cross-project isolation.** As in v0.23.1: the isolation rules are written but the Proxmox VE firewall is not
switched on, so they are not enforced. Do not rely on isolation between projects, and do not put customer data on a platform shared
with other projects, until WS-C91 (`platform-firewall-enable`) is released.
### Added
- **`cluster_env_wizard.py --discover` takes `--admin-source-cidr CIDR`, `--sdn-bridge NAME` and `--egress-interface NAME`.** They write
  `ADMIN_SOURCE_CIDR`, `PLATFORM_SDN_BRIDGE` and `PLATFORM_EGRESS_INTERFACE` instead of the discovered or absent defaults. The CIDR must be
  an IPv4 network without host bits (not `0.0.0.0/0`; `admin_source_cidr_invalid`), an interface a valid name (`interface_name_invalid`);
  each interface is checked on the host with `ip -j link` over the discovery SSH session and a missing one stops before anything is
  written (`host_interface_missing`). The `--json` result reports `admin_source_cidr`, `sdn_bridge` and `egress_interface`.
- **`PLATFORM_DNS_MODE`** in the cluster env file: `managed` (default, as before) or `external`. With `external` apply takes no
  workstation DNS step (no dnsmasq forwarder file, no systemd-resolved drop-in, no `workstation_dns_missing` preflight) and the
  one-time workstation setup is not needed for DNS. Once SVC-10 answers, apply resolves `auth.<PLATFORM_DOMAIN>` through the
  workstation's normal resolver and stops with exit 2 and the new code `workstation_dns_unresolved` unless it gives the platform's
  ingress `10.<N>.20.12`: "route the platform domain to the platform DNS through your VPN or router". `workstation.dns.path` can be
  `external`. `cluster_env_wizard.py --discover` takes `--dns-mode managed|external` and proposes `external` when the route mode is
  `external` and the name already resolves. Any other value is refused naming the key.
- **`PLATFORM_HOST_FORWARDING`** in the cluster env file: `managed` (default, as before) or `external`. With `external` the host gateway
  (`sdn_gateway_host_forwarding`) does not write `net.ipv4.ip_forward`, so an edge host whose own unit enables forwarding only after it
  loaded its nftables forward-deny table is not bypassed by a sysctl file. The role still reads `/proc/sys/net/ipv4/ip_forward` and
  stops with "forwarding is managed outside thepudding (PLATFORM_HOST_FORWARDING=external) and is off on this host; enable it there
  first" when it is off. No other role, the teardown included, writes `net.ipv4.ip_forward`. Any other value is refused naming the key.
### Changed
- **CI installs the Ansible collections from the PyPI package `ansible`** (pinned, `ANSIBLE_PACKAGE_VERSION: "14.7.0"`), not from
  galaxy.ansible.com, which was unavailable (HTTP 503). A guard test checks that the bundled collections meet every minimum of
  `ansible/requirements.yml`. The developer setup still installs them from Galaxy; with Galaxy down,
  `~/venv/devinfra/bin/python -m ensurepip --upgrade` and then `~/venv/devinfra/bin/python -m pip install ansible==14.7.0` give the
  same collections (corrected after the release: the venv may have no `pip`).
### Known issues and upgrade notes
- No action is needed to upgrade: every new key and option is optional, and without them the platform behaves as in v0.23.1.
- `PLATFORM_HOST_FORWARDING`, `PLATFORM_DNS_MODE` and the new wizard options were checked offline only; no live run used them yet.
- Otherwise as in `[0.23.0]`.

## [0.23.1] — 2026-12-18
The v0.23.0 release, published: everything in `[0.23.0]` below, plus the fix that made its tag pipeline fail, and two release
safeguards. v0.23.0 itself was tagged but **not published**.

**Not yet enforced: cross-project isolation.** As in v0.23.0: the isolation rules are written but the Proxmox VE firewall is not
switched on, so they are not enforced. Do not rely on isolation between projects, and do not put customer data on a platform shared
with other projects, until WS-C91 (`platform-firewall-enable`) is released.
### Fixed
- **The public export's own test suite runs again.** Two tests added in v0.23.0 (`test_route_mode_external.py`,
  `test_workstation_preflight.py`) import private test modules, so they could not be collected inside the export and v0.23.0's tag
  pipeline failed in `release:export`. They are private now, and a check in every pipeline refuses an exported test that imports a
  test module the export does not carry.
### Changed
- **`release:export` also runs on main push pipelines** (as a test export of the pushed commit), not only on tags.
- **An export uses the exporter and lists of the commit it exports:** the lists and private names are read from that commit, and
  `export_public.py` refuses (`refused_tooling`) when the running exporter or its lists differ from the commit's copies.
- **The release flow** (`docs/RELEASING.md`): one release MR, merged fast-forward, tagged as soon as its pipeline is green; the tag
  pipeline (every job plus the export) is the release gate.
### Known issues and upgrade notes
- As in `[0.23.0]`.

## [0.23.0] — 2026-12-18 (tagged, not published)
v0.23.0 was tagged on `456b5ac` but never published: its tag pipeline failed in `release:export` (see `[0.23.1]`). Its contents are
released in v0.23.1.

A platform can now live on a host whose provider-facing bridge must not carry its VLANs, and behind a VPN or router: the SDN bridge
and the interface through which guest traffic leaves the host are set per platform, and a workstation route managed outside
thepudding is accepted and checked. A first apply without the workstation setup stops before it installs anything. Verified live by
AC-12 run 8 (the default path: wizard, plan, apply, deploy, checks, both teardowns, 0 processes with a token on their argv) and by a
live test of the bridges on a port-less bridge (both on the throwaway host).

**Not yet enforced: cross-project isolation.** The platform writes the isolation rules (project VLAN to project VLAN, and to the
management VLAN), but the Proxmox VE firewall is not switched on by any release so far, so the rules are not enforced. Do not rely on
isolation between projects, and do not put customer data on a platform shared with other projects, until WS-C91
(`platform-firewall-enable`) is released.
### Known issues
- Cross-project isolation is not enforced (WS-C91, above).
- 17 CI tests still skip (WS-C87). `plan` shows no Terraform preview per root (WS-C88). The public repository is published from the
  tagged tree minus `.kiro/` and `kiro-prompts/`, so a fresh public clone still has the maintainer's registry rows (WS-C89).
- `PLATFORM_ROUTE_MODE=external`, a port-less bridge as the egress interface and policy routing have offline tests; their first live
  test is on alexandria, with this release.
### Upgrade notes
- An existing platform needs no action: every new key is optional and defaults to v0.22 behaviour.
- The setup wizard now writes `PLATFORM_ROUTE_MODE` (detected) into the cluster env file, also on a re-run (`managed` for a host on
  the workstation's LAN).
- A host whose `vmbr0` faces a provider network: set `PLATFORM_SDN_BRIDGE` (and `PLATFORM_EGRESS_INTERFACE` when guest traffic leaves
  the host through another interface) **before the first install**; changing them on an installed platform is a reinstall.
- A host reached through a VPN or router: `PLATFORM_ROUTE_MODE=external` (the wizard detects it); the VPN or router must route
  `10.<N>.0.0/16` to the Proxmox host.
- **Breaking:** `-e devmachine_apply` now stops the platform playbook (`devmachine_removed`); drop it, `workstation_network.py apply`
  writes the route and the pin. `workstation_setup.py install` now refuses a workstation where systemd-resolved is not active.
### Added
- **`PLATFORM_ROUTE_MODE=external`: a workstation route managed outside thepudding** (a VPN, or a router such as OPNsense in front
  of the Proxmox host). The default `managed` is as before. With `external`, apply adds no route and stops on none, every installer's
  route check accepts any route to the platform (whatever its next hop), and once the platform's first guest is up (SVC-07's
  primary) a TCP connect to `10.<N>.20.10:22` checks that the route carries the platform; if not, apply stops with exit 2
  `workstation_route_unreachable` (retryable) and a remedy that names the VPN or router routing. `cluster_env_wizard.py --discover`
  writes the mode: `--route-mode managed|external`, else the one in the file, else detected (`external` when the host is reached
  through a router or a non-Ethernet device such as a VPN tunnel), and reports `route_mode` and `route_mode_reason`.
- **The host bridges per platform: `PLATFORM_SDN_BRIDGE` and `PLATFORM_EGRESS_INTERFACE`** in the cluster env file, next to
  `PLATFORM_INDEX`. `PLATFORM_SDN_BRIDGE` is the bridge the SDN VLAN zone tags onto and the gateway's bridge (Terraform
  `sdn_zone_bridge`, Ansible `sdn_gateway_bridge`). `PLATFORM_EGRESS_INTERFACE` is the interface through which guest traffic leaves
  the host, where the host gateway masquerades it (`sdn_gateway_egress_interface`, default: the SDN bridge). It need not carry the
  host's default route: the host's own routing (the main table, or policy routing) sends guest traffic out of it. A host whose `vmbr0` faces a provider
  network and whose internal, port-less bridge is `vmbr1` (a bare-metal host behind a firewall VM) sets `PLATFORM_SDN_BRIDGE=vmbr1`,
  so tagged platform traffic never reaches the provider network. Both are validated as interface names (an invalid value stops the
  run, naming the key) and reach every place that uses them: the foundation's Terraform apply, the gateway bring-up, the project
  path's gateway step and the platform teardown. Absent, both stay `vmbr0`: nothing changes for an existing platform. Set them before
  the platform's first install; changing them on an installed platform is a reinstall.
### Changed
- **A first apply without the one-time workstation setup stops before it installs anything.** `apply --install-missing` used to stop
  with `workstation_route_missing` only after the platform prerequisites were installed, or with `workstation_dns_missing` after
  SVC-10 (about 10 minutes in). A read-only preflight now checks first: a missing route that neither NetworkManager nor the helper
  can add, and, when the run takes the DNS step (`expose` or `sso`), systemd-resolved as the resolver, the helper and the forwarder
  `thepudding-dns.service` installed and running. It stops with the same codes, exit 2, `context.step: preflight` and the setup as
  the command, with nothing installed. `plan` in local mode reports the same as warnings.
- **`workstation_setup.py install` checks first that systemd-resolved is active** and stops before it writes or installs anything
  otherwise; it used to install dnsmasq and then fail on the resolver restart.
- **`-e devmachine_apply` now stops the platform playbook** with `devmachine_removed` and the `workstation_network.py` command,
  before any task. Since v0.22.0 it changed nothing, in silence.
- The `--no-prompt` help says it is accepted for compatibility and changes nothing (apply never asks for a password).
- `scripts/installer/workstation_dns.py` is marked internal: its command line is for the `svc10_handoff` role only, not a user
  command and not a stable interface.
## [0.22.1] — 2026-12-18
Documentation only; no code, role or playbook changes. The README and its quick start were reviewed against v0.22.0.
### Changed
- **README quick start:** the workstation prerequisites (systemd-resolved, NetworkManager, the DNS forwarder) and the one-time
  setup `sudo python3 scripts/installer/workstation_setup.py install` as a step before the first apply; a pointer to the skill for
  coding agents at the top; a link to the upgrade guide for a v0.21 platform; a new step 7 that tears the project and the platform
  down (with the opt-in `platform_clean_slate_revoke_host_access`); the first apply takes 20 to 25 minutes.
- **Upgrade guide** [docs/upgrading/v0.21-to-v0.22.md](docs/upgrading/v0.21-to-v0.22.md): the workstation precondition, the
  adoption preview, a Terraform plan per root with 0 replacements (the platform tag is an in-place update, checked live), vzdump,
  apply, status and the rollback.
- **Consumer journey:** local mode installs the platform services with `--install-missing`; the workstation setup;
  `PLATFORM_INDEX` and `REGISTRATION_MODE`; Reset now covers the platform teardown.
- **Platform install runbook:** `-e devmachine_apply=true` (removed in v0.22.0) is replaced by `workstation_network.py`; the
  clean-slate describes the start-marker discovery, the platform-tag gate, the revoke opt-in and the workstation undo.
- **Agent Skill:** the one-time workstation setup, `workstation_dns_missing` and `--no-git` outside a git work tree.
- `ingress_unreachable` names the platform's block `10.<N>.0.0/16` (apply reference, AI guide, skill errors).
### Known issues
- As in 0.22.0 (WS-C87, WS-C88, two platforms need different `PLATFORM_DOMAIN`s). The public publication copies the tagged tree
  minus `.kiro/` and `kiro-prompts/`, so a fresh public clone still has the maintainer's registry rows (WS-C89).
## [0.22.0] — 2026-12-17
Two platforms can now share one LAN and one workstation: the platform index `PLATFORM_INDEX` (N) puts each platform in its own
`10.<N>.0.0/16`, and apply sets up the workstation's route, SSH pin and DNS per platform without asking for a password. No secret
reaches a command line any more (stdin only, fail-closed when empty), every guest carries the platform tag `thepudding-n<N>`, and a
teardown after a deploy or after an install that stopped halfway leaves nothing behind. Verified live by AC-12 run 7 (a test export
of the release head on a throwaway host at N = 1 next to a v0.21.0 platform at N = 0): wizard, apply, deploy, checks, both
teardowns, and 0 processes with a token on their argv throughout.

**Upgrading a v0.21 platform:** follow [docs/upgrading/v0.21-to-v0.22.md](docs/upgrading/v0.21-to-v0.22.md) (the workstation
precondition, the adoption preview, a Terraform plan per root with 0 replacements, vzdump, apply, status, and the rollback).
### Known issues
- 17 CI tests still skip (busybox `httpd`, a Docker daemon, the `docker compose` CLI; WS-C87).
- Two platforms on one workstation need different `PLATFORM_DOMAIN`s.
### Security
- **No secret on a command line or in a task's `environment:` (!279, release blocker).** Ansible runs a module as
  `sh -c 'NAME=<value> python3 …'` on the target, so `environment:` put a value in the process list, and `docker exec -e BAO_TOKEN=<value>`
  did too. Every token, password and key now reaches its command on stdin through a `sh -c '[ -t 0 ] && exec </dev/null; IFS= read -r NAME;
  export NAME; exec "$0" "$@"'` prefix; `docker exec` gets the name only. Secret data (passwords, keys, client secrets) goes to OpenBao as JSON
  on stdin (`write <path> -`, `kv put <path> -`), never as `k=v` arguments; Terraform gets the Proxmox API token and the GitLab backend
  password (`-backend-config=/dev/stdin`) the same way. Guards: `test_no_secret_on_a_command_line.py` renders every task;
  `test_no_token_value_on_argv.py` also scans templates and scripts.
- **An empty secret stops the task (fail-closed, !279).** A stdin secret that renders empty stops its task with `secret_missing: <NAME> is
  empty` before the command runs, also under `failed_when: false`. The few legitimate empty values are marked with their reason
  (`stdin-may-be-empty`): the admin token handed to a child run, the mailcatcher password with native auth off, an optional override.
- **Cross-project isolation now covers every project VLAN.** The standing forward DROP between project VLANs matched a fixed `10.0.64.0/18`, which is
  VLANs 64 to 127, while project VLANs are allocated up to 254. A project on VLAN 128 or above was not isolated from the other projects by the host
  firewall. The rule now covers exactly VLANs 100 to 254 (and never the management VLAN 10 or the shared-services VLAN 20). On an existing platform the
  next apply of any project updates the rule in place; `plan` and `status` show it first as `platform.isolation` `update` with the warning
  `isolation_rule_update`. The rule is enforced only when the cluster firewall is enabled. Found while writing the `platform-address-plan` spec.
### Added
- **Every guest carries the platform tag `thepudding-n<N>`.** The `proxmox-compute` module adds it next to `proj-<slug>-<service>`. On a
  platform installed by an earlier release, the next Terraform apply of a service adds the tag in place (no guest is replaced).
- **`rerun_after` in `installs` (!282).** The one re-run of an installed service that another install asks for (SVC-07, SVC-09 and
  SVC-17/18 after SVC-08) is labelled `rerun_after: SVC-08`, so it no longer looks like a second install.
- **`export_public.py --test-export` (!281).** An export of any commit for a throwaway host; the report's `source.basis` records it.
- **`PLATFORM_INDEX` in the cluster env file (groundwork, not usable yet).** The platform index N is the second octet of every platform address,
  `10.<N>.<vlan_id>.<host>`, so that two platforms on one LAN can each own a `/16` (`platform-address-plan`). This release adds the key (0 to 255, absent
  = 0) and the Python side of the address formula; nothing changes for an existing platform. Terraform and Ansible follow in the next steps; until they
  do, `apply` and `plan` refuse any index other than 0 with `cluster_env_invalid`.
- **Terraform takes the platform index.** Every Terraform root and the `proxmox-compute` module declare `platform_index` (0 to 255, default 0) and build
  every subnet, gateway and guest address as `10.<platform_index>.<vlan_id>.…`; the roles that run Terraform pass `TF_VAR_platform_index` (0 until the
  Ansible step sets it). With 0 every plan is unchanged (an offline golden of 22 plans pins it). Ansible follows next; `apply` and `plan` still refuse
  an index other than 0.
- **Ansible takes the platform index; the host gateway uses it.** A new shared role `platform_address` reads `PLATFORM_INDEX` from the cluster env
  file (an explicit `-e platform_index=` wins) and sets `platform_index` and the prefix `platform_net_prefix` (`10.<N>`). Every bootstrap playbook
  that runs Terraform or the gateway imports it first, and the orchestrators pass `platform_index` to their child playbooks (`sdn-gateway.yml`,
  `svc-01-bootstrap.yml`, the per-service clean-slate runs). `sdn_gateway` builds the gateway address, the masquerade and its no-NAT exclusion, the
  admin rules, the management-VLAN drop, the cross-project isolation set, the OpenBao unsealer scoping, the teardown and the persistent interface
  stanza from the prefix. With 0 every rendered command and file is unchanged (a render golden pins it). The service roles follow next; `apply` and
  `plan` still refuse an index other than 0.
- **The services follow the platform index.** OpenBao, Traefik (including its TLS IP SAN and internal ACME, DNS and PowerDNS
  API addresses), ZITADEL, PostgreSQL (bind address and `pg_hba`), MariaDB, PowerDNS (bind address and API allow-list), the internal resolver
  `10.<N>.20.25`, observability (URLs, Promtail push, Grafana SAN), the mail catcher, Garage, the PKI CA, the consumer roles and the workstation
  route and SSH pattern (`10.<N>.0.0/16`, `Host 10.<N>.*`) all take their addresses from the prefix. Every configurator playbook imports
  `platform_address` and its orchestrator passes the index. With 0 every rendered
  role and playbook is unchanged (a render golden of 57 roles and 10 playbooks pins it). Two platforms on one workstation still need different
  `PLATFORM_DOMAIN`s. `apply` and `plan` still refuse an index other than 0: they accept 0 to 255 together with the check that an installed
  platform's index matches the env file (next step).
- **`PLATFORM_INDEX` is usable.** `plan` and `apply` read the installed platform's shared-services subnet (`GET
  /cluster/sdn/vnets/p20/subnets`) and stop with `platform_index_mismatch` (exit 2, not retryable) when it is not `10.<N>.20.0/24` for the
  cluster env file's index: an installed platform keeps its index, changing it is a reinstall. When the subnet cannot be read although
  the API token is set (and the host is not bare), `apply` stops with `platform_index_unverified` (exit 8, retryable) and changes nothing;
  `plan` and `status` report it as a warning. With that check in place, `apply` and `plan`
  accept `PLATFORM_INDEX` from 0 to 255. `cluster_env_wizard.py --discover` writes `PLATFORM_INDEX`: `--platform-index N`, else the index
  already in the file, else the lowest index whose `10.<N>.0.0/16` this workstation does not route yet; `--json` prints the choice and
  its reason. It refuses a `PLATFORM_DOMAIN` the workstation already resolves through another address. A platform with an index other than 0
  gets its own SSH block and route files on the workstation, and the commands printed in handoff banners carry `-e platform_index=N`; with
  index 0 both are unchanged.
- **`status` checks for a second platform with the same index.** `platform.address_plan` (`index`, `block`, `duplicate_gateway`, `macs`)
  sends three ARP requests on the host's `p20` from and to the platform gateway `10.<N>.20.1` over root SSH (read-only, not `-D`) and
  ignores the host's own interfaces: another MAC answering is `found`, with the warning `address_plan_collision`; no `arping`, no `p20` or
  a failed SSH is `unknown`. The exit code does not change.
- **Documentation of the platform index.** NET-00 states the formula `10.<N>.<vlan_id>.0/24`, what the index means and that two platforms
  on one workstation need two indexes and two domains, and the physical-trunk precondition: when the switch between two platform hosts
  passes the VLAN tags, their VLAN 20 is one layer-2 segment. The README quick start says the same; `docs/TESTING.md` has the live
  acceptance walkthrough (two platforms on one LAN).
- **Opt-in revocation of the installer's host access at teardown.** The platform's clean-slate leaves the installer's API token working on
  the host (another clone may use it) and now says so; `-e platform_clean_slate_revoke_host_access=true` removes the token on the host
  (`pveum user token remove`) and `PROXMOX_API_TOKEN` from the cluster env file. The token's secret is never printed.
- **Adoption preview in `plan`.** Before an upgraded platform's first apply, `plan` shows per service the decision apply will make (`adopt`,
  `reinstall` or `unadoptable`) from the same read-only health checks, and writes nothing (`adoption_preview`; text: `ADOPTION` lines). A
  needed service apply would stop on is also the warning `platform_service_unadoptable`. In local mode, a service apply adopts is no
  longer listed among the installs. See the upgrade notes: preview, back up the guests, then apply.
- **The workstation's route and SSH pin per platform** (`scripts/installer/workstation_network.py`, spec workstation-networking).
  `apply --install-missing` writes the `Host 10.<N>.*` SSH identity pin itself on every run (no sudo; a manual block with that pattern is
  replaced in place and reported; one backup of `~/.ssh/config`), and adds the route `10.<N>.0.0/16` through the least-privileged path:
  NetworkManager (the active profile and `nmcli device reapply`, no sudo, persistent), else the root-owned workstation helper, else one
  announced stop. The result's `workstation` object reports the path. `workstation_network.py apply|status|undo` does the same for an
  operator; `undo` removes only this platform's route and block.
- **The root-owned workstation helper and the one-time setup.** `sudo python3 scripts/installer/workstation_setup.py install` (the one
  announced stop per workstation) installs `/usr/local/libexec/thepudding/workstation-helper` and one sudoers rule for that path alone.
  The helper validates every argument (index 0 to 255, a next hop on a directly connected network outside the platform's block) and
  builds the route itself. Trade-off: any process of that user can then add or remove the platform routes without a password, and
  nothing else. `workstation_setup.py remove` undoes it.
- **The setup wizard warns when the platform route will not survive a reboot** (`workstation_route_not_persistent`: NetworkManager does
  not manage the interface toward the host, so the route comes from the helper).
- **Workstation DNS per platform through a local forwarder** (workstation-networking phase 2). The one-time setup also runs a dnsmasq
  of its own: the binary (`dnsmasq-base` on Debian/Ubuntu) and the unit `thepudding-dns.service`, listening only on `127.0.0.153` with
  `--conf-file=/dev/null --no-resolv --conf-dir=/etc/thepudding/dnsmasq.d`; the distribution's `dnsmasq.service` is never enabled or
  started (it binds port 53 on every address, next to systemd-resolved). After SVC-10, apply has the helper write this platform's
  `/etc/thepudding/dnsmasq.d/thepudding-<N>.conf`
  (`server=/<domain>/10.<N>.20.25`) and, only once `127.0.0.153` answers for the platform, `/etc/systemd/resolved.conf.d/thepudding-<N>.conf`
  (`DNS=127.0.0.153`, `Domains=~<domain>`). Two platforms on one workstation each reach their own server. `workstation.dns` reports it;
  `workstation_dns_conflict` names a foreign global DNS drop-in, `workstation_dns_legacy_file` an earlier release's own one. The helper
  validates the domain and accepts only `10.<N>.20.25` as the server; it writes only the two `thepudding-<N>.conf` files.
- **The platform's clean-slate undoes its workstation part** (workstation-networking phase 3): its last step runs
  `workstation_network.py undo` for its platform on the control node (the route by the path it was added with, the SSH pin, the
  DNS files; never another platform's) and reports what it removed and left. A failure there is a warning, not a failed teardown.
### Changed
- **Releases are exported from `origin/main` or a tag only (!281).** An `--out` export refuses (exit 3, `refused_source`) unless the commit
  equals `origin/main` and `origin/main` equals the remote's `main` (read-only `git ls-remote`), or `--ref` names a tag. The release job
  exports `--ref "$CI_COMMIT_TAG"`. `--check` is not restricted.
- **CI runs every Ansible test (!280).** The tests find `ansible-playbook` through `THEPUDDING_ANSIBLE_PLAYBOOK`, next to the running Python,
  or `PATH`, and never skip for a missing binary where `THEPUDDING_REQUIRE_ANSIBLE=1`; pytest names every skip with its reason (`-rfs`).
  `pytest:installer` went from 95 skipped tests to 17 (busybox `httpd`, a Docker daemon, the `docker compose` CLI).
- **`sudo` and `iputils-arping` are prerequisites of the Proxmox host.** The host gateway runs `sudo` on the host and `status` runs
  iputils `arping` there; a host installed from the Proxmox ISO has neither. The README quick start and the skill name both, and
  `cluster_env_wizard.py --discover` checks them over SSH right after root access: if one is missing it stops before writing anything and
  prints one command (`ssh root@<host> 'apt-get install -y sudo iputils-arping'`, only what is missing).
- **The setup wizard installs the host prerequisites itself.** When `sudo` or `iputils-arping` is missing, `cluster_env_wizard.py
  --discover` installs exactly the missing ones over its root SSH (non-interactive, `--no-install-recommends`, no upgrade, a bounded
  dpkg lock wait and run time), checks again and reports it: `host_prerequisites` in the `--json` result (`missing`, `installed`,
  `replaced`, `refreshed`, `warnings`, `action`). `iputils-arping` replaces Debian's `arping` package where it is installed; the
  wizard says so first. The package lists are refreshed once only when the install shows a stale index ("Unable to locate package",
  no installation candidate, or a 404 on a fetch). The wizard never changes the host's repositories: a 401 from the Proxmox enterprise
  repository is the warning `package_repository_unauthorized`. `--no-install-prerequisites` keeps the previous stop and its command.
  With `--json`, a failure now also prints one JSON document (`error`: `code`, `message`, `command`, `context`): codes
  `host_prerequisites_missing`, `host_prerequisites_install_failed`, `discover_failed`. The wizard's SSH runner no longer raises on
  its 900 s timeout (exit 124).
- **The five registry rows of the old throwaway platform are decommissioned** (`decommissioned_date: "2026-12-13"`) in
  `infra/platform-foundation/projects.yaml`. Their VLANs leave the served set; the N = 0 Terraform golden changes only in the registry
  content hash.
- **Apply never asks for a password.** The workstation route no longer goes through the `platform_devmachine` role with
  `become` (and `--ask-become-pass` in a terminal); `workstation_route_missing` now gives the one-time workstation setup as its command
  and `context.workstation_steps: "route: <path>"`, and `workstation.route.manual` names the route as one manual command.
  `--no-prompt` and `PUDDING_NONINTERACTIVE=1` are still accepted and change nothing.
- **`platform_devmachine` has no APPLY mode any more** (owner decision 2026-12-14): `-e devmachine_apply=true` no longer adds a route,
  writes an ifupdown file or the SSH block; the role only prints them. `workstation_network.py` writes the route and the pin.
- **`workstation_dns_missing` gives the one-time setup (or `--install-missing`) as its command**, and the SVC-10 banner names the
  forwarder's files and `workstation_network.py apply`. The global drop-in `platform-dns[-<N>].conf` is no longer printed or written
  (MR !264's `workstation_dns.py` command is gone): two platforms' global servers share one list, so the wrong one could answer.
  `cluster_env_wizard.py --discover` reads the forwarder's files when it checks whether another platform routes the domain.
### Fixed
- **The project teardown removes the project's whole KV tree `secret/proj-<slug>/` (release blocker).** The notes example's deploy
  writes `secret/proj-<slug>/first-user` (`--generate-password`), which the teardown did not remove, so its residue gate failed
  closed after a deploy (AC-12 run 6). Every record under the tree is now removed, all versions (`kv metadata delete`), with an
  exact tree match (`proj-notes/` never reaches `proj-notes2/`); `secret/proj-shared-*` is never touched, and a slug `shared` or
  `shared-*` is refused (`project_kv_tree_refused`). The notes example's README lists everything `deploy.py` writes and what the
  teardown removes or keeps, and why.
- **The platform teardown removes a half-installed service, and its empty-platform check counts every guest of the platform
  (release blocker).** A service whose install started but never finished (a start marker, no generated inventory) was not
  discovered, so its own clean-slate never ran: in AC-12 run 6 SVC-06 stopped inside its backing-DB child and the backing SVC-01 guest
  stayed on the host while the check passed, because it counted only the discovered services' guests. A start marker now discovers the
  service too (as in the project teardown, !278). The check reads every guest on the host (`pvesh`, read-only) and counts each guest
  with the platform tag `thepudding-n<N>`, plus each guest with a VMID of one of the platform's services (for guests created before the
  tag existed).
- **The teardown of a service that stopped before its first apply no longer fails on `terraform state rm` (!285).** When the
  service's Terraform root has neither `.terraform/` nor `terraform.tfstate` on this clone, it holds no state this clone created, and
  `terraform state rm` there failed with "Backend initialization required" (AC-12 run 6: SVC-06 stopped inside its backing-DB child,
  so its own root was never initialised). The step is now skipped with an INFO line; the guest itself is still destroyed on the host.
- **SVC-06's backing database and the SVC-01 handoff get the OpenBao admin token (!279).** apply strips `OPENBAO_ADMIN_TOKEN` from an
  install's environment, but SVC-06's backing-DB child and `svc01_handoff` read only the process environment. The handoff's credential
  probe then always failed and its banner said `not written` although the record was there; with the stdin form it waited on a terminal
  (AC-12 run 5). Both now use the token resolved from the cluster env file.
- **`secrets` is `created` on a first apply (!282).** Its steps never reported a change, so a first apply said `reused`. They now take it
  from the onboarders' check-then-write tasks; a re-run still says `reused`.
- **The hello deploy's manifest check no longer needs `~/venv/devinfra/bin/python` (!280):** `hello_workload_python`, same default.
- **A project teardown skips what was never there, from the platform's own evidence.** After an apply that stopped right after
  `platform-foundation`, the consumer clean-slate stopped at the user-manager teardown of the manifest's `sso`: ZITADEL and OpenBao were
  never installed, and the child tried to reach a guest that never existed. `scripts/installer/teardown_scope.py` now decides per step
  from the markers of the platform services (fix MR !264), the registry and the project's own inventories and local Terraform state:
  a service never installed (no start marker, no inventory) is skipped with its reason; a partially installed one (start marker, no
  completion) is torn down with "not there" tolerated, or skipped when none of its guests answers; an installed one is always torn
  down, so unreachable stays a failure in strict mode. A slug that is not in the registry has nothing remote, and a project guest
  without inventory or state was never created. The final report says what was skipped and why.
- **A failed child teardown is diagnosable without showing a secret.** The user-manager, organization and object-storage teardowns run
  as child playbooks whose output is hidden by `no_log`; a failure read only "The command exited with a non-zero return code".
  `scripts/installer/child_failure.py` now summarises the hidden output: the failed task, `FAILED` or `UNREACHABLE`, the delegated
  host, the exit code and the error text, every secret value redacted (the secrets reach it on stdin, never on a command line). The
  object-storage failure no longer prints the raw tail of the child's output.
- **Apply waits until NetworkManager has applied the workstation route.** `nmcli device reapply` returns before NetworkManager has applied
  the route: it restarts DHCP and commits the IPv4 configuration, the static route with it, after the new lease (on the owner's
  workstation 21 ms later, journal of AC-12 run 2). Apply probed the route once, at once, and stopped with `workstation_route_missing`
  and the one-time setup as the remedy, which does not help. Apply now waits, at most 30 s, until the device's `IP4.ROUTE` lists the
  route and `ip route get` of the VLAN's gateway goes via the Proxmox host; the route report gains `applied` and `waited_seconds`. On a
  timeout it stops with exit 2 `workstation_route_not_applied`, names the stage (NetworkManager did not list the route, or the kernel
  still prefers another route) and gives read-only diagnosis commands, not the setup. When the route is added and applied but another
  route still wins, the remedy is the diagnosis as well.
- **The platform teardown also removes `~/.ssh/known_hosts.d/thepudding-<N>.old`**, the backup that `ssh-keygen -R` leaves beside the
  platform's known_hosts file, with the old host keys of its guests.
- **A teardown cleans up whatever an apply left, not only a complete install.** The project clean-slate stopped, in strict mode, at "Delete the
  Workload_AppRole" when the apply had stopped before STEP 3: the `approle/` auth method was never enabled, and OpenBao answers a delete below it
  with `Code: 404 ... no handler for route`. That and every other "not there" answer (`No value found at`, `does not exist`) now counts as already
  removed, in `openbao_workload_approle` and `openbao_project_onboard` (teardown), `consumer_clean_slate` (bridged and DB credential records) and
  `svc06_clean_slate` (the provision token of a ZITADEL install that never stored one). Any other error (403, a sealed or unreachable OpenBao, a
  missing container) still fails in strict mode. A test runs the real clean-slate after a run that stopped at each consumer step, and
  `tests/installer/test_delegated_connection_vars.py` and it now run in the release gate (`THEPUDDING_REQUIRE_ANSIBLE=1`, no silent skip). Found in
  AC-12.
- **Consumer apply no longer stops in STEP 2 on an undefined fact.** Since the platform fallbacks were removed (`a1b9f32`), the composed
  OpenBao onboarders (`openbao_project_onboard` in STEP 2, `openbao_workload_approle` in STEP 3) failed with
  `'openbao_onboard_self_connection' is undefined`, at any platform index (found at N = 1 in AC-12, reproduced offline at N = 0 too).
  Ansible templates a delegated task's connection vars in the delegated host's context, where the controller's facts do not exist, so
  the delegation target built from `platform_net_prefix` was undefined there and the run-in-place branch was taken. The primary's address
  (`consumer_openbao_primary_host`, `consumer_cs_openbao_primary_host`) now reads the index from the controller explicitly
  (`hostvars['localhost']`), and `consumer_bootstrap` and `consumer_clean_slate` stop with `platform_index_unresolved` when the
  controller has none. An offline ansible-core run of the real STEP 2 and STEP 3 at N = 1 and N = 0, and a scan of every `delegate_to`
  task, guard it.
- **The static inventories name no maintainer machine and use the right Python** (F-TP-22, F-TP-23). The Proxmox host in
  `ansible/inventory/proxmox-hosts.yml` is now the neutral label `pve-host` (Ansible output named the maintainer's node on every cluster),
  and `localhost` in `ansible/inventory/localhost.yml` runs under the Python that runs `ansible-playbook` (`ansible_playbook_python`), not
  the first `python3` on `PATH` (a project's virtualenv in one run). The documentation no longer names the maintainer's node either.
- **`apply` no longer waits on a sudo password prompt when an agent runs it** (F-TP-19). With `--format json` the launcher never asks for a
  password and never adds `--ask-become-pass`, whether stdin is a terminal or not; `--no-prompt` and `PUDDING_NONINTERACTIVE=1` do the same
  in text mode. Without a prompt the install playbooks get stdin from `/dev/null`, and a missing sudo ends in `workstation_route_missing`
  (exit 2) with `context.workstation_steps`. Text mode still asks once, but only when stdin **and** stderr are terminals: a script that
  parsed text output and relied on the prompt under a pseudo-terminal now needs both.
- **A fresh installation no longer inherits the maintainer's projects** (F-TP-21). The public release is now built by an allowlist export
  (`scripts/release/export_public.py`): the project registry ships as `projects: []` and the host-index ledger with the platform VLAN 20 block only, so a
  fresh platform serves no foreign project VLAN and its first project gets VLAN 100. A CI job builds and tests the export on every release tag.
- A manifest with `sso.default_role: false` no longer fails at the end of apply with `handoff_write_failed`. The handoff schema now accepts `false` for `services.sso.default_role` and the handoff states it (F-TP-25).
- A handoff that cannot be written because it does not match its schema is reported with `retryable: false` and an operator remedy (`context.path` names the schema path); an I/O failure stays retryable.
- **The missing-route remedy asks for the platform's `/16` unless a route really overlaps it.** The route check now also reads the routes that
  cover the VLAN gateway (`ip -j route show match`). Only a covering route other than the default route and the Proxmox host's (often a VPN) counts as
  an overlap and gets the VLAN's `/24`; a workstation with only a default route gets `sudo ip route add 10.<N>.0.0/16 via <host>`. Before, every
  missing route was reported as an overlap and the remedy was always the `/24`. Found in the platform-address-plan live acceptance.
- **`mutated` is true when apply changed something before it stopped.** An install the launcher ran (whatever its outcome) or a local
  registration it wrote now sets `mutated`, at every exit code; before, only the playbook's own record counted, so a run that installed the
  prerequisites and then stopped with `workstation_route_missing` (exit 2) or `platform_service_unreachable` (exit 8) said `mutated: false`.
  An error raised after installs also reports them in `installs`.
- **Release blocker: the first project of a fresh release no longer breaks the registry.** The registration wrote a block-style row as text after the
  export's `projects: []`, which is invalid YAML, so the next run of apply died with a traceback. The registry is now updated through a YAML-aware
  step that handles every valid form of `projects.yaml` (`projects: []`, `projects:`, a block or flow list, other keys after it): it keeps the
  comments and style where it can, checks the result by parsing it again, and otherwise writes the mapping out again. This also covers `register`
  in GitLab mode. Found in the platform-address-plan live acceptance.
- **Release blocker: an unreadable registry stops apply with an error code, not a traceback.** When `projects.yaml` or `host-indices.yaml` is not
  valid YAML or has the wrong shape, local-mode `apply` and `plan` now exit 2 with `registry_unreadable` (`context.path` names the file, the remedy
  says how to repair it) and change nothing; the registry update is computed before the first file is written.
- **Release blocker: a failed install no longer counts as installed.** A service install that failed after Terraform had written its generated
  inventory left the file that apply took as proof of a finished install, so a resumed `apply --install-missing` skipped the broken service and the
  next one failed (SVC-07 without its admin token). Every service bootstrap now writes a completion marker
  `ansible/inventory/<service>.installed.json` as its last step, and only the marker means "installed" (apply, its preflight, `plan`, `status`). An
  inventory without a marker is a partial install: `plan` and `status` warn with `platform_service_partial`, and `apply --install-missing` runs its
  bootstrap again on the existing guests. The clean-slate removes the marker with the inventory. Found in the platform-address-plan live acceptance.
- **Release blocker: OpenBao gets the platform's own addresses on a platform with `PLATFORM_INDEX` other than 0.** The SVC-07 bootstrap runs
  `openbao.yml` with `--tags install,init` (and prints the onboarding command with `--tags onboard`); the `platform_address` import had no tag, so
  Ansible skipped it and every OpenBao address fell back to `10.0.x.x`. The unsealer then failed to bind `10.0.20.11:8200` on an N = 1 platform. Both
  imports are now tagged `always`; a test runs `--list-tasks` for every tagged call it finds in the roles and playbooks. Found in the
  platform-address-plan live acceptance.
- **Release blocker: no role falls back to the N = 0 addresses any more.** 153 `platform_net_prefix | default('10.0')` and 40
  `platform_index | default(0)` in the Ansible roles, templates and playbooks are removed (the `platform_address` resolver keeps "absent
  `PLATFORM_INDEX` = 0"). A role run without the platform index now stops instead of rendering the other platform's addresses, as the OpenBao
  unsealer did on an N = 1 platform. Every play the installer runs imports `platform_address` first, so an installed platform with index 0
  renders exactly as before (the N = 0 golden is unchanged).
- **Release blocker: a role run without the platform index stops with `platform_index_unresolved`.** Every role that builds a platform
  address or passes the index on now depends on `platform_address_required`, which checks `platform_index` and `platform_net_prefix` (tagged
  `always`, so it runs under `--tags` too) and otherwise fails with `platform_index_unresolved` and the remedy (import `platform_address` first, or
  pass `-e platform_index=N`) before the role does anything. `platform_address` runs the same check on its own result. A lint test keeps new
  `default('10.0')` and `platform_index | default(...)` fallbacks out of `ansible/`.
- **Release blocker: the handoff's `platform:` section names this platform's services.** On a platform with `PLATFORM_INDEX` other than 0 the
  handoff named the N = 0 platform's ingress, DNS, Prometheus, Loki and SMTP (`10.0.20.x`), and its read-only probes connected to those
  addresses; `deploy` takes the platform block and the health-check ingress from it. The handoff write now passes `--platform-index` to the probes
  and `platform_index` in the run record. Neither has a default any more: `consumer_handoff_facts.py probes` without `--platform-index` exits 3 with
  `platform_index_missing`, and a run record without it is `handoff_write_failed` with reason `platform_index_missing` (not retryable). The Python
  helpers that build addresses (`netfoundation.derivation`, `route_check`, `consumer_install`, `platform_isolation`, `consumer_handoff_facts`,
  `consumer_derivation.consumer_db_host_ip`) take the index or prefix without a default, and a lint test keeps such defaults out. Found in the
  platform-address-plan live acceptance.
- **Release blocker: the workstation DNS step never overwrites another platform's file.** SVC-10 printed a `tee` that replaced
  `/etc/systemd/resolved.conf.d/platform-dns.conf`, the file another platform's DNS may live in. The step now comes from
  `scripts/installer/workstation_dns.py`: `platform-dns.conf` for `PLATFORM_INDEX` 0 and `platform-dns-<N>.conf` for any other index, a first line
  that names the platform, and a guard that leaves a file of another platform as it is and says so (this platform's own file, or one from an
  earlier release that names its domain, is updated). The command contains no backslash, so it survives Ansible's JSON output. Found in the
  platform-address-plan live acceptance.
- **Release blocker: a missing workstation DNS step is `workstation_dns_missing`, not an unreachable ZITADEL, and every failed apply names
  its cause.** The preflight now resolves `auth.<domain>` on the control node before the health check. When the name does not resolve (or the
  check through it fails), it checks ZITADEL once more straight through this platform's ingress (`curl --resolve`): if that answers, apply exits 2
  with `workstation_dns_missing`, `context.workstation_steps: dns` and this platform's DNS step as `remedy.command` (from
  `workstation_dns.py`, so the step is in the JSON result and not only in the SVC-10 log); if it does not, ZITADEL itself is unreachable (exit
  8). A non-zero exit never has an empty `errors` list any more: exit 8 used to report its cause only in `closure`. The DNS step's ownership
  check now looks for the platform's own `Domains=~<domain>` line, which keeps the command short enough for a remedy. Found in the
  platform-address-plan live acceptance.
- **Release blocker: the workstation's DNS step is in the JSON result.** After an `apply --install-missing` that installed SVC-10, the result
  carries `workstation_steps` with the DNS step (`step: dns`, `command`, `path`, `description`), so an agent that reads only the JSON sees it;
  before, it was printed only in the SVC-10 Ansible log. Found in the platform-address-plan live acceptance.
- **Release blocker: the notes example deploys from a release without `.git`.** GitHub offers a source archive for every tag, and a tree
  unpacked from it is not a git work tree, so `deploy` stopped with `context_not_git` and a remedy that named `--no-git`, which
  `examples/notes-app/deploy.py` did not accept. `deploy.py` now takes `--no-git` and passes it on, and the remedy names only that flag, which both
  entry points accept. Found in the platform-address-plan live acceptance.
- **Release blocker: the notes example never waits on a password prompt nobody can answer.** Without a terminal and without
  `NOTES_USER_PASSWORD`, `examples/notes-app/deploy.py` waited on `getpass` (it reads `/dev/tty`) after the deploy, for as long as the caller
  let it (25 minutes in the live acceptance). It now decides before it deploys anything: no terminal and no password is exit 2 with
  `user_password_missing` and a remedy. For agents, `--generate-password` generates a password that meets the policy and stores it in OpenBao at
  `secret/proj-<slug>/first-user` (field `password`) before the user is created; it is never printed, and the result names it in `password_ref`.
- **No code falls back to index 0 any more.** `zitadel_app_user.openbao_primary` and `consumer_deploy.platform_block_of` take the index from
  the cluster env file (`PLATFORM_INDEX`; absent = 0 is the legacy case of an env file written before the key existed), never from a code default.
  The lint test now also refuses a literal index 0 passed to an address function and an `... else 0` or `... or 0` that stands in for an index.
- **The setup wizard refuses a domain another platform already routes.** A platform's DNS drop-in is recognised by the domain it routes (until
  the per-platform workstation setup replaces it), so `cluster_env_wizard.py --discover` now also refuses a `PLATFORM_DOMAIN` whose parent or
  subdomain another platform's drop-in sends to another server, not only the same domain.
- **Release blocker: an upgraded platform's healthy services are adopted, not reinstalled.** A platform installed by v0.21.0 or earlier has
  generated inventories and no completion markers. `apply` now adopts each such service after its read-only health checks and writes the marker
  itself; an unhealthy one is reported with `platform_service_unadoptable` and never reinstalled automatically. An install this clone started (the
  launcher's new start marker `<service>.install-started.json`) is still finished on resume. An upgrade from a v0.21.0 state runs zero bootstraps.
- **Release blocker: a teardown no longer leaves the guests' host keys behind.** Each platform keeps its guests' SSH host keys in its own file
  `~/.ssh/known_hosts.d/thepudding-<N>`: `known_hosts_refresh` and the clean-slate roles write there, the managed `Host 10.<N>.*` block of
  `~/.ssh/config`, the inventories' `ansible_ssh_common_args` (`ansible/inventory/group_vars/all.yml`) and the launcher's own ssh calls name it.
  The platform's clean-slate removes the file and the entries an earlier release wrote for `10.<N>.*` into `~/.ssh/known_hosts`, so a reinstall
  with new host keys at the same addresses meets no stale key. Found after the platform-address-plan live acceptance (ten guests' keys stayed).
- **`workstation_setup.py migrate-legacy-dns`.** Moves an earlier release's global resolved drop-ins (`DNS=` with a `~` routing domain, for example
  `citadel-lab-dns.conf`) to `/root/thepudding-dns-backup/` and restarts systemd-resolved, but only when every domain its server still answers is
  already served by the forwarder on `127.0.0.153` and the platform's `thepudding-<N>.conf` files exist; otherwise it stops with the reason and the
  helper command that fixes it, and moves nothing. It puts the files back when resolved does not restart or the forwarder stops answering. It
  replaces the hand-typed `mv` of the AC-12 precondition in `docs/TESTING.md`, which ran even when an earlier step had failed (run from the wrong
  directory) and left the workstation without DNS for that platform. The precondition's steps are now one block each, each followed by what to check
  before going on, and step (1) stops when it is not run from the clone.
### Upgrade notes
- **Breaking (role variables, !279):** the `*_tf_env` dicts no longer carry `TF_VAR_proxmox_api_token`; the token is the role default
  `<prefix>_tf_proxmox_api_token` (for example `svc01_tf_proxmox_api_token`). An override of a `*_tf_env` dict that sets the token must set
  that variable instead.
- **Breaking (behaviour, !279):** a task that used to run with an empty token and fail softly (for example a probe with
  `failed_when: false`) now stops with `secret_missing: <NAME> is empty`. Set the token (process env or the cluster env file) before an
  apply or a teardown.
- **Breaking (release tooling, !281):** `export_public.py --out` refuses a branch or a stale `origin/main` (exit 3). Use `--test-export` for
  a test export.
- **An earlier release's workstation DNS drop-in** (`/etc/systemd/resolved.conf.d/platform-dns.conf`, `platform-dns-<N>.conf`) is
  reported by apply with its removal command once the forwarder's files work (`workstation_dns_legacy_file`). A global drop-in of
  another platform or tool that sets `DNS=` to another address is reported as `workstation_dns_conflict`: systemd-resolved may send
  this platform's domain there and accept its NXDOMAIN, so move that platform to the forwarder as well. For a workstation with a
  v0.21.0 platform, `docs/TESTING.md` (AC-12, the precondition) gives the commands: the one-time setup, the platform's two files
  through the helper (only for a domain its server still serves: an SOA check per legacy file), the legacy drop-ins moved to
  `/root/thepudding-dns-backup/` by `workstation_setup.py migrate-legacy-dns` (with a one-line rollback), and the checks.
- **`-e devmachine_apply=true` is gone.** A script that ran `platform-bootstrap.yml -e bootstrap_scope=devmachine -e devmachine_apply=true`
  to set up the workstation runs `~/venv/devinfra/bin/python scripts/installer/workstation_network.py apply --cluster-env <file>` instead.
  Route files an earlier release wrote under `/etc/network/interfaces.d/sdn-route-*.cfg` stay as they are; remove them by hand if the
  new path handles the route.
- A command that limited a run to the Proxmox host by its inventory name now uses `--limit pve-host`.
- **Earlier releases (v0.1.0 to v0.21.0) shipped the maintainer's project registry rows and host-index rows.** A platform installed from one of them
  configured gateway networks for projects that do not exist on it, and its first project got a VLAN above those rows. If you cloned an earlier release:
  keep the rows of the projects **you** created in `infra/platform-foundation/projects.yaml` and `host-indices.yaml`; delete only rows you did not create
  and that have no guests on your cluster (`plan` lists the VLANs it sees); never reuse a VLAN id that a live project holds. A clone that never applied a
  project can take the new, empty files as they are.
- **The public release no longer contains the maintainer's material:** specs, steering and decisions (`.kiro/`), the planning documents, the example
  project roots and the tests that depend on them. Links to them in the documentation are plain text now. The offline suites in the release are the
  tests that do not need those fixtures; `AGENTS.md` names the four suites.
- **Example renamed:** the full example manifest is now `docs/examples/consumer-manifests/full-acmefleet.yml` (slug `acmefleet`), with its handoff.
  Example project names in the documentation changed the same way.
- **`services.sso.default_role` can now be `false`** in the handoff (the manifest removed the platform-owned default-role grant). `null` still means the manifest left the default role untouched. A reader must accept a role key, `null` and `false`. The handoff `schema_version` stays 1: no earlier release could write a file with `false`.
- If you patched your clone's `consumer-handoff.schema.json` to accept `false` (as the CITADEL project did), you can drop the patch with this release.
- **A platform installed by an earlier release has no completion markers.** The first `apply` after the upgrade adopts each of its
  services: it runs the service's read-only health checks (OpenBao initialised and unsealed, ZITADEL healthy through the ingress, the DNS zone
  answers, Traefik answers, the root CA is valid, Garage, Prometheus, Loki and the mail catcher answer) and writes the marker without running
  the bootstrap again. A service that fails a check is reported with `platform_service_unadoptable` (exit 8, when the manifest needs it) and is
  never reinstalled automatically: fix it and run apply again, or run its bootstrap knowingly (the remedy's command). `plan` and `status`
  list such a service as `platform_service_legacy` until it is adopted. **Upgrade in this order:**
  1. **Preview:** run `plan` with your manifest. Its `adoption_preview` (text: the `ADOPTION` lines) shows per service what apply will do:
     `adopt`, `unadoptable` (with the failed check) or `reinstall`; it runs the same health checks as apply and writes nothing. Fix every
     service marked `unadoptable` that apply would stop on (`blocks_apply`) and run `plan` again until none is left.
  2. **Back up the guests:** on the Proxmox host, `vzdump <vmid> --mode snapshot --compress zstd --storage <storage>` for each platform
     guest (`pct list` and `qm list` name them), so a wrong adoption or a later failure can be rolled back with `pct restore` / `qmrestore`.
  3. **Apply:** run `apply`. It adopts what the preview showed as `adopt`, without a bootstrap.
- **Breaking (Python helpers):** the address helpers take the platform index without a default: `netfoundation.derivation`
  (`platform_prefix`, `platform_block`, `subnet_cidr`, `gateway_ip`, `host_ip`), `route_check` (`gateway_address`, `evaluate`, `check`),
  `consumer_install` (`platform_range`, `route_remedy`), `platform_isolation` (`project_vlan_cidrs`, `isolation_state` take the prefix),
  `consumer_handoff_facts` (`endpoints`, `platform_view`, `probe_platform`), and `consumer_derivation.consumer_db_host_ip(vlan_id, host_index,
  platform_index)` (an exception to the additive-only rule for public signatures). `zitadel_app_user.openbao_primary(env_file)` needs the env
  file, and `consumer_deploy.platform_block_of(env)` takes the cluster env mapping instead of the handoff. The constants
  `zitadel_app_user.OPENBAO_PRIMARY` and `consumer_install.PLATFORM_RANGE` are removed. A script that imports them passes the index of its
  platform (from `cluster_env.resolve_platform_index`).
- **Guest host keys move to a per-platform file.** A guest's key that an earlier release recorded in `~/.ssh/known_hosts` stays there until
  the platform's next clean-slate, which removes the `10.<N>.*` entries; the next install records the keys in `~/.ssh/known_hosts.d/thepudding-<N>`.
  A managed `~/.ssh/config` block written by an earlier release lacks the `UserKnownHostsFile` line; the next run of the workstation step
  rewrites it, and Ansible and the launcher name the file themselves meanwhile.
## [0.21.0] — 2026-12-11
A coding agent can now build an app in its own repository and deploy it on The Pudding: the manifest lives in the app's repository,
the new `deploy` action ships the app's own Compose project to its guest with the platform's values wired in, and the Agent Skill
`skills/thepudding/` teaches an agent the whole loop. Verified live from a bare cluster with every command run from a separate app
repository (`.kiro/specs/agent-skill/validation.md`); the skill has not yet been tried by a fresh agent.
### Upgrade notes
- **The handoff's refresh command changed.** `services.secrets.credential.refresh.command` is now `<apply-command> refresh-credential
  --manifest <manifest> --cluster-env <cluster-env-file>`. A handoff written by an earlier release still names `--slug <slug>`, which
  never worked; run apply once to rewrite it, or use the new form.
- Nothing else changes for a manifest inside the clone. To move a manifest to the app's repository, pass its new path to every
  command; the first apply from there replaces the clone's copy when the clone's copy is unchanged since the last apply.
- To use the skill, copy or link `skills/thepudding/` into the agent's skills directory and export `PUDDING_HOME` and
  `PUDDING_CLUSTER_ENV`.
### Known issues
- The first apply reports `secrets` as `reused` although it created them (WS-C78).
- The consumer clean-slate cannot finish once the platform services are gone; tear projects down before the platform (WS-C81).
- The workstation reaches the platform over `10.0.0.0/16`; a VPN or other route over that range makes the platform unreachable
  (`deploy` reports `ingress_unreachable`).
- `deploy` creates no app users: an app that needs sign-in needs a user created in its organisation (the notes app's `deploy.py`
  does this for `demo`).
### Coding agents: build and deploy an app from its own repository (agent-skill, WS-C82)
- **The manifest may live outside the clone**, for example `thepudding/consumer-manifest.yml` in the app's repository. `apply` copies
  it into the clone (the clone keeps the registry, the Terraform roots and the state) and writes `consumer-handoff.yml` beside it;
  `plan`, `status` and `refresh-credential` run on a private snapshot and never touch the clone's copy. A clone copy edited after the
  last apply stops apply with `manifest_source_conflict` (exit 2). Commands in results name absolute paths for such a manifest. A
  manifest inside the clone behaves as before.
- **New action `consumer_apply.py deploy --compose <file>`**: copies the app's own Compose project to the workload guest (only files git
  tracks or does not ignore), adds the platform's values in an override (`compose.pudding.yaml`: the rendered secrets file, the public
  sign-in and bucket values, the CA, the platform DNS; the app's own file wins on every key), starts it with Docker Compose, restores
  the previous copy if the start fails, waits for the health path through the ingress, and updates the handoff. Result schema
  `scripts/installer/consumer-deploy-result.schema.json`, its own error codes, no secret value in its output.
- The notes app's `deploy.py` now uses `deploy` with `examples/notes-app/compose.yaml`; the quick start command is unchanged.
- **Agent Skill `skills/thepudding/`** in the open Agent Skills format: the loop from the app's repository (manifest, validate, plan,
  apply, handoff, Compose file, deploy, status), with reference files generated from the AI guide by `scripts/docs/skill_refs.py`. A
  test checks that every command, flag, exit code and code it names exists.
- **`AGENTS.md`** at the root for agents that work on The Pudding itself: setup, the CI's checks, how changes are made, the live-run rules.
- Fix: the AI end-to-end harness gave the agent under test the whole `examples/notes-app/` (with the finished manifest and deploy
  tool); it now gives only `app.py` and `Dockerfile`, as decision TM-10 states.
- Fix found live: with an outside manifest the playbooks got the cluster env file as an absolute path and the prerequisites failed;
  they now get it relative to the clone.
- **Fix: the handoff's refresh command.** `services.secrets.credential.refresh.command` was `<apply-command> refresh-credential --slug
  <slug>`, which the launcher never accepted (exit 2). It is now `<apply-command> refresh-credential --manifest <manifest>
  --cluster-env <cluster-env-file>`; a test runs it through the launcher's parser. The apply reference's trust model now describes
  `--install-missing` as it works (local mode only, under the lock, bounded), and its stale "spec conflict" note is gone.
- Verified live on a throwaway cluster from a bare host, every command run from a separate app repository: apply exit 0 (eight
  installs), `deploy` exit 0 (healthy; an ignored `.env` stayed on the workstation), a second deploy and a second apply changed
  nothing, `status` all `converged`, the app's database and bucket checks and a browser sign-in passed, the conflict guard refused an
  edited clone copy (`.kiro/specs/agent-skill/validation.md`). Not verified live: a fresh agent using only the skill (later), GitLab
  mode with an outside manifest, and deploy's failure paths.
## [0.20.0] — 2026-12-10
One developer on one workstation now goes from a bare Proxmox host to a running, signed-in example app with three commands: the
discovery wizard, `apply --install-missing` and the notes app's deploy tool. Local mode (the new default) registers the project in the
clone and installs the platform services the manifest needs; GitLab mode keeps the v0.19.0 team flow. Verified live on a throwaway
cluster from a bare host in a fresh clone (`.kiro/specs/quick-start-simplification/validation.md`).
### Upgrade notes
- **A cluster env file without `REGISTRATION_MODE` is now local mode.** A cluster shared by a team must set `REGISTRATION_MODE=gitlab`
  before the next apply, or apply registers projects in the clone instead of through a merge request.
- **The first local-mode apply on a file without an API token replaces the host's token of that name.** Every other clone or env file
  that used the old token must copy the new `PROXMOX_API_TOKEN` line.
- The platform prerequisites no longer need `PROXMOX_ADMIN_PASSWORD` (they use root SSH); you can remove it from cluster env files.
- The sample app moved from `tests/e2e/sample-app` to `examples/notes-app/`.
### Known issues
- The first apply reports `secrets` as `reused` although it created them (WS-C78).
- The consumer clean-slate cannot finish once the platform services are gone; tear projects down before the platform (WS-C81).
- The workstation reaches the platform over `10.0.0.0/16`; a VPN or other route over that range makes the platform unreachable.
### Local mode: one apply from a bare Proxmox host (consumer-local-mode, ADR-0032 amendment)
- New cluster env key `REGISTRATION_MODE`: `local` (default, one developer and one workstation) or `gitlab` (a team; the v0.19.0
  behaviour, unchanged).
- In local mode `apply` registers a new slug in the clone (registry row, host-index rows, `_TEMPLATE/` copy, uncommitted) with a VLAN
  above every id in the registry and every project VNet on the cluster, and adds missing host-index rows. A VLAN whose guests belong to
  another slug stops the run (`vlan_in_use`, exit 2) before anything is written. `register` does the same locally.
- `apply --install-missing` installs what the manifest needs first: the platform prerequisites (the PVE identity only without an API
  token; one `10.0.0.0/16` workstation route), then the missing services in the proven order, plus DNS and PKI for `expose` or `sso`,
  with SVC-08's re-runs. Time limit per install (`--install-timeout`, 2700 s), resume by running the same command, `installs[]` in the
  result. `plan` in local mode lists what apply would register and install.
- Verified live from a bare cluster in a fresh clone: one `apply --install-missing` for `database`, `secrets`, `workload` and `expose`
  installed six times and applied the project in 774 s; a second run installed nothing (`.kiro/specs/consumer-local-mode/validation.md`).
  The first run without an API token and `sso` and `object_storage` through it were verified later by the quick-start run below. Not
  verified live: adding the workstation route.
- **Behaviour change:** a cluster env file without `REGISTRATION_MODE` is now local mode. A team cluster sets `REGISTRATION_MODE=gitlab`.
- The AI guide allows an agent to use `--install-missing` in local mode.
### Quick start: from a bare Proxmox host to a signed-in user (quick-start-simplification)
- `cluster_env_wizard.py --discover --host <ip> --domain <domain>` reads the Proxmox instance over root SSH and writes a complete
  local-mode cluster env file without questions. It asks for the root password once only when the host does not accept your SSH key,
  installs the key with it and keeps nothing. `ADMIN_SOURCE_CIDR` is the workstation's /32. It downloads the newest Debian 12 standard
  template when the host has none (`--no-template-download` stops instead).
- The platform prerequisites need no admin password: the PVE identity is created with `pveum` over root SSH. In local mode, a file
  without an API token gets a new one. **This replaces the host's existing token of that name**, so other clones must copy it.
- The notes app moved from `tests/e2e/sample-app` to `examples/notes-app/` (slug `notes`: database, secrets, sso, object storage,
  workload, expose). `examples/notes-app/deploy.py` deploys it to its guest, waits until it answers, creates the user `demo` with role
  `editor` and updates the handoff.
- Fixes found live: the platform preflight and the throwaway guard no longer stop on a cluster env file without an API token.
- README quick start rewritten: clone, tooling, wizard, the notes manifest, `apply --install-missing`, deploy, use. Verified live from a
  bare cluster in a fresh clone: apply exit 0 in 1215 s (eight installs), deploy rc 0 in 63 s, `/db-check` and `/bucket-check` 200,
  browser sign-in as `demo` with role `editor` (`.kiro/specs/quick-start-simplification/validation.md`).

## [0.19.0] — 2026-12-08
A consumer project is now one manifest and one command. The v2 manifest contract, the apply entry point
`scripts/installer/consumer_apply.py` (`register`, `plan`, `apply`, `status`, `refresh-credential`), the machine-readable handoff file
and the registration gate let an AI agent write a manifest, apply it and deploy its app without a human. An AI agent given only the
AI guide and the manifest schema did the whole scenario on a throwaway cluster (AT-LV-15), and the registration gate passed its live
merge test on a throwaway GitLab project (AT-LV-08). Many other live rows are only partly covered and six were not run (AT-LV-03, 04,
05, 07, 14; HT-LV-PLT): see section 6 of `.kiro/specs/manifest-apply-entrypoint/validation.md` and section 7 of
`.kiro/specs/consumer-handoff-artifact/validation.md`.

### Upgrade notes
- **The validator rejects manifests it accepted before**, with or without `schema_version` (`infra/projects/acmefleet/consumer-manifest.yml` stays
  valid). Check each project manifest with `consumer_manifest.py --check` before the next apply. New error codes: `unknown_key` (inside any block),
  `duplicate_key` (any depth), `pattern_violation`, `duplicate_value`, `type_mismatch` (a float for an integer), `expose_requires_workload`,
  `redirect_uris_required`, `redirect_uris_not_applicable`, `redirect_uri_invalid`, `redirect_uri_insecure_scheme`, `auth_method_mismatch`,
  `token_ttl_order`, `derived_value_mismatch` (including `secret/<slug>` for `secrets.path`), `reserved_name`, `host_collision`,
  `redirect_host_collision`, `quota_exceeded`, `dev_flag_denied`, `policy_unavailable`; v2 only: `workload_requires_secrets` and the warning
  `roles_not_asserted`. The numeric and length rules that already existed now report `range_violation` and `length_violation`. Limits and reserved names: [manifest reference, Part C](docs/CONSUMER-MANIFEST-REFERENCE.md#part-c--policy-reserved-names-quotas-environment-gating).
- **New cluster env key `PLATFORM_ENVIRONMENT`** (`dev`, `ci`, `acc`, `prod`; absent means `prod`). A cluster that applies manifests with
  `dev_mode` or `allow_register` must set `dev`, otherwise they fail with `dev_flag_denied`.
- **Re-apply the OpenBao platform-admin policy** on an OpenBao bootstrapped before this release. The template gains two grants,
  `auth/token/roles/refresh-*` and `auth/token/create/refresh-*` (no `sudo`). Until then apply reports `refresh_unavailable` and
  `refresh-credential` exits 5 `credential_refresh_unavailable`.
- **`hello-workload-deploy.yml` no longer runs `common`, copies the credential, writes the route or probes it.** Apply does all four. Run `apply`
  (or the orchestrator playbook) before the deploy; the deploy fails with the remedy when the credential is not staged.
- **Unattended registration needs setup on the GitLab project:** a pipeline schedule on `main` and a protected, masked CI/CD variable
  `REGISTRY_MERGE_TOKEN` holding a bot token that can merge; `onboard/*` and `ledger/*` stay unprotected. Without it the required `registry:gate`
  job still checks each registration and a person merges it.
- **New git-ignored paths:** `infra/projects/*/consumer-handoff.yml` and `.apply-state/`. `jsonschema` is a declared requirement (`requirements.txt`).
- **Behaviour changes on apply:** a `confidential-web` apply writes `secret/data/<slug>/oidc/<app>`, an `object_storage` apply writes
  `secret/data/<slug>/s3`, a second apply no longer mints a new `secret_id` while the staged one is younger than half its TTL, and the consumer
  clean-slate removes the project org, its OIDC records and every OpenBao record of the slug, so the next apply creates a new org and new client ids.

### Added
- **Manifest v2** (`scripts/installer/consumer_manifest.py`, `consumer-manifest.schema.json`, `consumer-validation-result.schema.json`): every error in one
  run with a stable code and a JSON pointer, `--format json`, derived defaults, `${slug}`, `${platform_domain}` and `${expose.host}`, cross-field rules,
  and the policy file `infra/platform-foundation/consumer-policy.yaml` (exit 3 for a policy denial; `--environment`, `--policy`, `--projects-dir`,
  `--cluster-env-file`). The roles read the effective manifest.
- **The apply entry point** `consumer_apply.py`: one command with no `-e` flag, eleven exit codes (0 to 10) and one result document
  (`consumer-apply-result.schema.json`); a per-slug `flock` lock (`consumer_apply_lock.py`); the dependency closure (`consumer-dependency-graph.yaml`,
  `consumer_closure.py`) that stops before any change with `missing_platform_service` and the exact install command, or `platform_service_unreachable`.
- **`plan` and `status`** (`consumer_plan.py`, `consumer-plan-result.schema.json`): read-only, no lock, one state per block (`converged`, `drifted`, `absent`,
  `pending`, `unknown`), `orphaned` records; the ZITADEL org and the Garage buckets are read; `status --update-handoff` rewrites only the `expose` status.
- **The handoff file** `infra/projects/<slug>/consumer-handoff.yml` (`consumer-handoff.schema.json`, `consumer_handoff.py`, `consumer_handoff_facts.py`):
  written atomically after every run, also for exit 4 and 8, with the status of each block, endpoints, secret paths (never values) and the `platform` section.
- **The ready guest** (`consumer-workload-ready.yml`, role `consumer_ready_guest`): `common`, the staged AppRole files, an OpenBao agent sidecar that renders
  every mapped secret into `secrets.env`, and the ready checks. **`expose` at apply** (role `consumer_expose`): apply is the only writer of the route and probes it once.
- **`register`** (`consumer_register.py`): allocates the next VLAN id and opens one merge request with the registry row, the host-index rows, the manifest and
  the `_TEMPLATE/` copy; re-allocates when a concurrent registration wins; enforces `registration.max_per_day`; fast-forwards a clean checkout after the merge.
  On a registered slug whose manifest needs host-index rows the ledger lacks, it opens a `ledger/<slug>` merge request with only those rows
  (`registration.ledger_rows_added`); apply exits 7 `ledger_rows_missing` until it merges.
- **The registration gate** (`consumer_registry_gate.py`, CI job `registry:gate`, required): nine rules for `onboard/*`, its own rules for `ledger/*`, checked
  against the merge of the request into the current target. The scheduled job `registry:merge` (`scripts/ci/registry_merge.py`) re-runs the gate from
  `main`'s own code and merges with the gated sha; the merge token never reaches a merge-request pipeline.
- **`refresh-credential`** (security change): a per-slug refresh policy, token role and periodic token let the action mint and stage a new `secret_id`
  without the admin token. Clean-slate revokes them.
- **Clean per-slug reset:** teardowns for `zitadel-org-provision`, `openbao_project_onboard` and `openbao_workload_approle`, composed by the consumer
  clean-slate with an OpenBao residue gate (about 75 s, no platform rebuild).
- **The end-to-end AI scenario harness** (`tests/e2e/`): the sample app, `e2e_run.py` driving a `kiro-cli` agent fixed to one model, the agent guard and
  transcript audit, the headless-browser sign-in, the secret scan and the `e2e-result.json` schema. Three counted runs with `claude-sonnet-5.5`
  passed (one after a reviewed audit false positive), and two more after the per-slug reset.

### Changed
- `onboard_project.py` no longer accepts a slug that ends in a newline.
- A converged re-apply reports every block `reused`. An unreachable host is a retryable `run_failed` (exit 5, `context.reason: host_unreachable`).
- `--format json` writes only the result document to stdout; the playbook stream goes to stderr.
- The registry tests no longer pin the live `projects.yaml`, so a registration merge request can pass CI.

### Fixed
Found by the live runs (L1 to L6):
- Each `confidential-web` client secret went to the literal path `.../oidc/{app_name}`; the handoff now carries the live ZITADEL client id (bare digits).
- The OpenBao agent kept only the last mapped secret in `secrets.env`; the `agent_rendered` check passed on an empty file.
- A new guest did not trust the platform root before the ready check.
- The route writer, its check and the clean-slate route removal ran on the control node instead of the Traefik guest.
- A project's app role could not create tables (`USAGE, CREATE` on `public`, PostgreSQL 15+).
- `registry:merge` never merged (the list endpoint has no `head_pipeline`); scheduled pipelines ran every test suite; the gate refused any branch made
  from an older `main`; `register --wait` never brought a clean checkout current because the untracked manifest blocked the fast-forward.

### Documentation
- **New:** the [AI manifest authoring guide](docs/AI-MANIFEST-AUTHORING.md) (an agent's only context), the [consumer apply reference](docs/CONSUMER-APPLY-REFERENCE.md),
  the [consumer handoff reference](docs/CONSUMER-HANDOFF-REFERENCE.md) and [worked manifest examples](docs/examples/consumer-manifests/README.md) with expected handoffs and errors.
- **Rewritten:** the [manifest reference](docs/CONSUMER-MANIFEST-REFERENCE.md) around v2, and the [consumer journey](docs/CONSUMER-JOURNEY.md) as declare, validate,
  register, plan, apply, read the handoff, deploy. The v1 form stays documented.
- `register --wait` is documented as 1800 s; a registration that loses a VLAN race needs a second pipeline and may exit 10, and running it again finishes it.

### Decisions
- ADR-0030 (the consumer manifest is the platform contract), ADR-0032 (fail-closed platform dependencies) and ADR-0033 (handoff artefact contract): Accepted.
- ADR-0031 (platform and app boundary) and ADR-0034 (the apply entry point and lock): still Proposed.

### Known limitations
- The agent runs as the operator's OS user, so the gates are guard rails, not a sandbox. Under that model the agent can read the cluster env file.
- Apply never installs a missing platform service. Prune is not specified: apply converges up and never deletes.
- `database.engine: mariadb` is refused at apply (the credential bridge would hand out a `postgresql://` URL).
- Live rows not run: a missing service per dependency (AT-LV-03), an installed but silent service (AT-LV-04, no sanctioned fault), concurrent applies and
  `kill -9` (AT-LV-05), a host collision at apply (AT-LV-07), MariaDB (AT-LV-14), the `platform` section per service (HT-LV-PLT). A re-apply shows
  `changed=3` in the play recap, not `changed=0`.
- The agent token on GitLab can approve merge requests; that grants nothing while no approval is required.

## [0.18.0] — 2026-11-25
A maintenance release from live acceptance on a throwaway cluster. A route check stops installers early when the
control node cannot reach a platform VLAN the right way. Each SVC-01 instance keeps its own generated inventory.
A published consumer workload now gets its route from the manifest's `expose` block and is checked where it is
deployed. The documented manual gateway command works again. The SVC-07 debug re-run captures a failing primary
bootstrap. Validated by full platform teardowns and from-scratch rebuilds on 2026-11-24 and 2026-11-25.

### Upgrade notes
- **Route check:** every service preflight now stops when the control node's route to a platform VLAN does not go via
  the Proxmox host. If a VPN claims `10.0.0.0/16`, add per-VLAN `/24` routes (`docs/TESTING.md`).
- **SVC-01 generated inventories are per instance** (`svc-01-<slug>.generated.yml`). Re-run `svc-06-bootstrap.yml`
  and each project's onboarding so every instance writes its own file, then re-run SVC-10 and SVC-17/18.
- **Published workloads (`expose`):** re-run `hello-workload-deploy.yml` so the route uses
  `https://<expose.host>.<PLATFORM_DOMAIN>`. The deploy step now checks the route at `expose.health_path` (default
  `/`) and fails closed on 404 or 502–504, so set `health_path` to a path the workload serves. Onboarding no longer
  checks the route; its variables `consumer_traefik_ingress_host` and `consumer_expose_route_validate_certs` are
  replaced by `hello_workload_traefik_ingress_host` and `hello_workload_route_validate_certs`.
- **Manual gateway command:** pass `--ansible-vars` to `registry_status.py` when feeding its output to
  `sdn-gateway.yml` with `--extra-vars @<file>`.

### Added
- **Route check in every service preflight** (WS-C64): installers stop within seconds, before changing anything,
  when the control node's route to a platform VLAN does not go via the Proxmox host (for example a VPN claiming
  `10.0.0.0/16`), naming the interface and the per-VLAN `/24` remedy.
- **`expose.health_path`** in the consumer manifest (optional, default `/`): the path the deploy step requests
  through Traefik to prove a published workload's route.
- **`registry_status.py --ansible-vars`**: names the keys after the `sdn_gateway` role's inputs, for the manual
  `sdn-gateway.yml --extra-vars @<file>` command. The default output is unchanged.

### Changed
- **Operator docs describe SVC-08 (the OpenBao PKI engine) as the platform CA** in the SVC-01, SVC-07, SVC-09 and
  SVC-17/18 runbooks and the OpenBao role READMEs; the self-signed mocks remain as opt-ins for a cluster without
  SVC-08 or for isolating a TLS fault.

### Fixed
- **SVC-07: the debug re-run now captures a failing primary bootstrap.** With `-e svc07_debug_instrumentation=true`,
  a failing Task 8.4 child no longer skips the capture: the 0600 `.svc07-task84-child.log` is written and the run then fails
  with the child's exit code. Before, the pointer printed on a Phase-3 failure sent operators to a re-run that never
  wrote the log.
- **A published workload's route now uses the `expose` host** (`fix-consumer-expose-route-and-gateway-docs`).
  `hello-workload-deploy.yml` reads `expose` from the manifest and renders `https://<expose.host>.<PLATFORM_DOMAIN>`
  on `expose.port`; before, the route kept the default `<slug>-workload.example.test` host because the values set
  by onboarding never reached the deploy run. The end-to-end route check moved from the onboarding handoff (which
  runs before the workload exists and probed `/`) to the deploy step, at `expose.health_path`.
- **The documented manual gateway command serves opted-in project VLANs.** It fed the emitter's keys straight to
  `sdn-gateway.yml`, where the role did not read them and refused every opted-in project VLAN as "NOT in the
  registry-active set ([])". The `sdn-gateway.yml` header and `docs/TESTING.md` now pass `--ansible-vars`.
- **Each SVC-01 instance writes its own generated inventory** (`svc-01-<slug>.generated.yml`, WS-C63). The shared
  file was last-writer-wins, so after a project database the ZITADEL backing database lost its DNS record, its
  monitoring and its trust of the platform root.

## [0.17.0] — 2026-11-19

Three new shared services, live-validated together by a full platform teardown and from-scratch rebuild on a
throwaway cluster: SVC-03 object storage (Garage), SVC-10 internal DNS (PowerDNS) and SVC-08 internal PKI (the
OpenBao PKI engine). With SVC-08, internal TLS is verified end to end: Traefik serves CA-issued certificates by ACME,
OpenBao and its Agents verify against the platform root, and every guest trusts it. SVC-17/18 now observes every
guest (host and container metrics, logs). Read "Upgrade notes" before upgrading an existing cluster.

### Upgrade notes

- **Install order** (`docs/TESTING.md`, "Dependency order"): platform, SVC-07, SVC-10, SVC-08, SVC-07 again, SVC-09,
  SVC-06, mail catcher, SVC-03, SVC-17/18, SVC-10 again, then projects, then SVC-10 and SVC-17/18 once more. Adding
  SVC-08 to an existing platform: run `svc-08-bootstrap.yml`, then re-run SVC-07, SVC-09 and SVC-17/18.
- **Dev TLS skips are no longer defaults.** The consumer path no longer defaults to skipping OpenBao TLS verification
  (WS-C13). With SVC-08 installed, remove `OPENBAO_TLS_SELF_SIGNED=true` from the cluster env file. Without SVC-08,
  keep it (dev clusters on the self-signed mock). Passing a TLS mock flag (`traefik_tls_self_signed`,
  `obs_tls_self_signed`) while the platform root is published now fails closed.
- **`PLATFORM_DOMAIN`** in the cluster env file is now the platform domain for every installer (SVC-10).
- **cAdvisor moved from host port 8080 to 9338** on every guest; external scrape configs must follow. Re-run
  SVC-17/18 after adding or removing a service or project.
- **`platform-admin` OpenBao policy** gains PKI and `pki-issue` token-role grants (ADR-0029); SVC-08 appends them on a
  running cluster.
- **Do not keep an exported `OPENBAO_ADMIN_TOKEN` across a SVC-07 rebuild**: the process environment wins over the
  cluster env file, so a stale exported token is used and every OpenBao call is denied.
- **SVC-03 bucket purposes** can no longer contain hyphens.

### Added
- **Every guest is observed (WS-C58)**: SVC-17/18 deploys node_exporter, cAdvisor (now host port 9338) and Promtail on
  every guest in the generated inventories and generates one node and one cAdvisor scrape target per guest, with
  `project` labels from the project registry. Re-run SVC-17/18 after adding or removing a service. Before this,
  Prometheus scraped no host or container metrics and only the observability guests shipped logs.
- **SVC-08 remaining consumers (WS-C60)**: the OpenBao Agent sidecars verify the primary with the platform root
  (`ca_cert`); in-container `bao` calls on the primary verify (`127.0.0.1` SAN + `BAO_CACERT`); the consumer path
  follows the WS-C6 TLS resolution order instead of a committed skip (closes WS-C13); every guest trusts the root
  through the `common` role.
- **SVC-08 internal PKI (OpenBao PKI engine, ADR-0028, ADR-0029), CA live-validated**: `svc-08-bootstrap.yml` configures a root
  and an issuing CA on SVC-07, per-service issuance roles and policies, ACME on the issuing mount, a published public
  root, trust-store installation (`pki-trust.yml`), the shared `pki_issue` role (idempotent, scoped child token,
  verify-before-write, expiry metric) and a clean-slate with a platform catalog row.
- **Internal CA consumers (WS-C59)**: OpenBao listeners serve CA certificates and the primary's transit seal client
  verifies the unsealer; Traefik's `internal` resolver obtains a wildcard for the platform domain by ACME DNS-01
  through the SVC-10 PowerDNS API (key delivered by the installer, 0600); Grafana selects the real-CA path; new
  alerts `PlatformCertExpiringSoon` and `PlatformCertExpired`. All selected only when the platform root is published.
- **SVC-03 object storage (Garage v2.5.0)**: a three-node Garage cluster (replication factor 3) on three VLAN-20
  LXCs with dedicated data volumes, installed by `ansible/playbooks/svc-03-bootstrap.yml` (four phases, clean-slate,
  platform clean-slate row). S3 through Traefik at `s3.<domain>`; cluster secrets generated once into OpenBao at
  `secret/proj-shared-garage/garage`; Prometheus scrapes each node. `ansible/playbooks/garage-bucket-provision.yml`
  gives a project buckets `proj-<slug>-<purpose>` and one bucket-scoped key stored at `secret/proj-<slug>/garage`
  (idempotent, never rotates on a re-run). Live-validated on the throwaway cluster, including bucket isolation and
  node loss. Static website hosting, manifest integration, alerts, admin-API firewalling, the MinIO fallback check and
  key rotation are backlog WS-C50..C55.
- **Object storage in the consumer manifest** (WS-C50): `object_storage: {buckets: [...]}` makes
  `project-consumer-bootstrap.yml` create the project's Garage buckets and scoped key (stored at
  `secret/proj-<slug>/garage`, printed by path in the handoff); the consumer clean-slate removes buckets (with their
  objects), key and OpenBao entry through the new `garage_bp_action=teardown` of `garage-bucket-provision.yml`.
  `s3_smoke.py` can empty a bucket and reach the Traefik S3 route by IP with TLS verification.
- **Garage alerts** (WS-C52): six rules in the SVC-17/18 baseline (node down, quorum lost, under-replicated, data
  volume over 80 %, resync errors, S3 5xx rate), unit-tested with `promtool test rules` and checked live.

- **SVC-03 project key rotation** (WS-C55): `garage-bucket-provision.yml -e garage_bp_action=rotate` replaces a
  project's key with the same bucket grants and revokes the old one; `garage_bp_rotate_min_age_days` makes it safe to
  schedule for the 180-day cadence.

- **SVC-03 static website hosting** (WS-C51): a bucket listed in `website_purposes` (manifest
  `object_storage.website`) is served publicly at `https://<bucket>.web.<platform-domain>/` through Traefik; every run
  reconciles the other buckets back to private.

- **SVC-10 internal DNS (PowerDNS)** (WS-C57): `ansible/playbooks/svc-10-bootstrap.yml` installs a PowerDNS authoritative server and recursor on one VLAN-20 LXC (`10.0.20.25`). The zone is `PLATFORM_DOMAIN`: `*.<domain>` and `*.web.<domain>` point to Traefik, and one A record per guest is synced from the generated inventories on every run (stale records deleted). Guests keep their own resolver, so a DNS outage cannot break package installs; developer machines use split DNS (the installer prints the commands). The API key is generated once into OpenBao at `secret/proj-shared-dns/pdns`; the API and metrics ports are firewalled in the guest. Prometheus scrapes both servers; new alerts `DnsRecursorDown` and `DnsRecursorServfailRate`. Live-validated on the throwaway cluster.
### Changed
- **One platform domain for every installer** (SVC-10): set `PLATFORM_DOMAIN=<domain>` in the cluster env file and every bootstrap (SVC-03/06/07/09/17-18, the mail catcher, the consumer orchestrator) uses it as its platform domain. An explicit `-e <service>_platform_domain=…` still wins; without the key the placeholder `platform.example.test` stays. Re-running an installer after setting it moves that service's names (for ZITADEL, the issuer URL) to the new domain.
- **SVC-03 fallback is now Scality CloudServer** (WS-C54), replacing MinIO, whose Community Edition was archived
  upstream; the S3 client contract was validated against the pinned CloudServer image.
- **SVC-03 admin API reachable only from Prometheus** (WS-C53): an in-guest firewall on each Garage node admits only
  `garage_admin_allowed_sources` (default `10.0.20.18`) to port 3903; the installer's health check now runs on the
  guests. Hosts that called `http://10.0.20.2x:3903` directly must be added to the allow list.

### Fixed
- Installers reported a multi-host child run as unchanged when any one host was unchanged (39 call sites).
- Exporter roles skipped their deploy for an already-pinned image, so configuration changes never reached running
  containers.
- **Platform clean-slate stopped at SVC-08** when OpenBao was already gone: SVC-08's clean-slate now probes the
  OpenBao guest and skips its OpenBao steps when it is gone.
- **SVC-06 installer read the OpenBao admin token from the process environment only**, so ZITADEL's OpenBao reads
  failed inside a hidden child run unless the token was exported. It now falls back to the cluster env file like
  every other installer, and `TESTING.md` no longer needs an export.
- SVC-10's OpenBao read failure names the token source and the stale-export remedy.
- Consumer onboarding passed no platform domain to ZITADEL org provisioning, so with a real `PLATFORM_DOMAIN` it
  targeted the placeholder host and failed silently.
- **Two projects could share a bucket name** (`proj-a-b-x` from slug `a` + purpose `b-x` and slug `a-b` + purpose
  `x`), and the second project's provisioning would have granted its key on the first project's bucket. Bucket
  purposes no longer allow hyphens.

## [0.16.0] — 2026-11-14

> Operator-visible defects found by live acceptance on a throwaway cluster and fixed test-first, consumer
> onboarding that works from scratch with one command, truthful re-runs (`changed=0`) for every installer, and
> consumer documentation an external project can follow. One behaviour change needs attention when upgrading:
> see "Upgrade notes".

### Upgrade notes
- **SVC-17/18 now wires OpenBao by default** (`obs_openbao_addr=10.0.20.10`). The installer seeds and reads the
  Grafana admin password from `secret/observability/grafana-admin`. For a deliberate offline run pass
  `-e obs_openbao_addr=""` and an explicit `observability_grafana_admin_password_override`. A Grafana that already
  initialised with `admin`/`admin` keeps it until a clean-slate (Grafana applies the password only at first start).
- **OpenBao metrics are now named `openbao_*`** (were `vault_*`). Dashboards or queries outside this repository that
  used `vault_*` names must be updated.
- **Consumer DB VMIDs are computed for new projects** (`vlan_id * 1000 + host_index`). A standing project DB keeps
  the VMID recorded in its generated inventory; pass `-e consumer_svc01_vmid=<n>` if that file is gone.

### Fixed
- **Grafana could start with `admin`/`admin`** when the documented install command ran without OpenBao; an empty or
  default admin password now stops the install (WS-C37).
- **Alerts never reached Alertmanager** (Prometheus targeted `localhost:9093` from its own container) (WS-C37).
- **The OpenBaoSealed alerts could never fire**: OpenBao exported `vault_*` metrics; the expression now also ignores
  the stale sealed series OpenBao keeps after an unseal (WS-C36).
- **From-scratch consumer onboarding failed** until the platform gateway was re-run by hand; the consumer now
  converges the gateway for its own VLAN (WS-C44).
- **The consumer flow needed `OPENBAO_ADMIN_TOKEN` exported** in the shell; it now reads the cluster env file too and
  stops at preflight when the token is missing (onboarding and clean-slate) (WS-C45, WS-C42).
- **An SVC-07 re-run halted** on the missing seal token; it now reads it from the primary's own `config.hcl` and
  keeps the existing admin token (ADR-0027, WS-C41). `openbao_project_onboard` / `openbao_workload_approle` no longer
  fail on ansible-core 2.21 without a delegate host.
- **Re-runs were never `changed=0`**: SVC-01 rewrote its OpenBao credential and DB roles every run (WS-C34), and every
  installer reported `terraform init`, inventory generation and known_hosts as changed (WS-C39, new shared
  `known_hosts_refresh` role).
- **Every consumer DB defaulted to VMID `1101`**, so a second project's DB collided (WS-C48).
- **Platform clean-slate** now detects an SDN zone the foundation state does not track and tolerates exactly the two
  standing isolation DENY rules (WS-C33, WS-C14).
- **Stale generated inventories** survived teardowns and fed SVC-17 discovery; every clean-slate now removes its own
  (WS-C42, new shared `generated_inventory_cleanup` role).

### Changed
- `ansible-playbook --check` is documented as unsupported for the consumer orchestrator; idempotency is a plain
  second run (WS-C43).
- SVC-07 Req 5.6 corrected to the log message OpenBao really prints when its Transit seal fails (WS-C40).
- Mailpit pinned to `v1.33.1` (WS-C28); the onboarding summary prints the ZITADEL org id and the scope to request
  (WS-C27).
- Tests: every run names failed tests (`-rf`) and Hypothesis has no per-example deadline (WS-C46); the SVC-07 live
  tier gained per-guest docker endpoints, and its two destructive auto-unseal arms are opt-in
  (`OPENBAO_TEST_ALLOW_SEAL`) (WS-C40).

### Documentation
- README "Use the platform from your project"; consumer journey Step 0 (who does what, required services, cluster
  env keys, VMIDs), exact OIDC secret path and issuer, inline teardown; manifest reference covers `sso.roles`,
  `sso.project_role_assertion` and `expose` (WS-C49). CONTRIBUTING explains how to get involved.

### Decisions
- ADR-0024 (live-shape capture CLI) and ADR-0026 (oauth2-proxy forward-auth, flagged non-EU exception; implementation
  is backlog WS-C31) Accepted; ADR-0027 (SVC-07 re-run seal-token source) Accepted. WS-C47: no Shamir key persistence
  on throwaway clusters.
## [0.15.0] — 2026-11-08

> A shared dev mail catcher, five operator-feedback fixes from v0.14.0, five backlog streams closed
> (each test-first and live-verified on a throwaway cluster where it touches the cluster), and a
> set of methodology guards that now run in the offline gate. All additions are default-off or
> default-inert; no breaking changes.

### Added
- **Shared dev mail catcher (Mailpit) + ZITADEL SMTP switch** (spec `dev-mail-catcher`, **ADR-0025**, Mock 7): a
  non-catalog guest (`role_code: mailcatcher`, VLAN 20, `10.0.20.21`) installed by `mailcatcher-bootstrap.yml` (4-phase,
  clean-slate, platform teardown catalog row), with the UI behind native basic auth (generated credential) or an explicit
  acknowledgement; `zitadel-smtp.yml` points ZITADEL's instance SMTP at it (opt-in, refuses to overwrite a real
  provider, read-back gate). Image pinned by tag and digest. Live-validated, including real hosted self-registration with
  the code read from the catcher.
- **Manifest `sso.login_policy.allow_register`** and **`sso.app_registrations[].dev_mode`** (optional, reconciled).
- **Manifest `sso.default_role`** (WS-C18, spec `fix-zitadel-default-role-on-registration`): a role key (or `false`) granted
  to every user created in the project org, via one platform-owned ZITADEL Actions v1 action on the Post Creation trigger;
  preserves other actions, read-back gate. Live: real registrations got the role; re-runs `changed=0`.
- **`traefik_route` forwardAuth** (WS-C23, ADR-0018 addendum): optional, default-inert `route_forward_auth_address` /
  `route_forward_auth_response_headers`. Unset renders byte-identically for all five consumers (golden-hash guard); malformed
  values are refused. Live: 401 / 200 / 500 with the auth server down. No service adopts it yet (WS-C29).
- **Platform clean-slate SDN apply before reboot** (WS-C25, ADR-0011 addendum): applies the cluster SDN config
  (`pvesh set /cluster/sdn`) and re-probes before offering a host reboot; `platform_clean_slate_sdn_apply=false` skips it.
- **Mailpit advisory guard** (WS-C22): a dated table of all 15 published Mailpit advisories and a test that fails if the pin
  falls below the highest fix; the pinned `v1.33.0` is not affected by any. Bump routine in the runbook.
- **Consumer docs**: which ZITADEL org a new user lands in (the `urn:zitadel:iam:org:id:<id>` scope) and the self-registration
  prerequisites (WS-C21).
- **Methodology guards** (now in the offline gate): runtime-wiring contract tests (WS-M1), teardown-parity contract
  (WS-M2), live-acceptance lifecycle gate (WS-M3), design-time live-shape fixtures and capture ADR-0024 (WS-M4),
  platform runtime-patterns catalogue (WS-M5), spec-completeness guard (WS-M6), bugfix skill and spec hook.
- **SVC-06 interactive-login MFA live proof** (WS-A2) and the user-provisioning grant model (WS-C4).

### Changed
- **Consumer onboarding**: a manifest needs a project network slice only if it declares a guest (`database` or an enabled
  `workload`); an SSO-only or secrets-only manifest no longer fails on, or creates, a VNet (WS-C24). The Registry slug is
  still resolved.
- **Platform bring-up** (`platform-bootstrap.yml`): project VLANs whose SDN bridge is not realized are skipped with a visible
  warning instead of ending the run in a fail-closed stop after VLAN 20 is configured; an explicit `sdn-gateway.yml` run stays
  fail-closed and VLAN 20 is never skipped (WS-C26).
- **OIDC apps are reconciled on re-run** (`redirectUris`, `devMode`, `loginVersion`, all redirect URIs passed) with a read-back gate.
- `sdn_gateway` logs the parsed served-VLAN set (INFO).

### Fixed
- `sdn_gateway` wrote the persistent `sdn-gw-<vlan>.cfg` before asserting the bridge exists, leaving a dangling stanza when the
  run then failed closed (WS-C20).
- The mail catcher no longer accepts a forward-auth setting that nothing enforced (fail-open dressed as a control); a real
  mechanism now exists (WS-C23).
- A real-provider refusal in `zitadel-smtp.yml` was shown as a censored templating error; it now shows the helper's message.
- A login-policy-only change in `zitadel-org-provision` was reported as `changed=0`.
- Platform clean-slate now discovers SVC-06 and SVC-09 (WS-C2) and destroys the consumer workload guest (WS-C3); fabric destroy
  handles SDN zone occupants the state does not own; composed services are pre-checked against a narrow live-authorized scope
  (WS-C11); a bounded retry for the consumer preflight ZITADEL probe (WS-C8); the consumer DB flow goes through the `db/`
  wrapper (WS-C9); openbao-agent dev-TLS default wiring (WS-C6) and drift-gated recovery after an aborted run (WS-C5); the
  VNet-realized assertion moved into preflight (WS-C10).

### Known limitations
- The default-role grant covers hosted self-registration; users created in the console or API were not tested. Anyone who can
  register receives the role, so use a least-privilege one.
- The platform clean-slate reboot fallback (after a failed SDN apply) is covered offline only.
- Database/workload manifests were not re-run live for the network-slice change (logic unchanged, covered by tests).
- Backlog: WS-C27 (print the org id in the onboarding handoff), WS-C28 (bump Mailpit to v1.33.1 after soak), WS-C29 (an
  authorization endpoint so a service can adopt forward-auth).

## [0.14.0] — 2026-11-04

> Eight v0.13.0 deployment bugfixes, each on its own branch with offline +
> live verification; plus the SVC-06 Login-V1 fix closing AC-3 (external apps
> can now complete an interactive browser login through the IdP).


### Added
- **SVC-06 provision-token re-mint — opt-in OpenBao-wipe recovery** (spec
  `svc06-provision-token-remint`, **ADR-0023**, extends ADR-0016): an additive,
  default-OFF `svc06_remint_provision_token` path on `svc-06-bootstrap.yml` that
  restores the ZITADEL `provision-sa` provisioning PAT in OpenBao after an OpenBao
  clean-slate that wiped it while ZITADEL stayed initialized — **without
  re-initializing ZITADEL**. It mints a fresh bounded PAT for the EXISTING
  `provision-sa` identity (no new identity, no scope change) via a new additive
  `remint` subcommand on `scripts/installer/zitadel_provision.py`, stores it at the
  existing `secret/proj-shared-zitadel/zitadel` → `provision_token` field via the
  stdin `bao kv patch` + read-back pattern, and optionally (non-fatally) revokes the
  replaced PAT. The bootstrap `IAM_OWNER` credential is read only from the
  never-committed env var `ZITADEL_REMINT_BOOTSTRAP_TOKEN` (fail-closed when absent;
  never argv, never a committed file, every handling task `no_log`). A default run
  (flag OFF) is byte-identical to before. Live-validated on the throwaway cluster via
  a full teardown → from-scratch bring-up → re-mint with **no human-minted token**
  (the auto-minted first-init `provision_token` is used in-memory as the bootstrap
  credential).
- **ADR-0023**
  (`.kiro/decisions/0023-svc06-provision-token-remint-bootstrap-auth.md`) + a
  project-constitution Decision Log row: the re-mint bootstrap-authentication design
  (operator-supplied one-shot `IAM_OWNER` token; Option A), extending — not changing
  — ADR-0016.

### Fixed
- **SVC-06 §6b re-mint delegation/become/HOME wiring** (surfaced by the live
  Task-11.1 acceptance): (1) a `delegate_to`-before-`when` reference to an
  undefined fact crashed a NORMAL (re-mint-OFF) ZITADEL bring-up — fixed with
  `| default(false)`; (2) the §6b production mint/revoke tasks lacked
  `delegate_to: localhost` (the play is `hosts: zitadel`), so the control-node
  venv/repo helper ran on the guest — fixed; (3) `become`/`HOME` leakage on those
  localhost-delegated tasks — fixed with `become: false` + a control-node
  `lookup('env','HOME')`.
- **§6-vs-§6b obtain-once ordering** (spec
  `fix-svc06-remint-obtain-once-fail-fast-ordering`): the §6 obtain-once fail-fast
  pre-empted the §6b re-mint block in exactly the OpenBao-wipe recovery state;
  the §6 fail-fast + emit-wait now yield to §6b when the opt-in re-mint is ON.

### Known limitations
- OpenBao-wipe recovery is **not zero-touch**: the re-mint requires an existing
  `IAM_OWNER`-capable bootstrap credential (ADR-0023). A from-scratch
  teardown→rebuild avoids the recovery path entirely (first-init auto-mints the
  token). Automating the bootstrap credential (a durable OpenBao-stored machinekey)
  is a deliberate future posture decision, not done here.
- Two out-of-scope follow-ups recorded in
  `.kiro/specs/svc06-provision-token-remint/DEFERRED-FOLLOWUPS.md`: the SVC-06
  clean-slate `provision_token` residue (`bao kv patch` errors when the KV entry is
  absent post-wipe; spec `fix-svc06-clean-slate-provision-token-residue`), and
  `zitadel-org-provision` having no delete/reversal entry point (throwaway org/app
  left behind; needs its own spec).
### Fixed (v0.13.0 deployment feedback)

- **§1 `fix-pg-hba-hostssl-vs-ssl-off`:** `postgres_ssl_enabled` var + `pg_hba.conf.j2`
  conditional `host`/`hostssl` so the default posture (`ssl=off`) uses `host` and the
  app role can connect. Fail-closed assert rejects unknown combinations.
- **§2 `fix-consumer-onboarding-prerequisites`:** Phase-1 VNet presence + manifest-derived
  ledger-row checks (fail-closed, side-effect-free). Phase-2 network-slice auto-create
  as the first provision step (Terraform backend swap-gate like the workload block).
- **§3 `fix-sdn-gateway-project-vlan-noop`:** served-set computation now keeps opted-in
  project VLANs (removed the silent `intersect(active)` that made opt-in a no-op);
  fail-closed `p<vlan>` bridge precondition; opt-in-vs-active validation with
  `sdn_gateway_require_active_optin` (default true, fail-closed).
- **§4 `fix-zitadel-onboarding-role-keys-assertion`:** `zitadel_provision.py` reconciles
  the project's role-key set to the manifest-declared vocabulary (create missing + delete
  ZITADEL defaults), sets `projectRoleAssertion`, and a fail-loud read-back gate refuses
  to report success unless both match. Decision-log entry (reconcile-to-exact).
- **§5a `fix-workload-datastore-autodetect`:** shared `datastore_select.py` helper +
  `consumer_preflight` resolution threaded identically to both the DB and workload applies.
- **§5b `fix-openbao-agent-reload-on-config-change`:** notify handler on `agent.hcl`
  render change forces a `docker_compose_v2 recreate: always` of the openbao-agent sidecar.
- **§5c `fix-svc07-empty-transit-token-handoff`:** STEP-6 retry loop (`until`/`retries`/
  `delay`) on the Transit-token mint, STEP-6b non-empty assert, STEP-7 non-empty gate
  so the Handoff_File is never written empty.
- **§6 `fix-consumer-ingress-browser-reachable-oidc`:** opt-in `expose` manifest block +
  ADR-0018 Traefik Route_Fragment wiring + cross-VLAN L3 preflight (Phase 2) + end-to-end
  route check through Traefik (Phase 4, fail-closed on -1/404/502-504) + dev browser-
  reachability recipe. Live-caught: Phase-2 preflight was probing the not-yet-deployed app
  port; fixed to probe L3 (sshd) in Phase 2, app route in Phase 4.
- **§3 served-set test pin** corrected: the pre-existing `test_served_set_computation_
  consumes_normalized_active_fact` asserted the old `intersect(active)` behavior that §3
  removes; updated to assert the new contract.

### Fixed (SVC-06 AC-3 — external apps can log in)

- **`fix-svc06-login-v1-ac3` (reopened SVC-06 to close AC-3):** Login V1 (the built-in
  `/ui/login` hosted UI) is the platform default. ZITADEL v4 routes OIDC logins to the
  undeployed Login-V2 container by default; a real browser login dead-ended at
  `/ui/v2/login` → `{"code":5}`. Root cause (live-corrected): the INSTANCE `loginV2`
  feature (not per-app `loginVersion`) is the deciding lever. Fix: `zitadel_provision.py`
  pins each OIDC app to V1 AND disables the instance `loginV2` feature (idempotent);
  `zitadel-org-provision` role threads `--login-version` (default v1). FR-9 added
  (interactive login requirement). Full scripted Auth-Code+PKCE round-trip confirmed live
  (authorize → V1 login → password → MFA-skip → callback with auth code). Decision-log
  row recorded (Login V1 the platform default, V2 deferred to `svc06-login-v2`).

### Backlog (noted, not implemented)

- **Operator-provisioned user path** for SVC-06: "how an external application adds
  login users" is an explicit scope exclusion in the SVC-06 requirements. A supported
  operator-provisioned path is a backlog item, not for this release.
- **§5b handler-flush-on-abort:** the openbao-agent recreate handler cannot fire when
  the compose reconcile fails before handler flush (play abort); a stale crash-looping
  sidecar survives re-runs.
- **Openbao-agent dev-TLS default wiring:** the consumer workload-deploy path doesn't
  wire `openbao_primary_tls_skip_verify` from the dev self-signed posture by default.

## [0.13.0] - 2026-11-03

Adds the **deterministic, collision-free `proxmox-compute` VMID** feature
(**ADR-0022**) and lands the **consumer last-mile hello-workload** correctness
chain surfaced by that feature's live acceptance, plus documentation
release-readiness fixes. Minor version bump: the VMID computation is additive
(every already-provisioned guest keeps its live VMID via a grandfather override;
only a guest with no override gets the computed value) and every other change is a
fix or docs — no breaking changes. The full four-root offline suite is green.
This release does **not** include the SVC-06 provision-token re-mint feature
(ADR-0023) — that remains under **[Unreleased]** pending its own merge.

### Added
- **Deterministic, collision-free VMID in `proxmox-compute`** (spec
  `proxmox-compute-deterministic-vmid`, **ADR-0022**, builds on ADR-0015/ADR-0021):
  the shared module now COMPUTES each guest's Proxmox VMID from the same two stable
  inputs as its IP — `vmid = vlan_id * 1000 + host_index` — instead of an
  operator-chosen id. Collision-free by construction (each VLAN owns a disjoint
  1000-wide band), reversible by inspection, and legal within Proxmox's id range. A
  defensive module precondition asserts the computed VMID is in-band, and a pure
  Python mirror (`netfoundation.proxmox_vmid`/`parse_vmid`) is cross-checked against
  the HCL by a golden `terraform plan` test + Hypothesis property tests.
  **Migration = grandfather, not force-migrate:** each root keeps an operator VMID
  override that WINS when supplied (sentinel `0` = "use computed"), so every
  already-provisioned guest keeps its live VMID and is never force-replaced; only a
  guest with no override (the per-project consumer `workload` guest) gets the
  computed value. Fixes the live `1102` collision between the consumer workload
  guest and the ZITADEL backing DB (workload now `100001`).

### Fixed
- **hello-workload cold-boot RSF race** (spec
  `fix-consumer-hello-workload-cold-boot-rsf-race`): `/healthz` presence is now
  derived from the live mounted rendered-secret file rather than a boot-time marker,
  so a cold boot no longer reports healthy before the secret is actually rendered.
- **hello-workload `/healthz` CGI secret visibility**: presence is signalled via a
  boot-time marker without exposing the secret value to the CGI surface.
- **openbao-agent workload RSF wiring**: the workload mounts the shared
  rendered-secret-file directory so the agent-rendered secret resolves; the Compose
  `env_file` references the HOST RSF path (Compose reads `env_file` host-side); and
  cross-guest `edge` ingress is wired for dedicated workload guests.
- **consumer DB-bridge KV path**: dropped the doubled `data/` infix from the
  consumer DB-bridge KV-v2 paths.
- **workload AppRole creds staging/scope** (two fixes): the creds are staged onto
  the guest in `hello_workload_deploy`, and the creds DEST-path variable scope is
  corrected.
- **SVC-06 ZITADEL compose reconcile decoupled from the image-version gate** (spec
  `fix-svc06-zitadel-compose-ingress-version-gate-decoupling`): the
  `docker-compose-app` reconcile is declarative every run, so the mock→real ingress
  flip is applied even when the image is already at the pinned version (the former
  gate left Traefik returning 502 once pinned).

### Changed
- **Documentation release-readiness** (spec `svc06-login-v2` requirements authored
  separately; this is the docs pass): the root `CHANGELOG.md` gained an
  `[Unreleased]` section and its link-reference block was rebuilt so every version
  header resolves (13 previously had no compare-link definition and rendered as
  broken links). The live hello-workload acceptance (happy + fail-closed) was
  recorded with two follow-ups.

## [0.12.0] - 2026-11-01

The **consumer last-mile** feature release. It closes the gap between a consumer
onboarding run reporting `failed=0` and a project workload that can actually boot
and pass a health check — the "onboarded ≠ deployable" story from the expanded
`v0.11.0` deployment feedback. `v0.11.2`/`v0.11.3` removed the credential-path and
banner-honesty footguns underneath this; this release makes the last mile **real
and proven** end to end. Additive and backward compatible: a manifest with no
`workload` block validates and provisions exactly as before. The full four-root
offline suite is green; the `requires-infra` live hello-workload smoke is the
standing orchestrator-owned follow-up (deselected by default, throwaway cluster
under `AGENT_LIVE_AUTHORIZED`).

### Added

- **Optional `workload` block in the Consumer_Manifest** (spec
  `consumer-last-mile-hello-workload` §B): a project may declare an optional
  `workload: {enabled, tier, count}` block. The validator grows by exactly
  `workload` (new `WORKLOAD_TIERS` + `_validate_workload`); unknown/duplicate
  top-level keys are still rejected, and a manifest with no `workload` block is a
  strict no-op. Documented in `CONSUMER-MANIFEST-REFERENCE.md`.
- **Optional per-project workload guest** (§B): a `count`-gated LXC on the
  project's own VLAN (within the project's existing per-project Terraform
  root/state, `_TEMPLATE` + `acmefleet`), ledgered per ADR-0015, IP computed via
  the NET-00 formula — never hand-chosen. Threaded through `consumer_provision`
  (enabled from the manifest, inventory regenerated), torn down with the project
  (non-anchor, one-state-per-service).
- **Reference "hello-workload" + end-to-end smoke** (§A): a stock-busybox
  `/healthz` server that returns 200 only once the agent-rendered `DATABASE_URL`
  is present, stood up via the existing `openbao-agent` role through additive
  optional inputs (no new agent wiring). The smoke is the onboarding
  definition-of-done — happy path plus the fail-closed swap-gate (sealed Primary
  ⇒ no rendered secret ⇒ sidecar never healthy ⇒ workload never starts). The
  live walkthrough is Part 5 of the acmefleet install runbook.
- **Agent runtime-contract + dev issuer-reachability documentation** (§C/§D):
  the `openbao-agent` root posture / writable-dir / `required:false` swap-gate
  contract; and a dev-only ZITADEL issuer-reachability recipe (`extra_hosts`
  alias + self-signed JWKS posture) with the SVC-08/EJBCA production path stated.
- **Supported workload topologies** documented in `CONSUMER-JOURNEY.md`: dedicated
  guest / co-locate on the DB guest / bring-your-own, with their Docker +
  reachability prerequisites.

### Changed

- **`proxmox-compute` gains a first-class, validated non-catalog guest identity**
  (**ADR-0021**): the shared module now accepts exactly one of `svc_code`
  (catalog `svcNN`, unchanged) or a non-catalog `role_code` (e.g. `workload`).
  The hostname build and the plan-time guards accept the role-code form; a new
  guard enforces exactly-one-of. `svc_code` keeps its single "stable catalog slot"
  meaning — it is never overloaded. This replaces the feature's original
  self-contradictory `svc_code: workload` design (which the module would have
  rejected at plan time). Additive: every existing catalog caller is unchanged.
- **`consumer_preflight` now carries the throwaway-cluster guard consult** for the
  whole consumer run, since `consumer_provision` gained a direct destructive-live
  `terraform apply` for the workload guest (mirrors the `svc01_preflight`
  upstream-guard convention). Ordinary operator runs (`AGENT_LIVE_AUTHORIZED`
  unset) are byte-for-byte unaffected.

### Known limitations

- The `requires-infra` live hello-workload smoke (happy + fail-closed) is the
  standing orchestrator-owned follow-up — authored as the install-runbook
  walkthrough, deselected by default, run only under `AGENT_LIVE_AUTHORIZED` on a
  throwaway cluster, never in CI/acceptance/production.
- `workload.count > 1` is schema-accepted but not the validated path; a
  single-guest bring-up is the validated path (reserved for a later increment).

## [0.11.3] - 2026-10-29

A second **operator-ergonomics** patch acting on the expanded `v0.11.0` deployment
feedback. Where `v0.11.2` fixed the SVC-07 bring-up footguns (§1–§3), this release
fixes the three **consumer-flow defects** the feedback flagged as genuine — they
reproduce on a clean `failed=0` run and block a cleanly-onboarded project from
actually starting (the documented consumer→deploy Step 6). Each is a spec'd
bugfix, test-before-fix and offline-verified; no secret-hygiene control is removed
or weakened. The fixes compose: §6 makes the DB credential reliably exist, §5 makes
it reachable by the workload, §7 makes the handoff banner tell the truth about both.

### Fixed

- **Consumer DB credential written where the workload cannot read it** (feedback
  §5; spec `fix-consumer-db-secret-workload-path-mismatch`): `postgres-server`
  writes the DB credential to `secret/proj-<slug>/postgres`, but the
  `<slug>-workload` policy and the `openbao-agent` template only grant/read
  `secret/data/<slug>/*` — so a correctly-onboarded workload AppRole was **denied**
  its own DB password, blocking Step 6. A new idempotent, `no_log`, never-rotate
  **bridge step** in `consumer_bootstrap` composes a `DATABASE_URL` from the
  authoritative source record and `bao kv put`s it into the already-granted
  `secret/data/<slug>/db` (field `database_url`), with a default agent mapping
  `{db, database_url, DATABASE_URL}` wiring the sidecar. `policy-<slug>` is
  **unchanged** (the fix writes inside the existing least-privilege boundary), and
  the agreed path is now documented in `CONSUMER-MANIFEST-REFERENCE.md`. A wired run
  whose source is absent fails loud (the §5↔§6 seam).
- **DB-credential OpenBao write coupled to the install/version gate** (feedback §6;
  spec `fix-svc01-openbao-credential-write-version-gate-decoupling`): the
  `postgres-server` `bao kv put` was gated on BOTH `not
  postgres_already_at_pinned_version` AND an OpenBao address. A first run with an
  empty `openbao_addr` skipped the write; every later re-run skipped it permanently
  (the container was already at the pinned image), so the credential **never landed
  in OpenBao** — unrecoverable without a clean-slate. The version-gate condition is
  removed from the write (the address gate stays); read→reuse→ensure makes a wired
  re-run self-healing and never rotating. The consumer orchestrator now defaults
  `openbao_addr` to the deterministic primary `10.0.20.10` (NET-00 host_index 0,
  mirroring SVC-06) so a standard bring-up wires the handoff by default — `-e
  openbao_addr=` still opts out for dev/offline. A wired-but-not-persisted write now
  fails loudly instead of proceeding silently. (The MariaDB engine, a skeleton with
  no OpenBao write, is deferred — see notes.)
- **Handoff banners asserted OpenBao paths that were never written** (feedback §7;
  spec `fix-handoff-banner-openbao-path-honesty`): both completion banners printed
  `secret/proj-<slug>/...` paths unconditionally as delivered artifacts.
  `svc01_handoff` and `consumer_handoff` now read back each path with a bounded,
  **read-only** `bao kv metadata get` presence probe and report its verified state
  (`present` / `not written` / `not verified (OpenBao unwired)`). The
  `consumer_handoff` SSO line is now **per-app**: a new
  `consumer_oidc_app_type_has_secret` predicate (confidential-web only — mirroring
  ZITADEL's `client_secret` gate) reports a stored path for secret-bearing clients
  and `not applicable (public/JWT client — no client secret)` for secret-less SPA /
  JWT clients, which legitimately have no stored secret. The probes never mutate
  OpenBao, decide state from the rc only, never echo a value, and never fail the
  handoff on a dev/offline run.

### Notes — deferred operator-feedback items (tracked, not in this release)

- **Feedback §4 — "deploy from a non-pristine host" story** remains deferred to its
  own **feature** spec (empty-state adoption / reconcile-reality), unchanged from the
  `v0.11.2` notes.
- **Feedback §8 smaller items** remain as recorded in `v0.11.2`: §8.1 (one env
  source) and §8.2 (from-scratch preflight) are substantially covered; §8.3
  (`INJECT_FACTS_AS_VARS` migration) is deferred to its own spec.
- **MariaDB OpenBao persistence (within §6):** the `mariadb-server` engine is a
  skeleton that writes no credential to OpenBao, so there was no symmetric
  version-gated write to decouple. Adding OpenBao persistence to the MariaDB engine
  is net-new feature work, deferred to that engine's completion; for now a
  `db_engine=mariadb` consumer honestly reports `not written` in the handoff banner.

## [0.11.2] - 2026-10-29

An **operator-ergonomics** patch acting on third-party deployment feedback for
`v0.11.0` (gathered deploying an external project against thepudding on a throwaway
Proxmox instance). Three SVC-07 bring-up footguns that cost an outside operator a
long investigation — without changing SVC-07's functional behavior — are fixed as
spec'd bugfixes, each test-before-fix and offline-verified. The single
highest-leverage fix is the first: a `no_log` that blanketed the whole
orchestration wrapper hid the one secret-free error the operator needed. No secret
is ever surfaced, and no `no_log` / secret-hygiene control is removed or weakened —
the diagnostic is a static, secret-free pointer and the only new values threaded
are non-secret. Patch bump: diagnostics + ergonomics + docs, no change to the
provisioned OpenBao topology.

### Fixed

- **`no_log` hid the real error on orchestrated Phase-3 failures** (feedback §1;
  spec `fix-svc07-bootstrap-failure-diagnostics`): the orchestrator's Phase-3
  rescue only showed `{"censored": "...no_log: true..."}` and a generic "Phase 3
  failed", double-censoring the (secret-free) child error an operator needed. The
  single `fail` message now folds in a **static, secret-free pointer** — re-run
  with `-e svc07_debug_instrumentation=true` to capture the underlying child error
  to a `0600` `.svc07-task84-child.log`, and check `docker logs openbao-openbao-1`
  on the primary guest. Folded into the one play-level `fail` (not a separate
  `debug` task) to honor the thin-orchestrator invariant; full child detail stays
  behind the off-by-default `0600` instrumentation log, never raw child stdout
  (which can carry a token).
- **External-copy removal failed closed on the clean from-scratch path** (feedback
  §2; spec `fix-svc07-external-copy-removal-fresh-mint`): a genuine fresh-mint run
  (Bootstrap_Transit_Token minted **in-memory**, no external copy to remove)
  hard-failed at primary-bootstrap STEP-7 even though OpenBao was already healthy
  and the token already rotated into KV. A new role var
  `openbao_bootstrap_external_copy_expected` (default `true`) gates the outcome: a
  **success no-op** when no external copy exists (in-memory mint), the preserved
  **fail-loud** when a copy was actually supplied and can't be removed. The
  orchestrator sets the signal off the in-memory-mint discriminator and threads the
  dotenv path from the operator's single `cluster_env_file` — removing the hidden
  second `{{ playbook_dir }}/../../.env`. The "external copy must not outlive the
  KV copy" security invariant is fully preserved for the supplied-copy case.
- **Clean-slate needed an undocumented `-e svc07_proxmox_host=`** (feedback §3;
  spec `fix-svc07-clean-slate-proxmox-host-default`): the `svc07_clean_slate`
  branch hard-failed without an argument that appeared only in the error text, even
  though the Proxmox host LAN IP is already in the cluster env as
  `PROXMOX_HOST_LAN_IP`. The host is now **auto-defaulted** from the resolved
  cluster env (`TF_VAR_proxmox_host_lan_ip`) via a `no_log`
  `svc07_cluster_env_proxmox_host` bind folded into `svc07_effective_proxmox_host`
  (an explicit `-e svc07_proxmox_host=` override still wins when supplied; the
  fail-fast assert fires only when **both** sources are empty, naming both
  remedies). `INSTALL-RUNBOOK.md` §A.4 drops the now-optional argument and documents
  the residue reality — `pct destroy <vmid> --purge` already purges the OpenBao
  Raft/audit named volumes inside the LXC, and the SDN zone is a
  `platform-foundation` resource the platform clean-slate owns.

### Notes — deferred operator-feedback items (tracked, not in this release)

- **Feedback §4 — "deploy from a non-pristine host" story** is deferred to its own
  **feature** spec (not a bugfix): a fresh checkout has empty Terraform state and
  cannot see/adopt a host's pre-existing guests + SDN resources. A documented,
  idempotent "reset to from-nothing whatever the current state" / reconcile-reality
  entry point is a larger capability and will be specced separately.
- **Feedback §5 — smaller items:** §5.1 (one source of env truth) is substantially
  resolved by the §2 fix (orchestrated runs now use the single `cluster_env_file`;
  the repo-root `.env` remains only as a deliberate standalone-run fallback). §5.2
  (from-scratch preflight) is substantially met by the existing `svc07_preflight`
  role, which already fails fast before creating any guest on a missing/invalid env
  + token, Proxmox unreachable/auth failure, absent `p20` bridge, no resolvable
  datastore, and missing local prerequisites. §5.3 (ansible-core 2.21
  `INJECT_FACTS_AS_VARS` deprecation noise) is **deferred**: the clean config toggle
  would break 156 bare injected-fact references across 83 files, so silencing it
  properly is a whole-Ansible-tree `ansible_facts.*` migration warranting its own
  spec with full-suite verification — not an ergonomics patch.

## [0.11.1] - 2026-10-30

A CI offline-gate hardening patch (spec `ci-offline-gate-hardening`, an evolution
of `ci-offline-test-pipeline`). **Fixes a real coverage gap**: the
`terraform:fmt-validate` job validated a hand-maintained hardcoded roots list that
had silently never `validate`-checked three roots —
`infra/projects/svc-17-18-observability` (since v0.10.0),
`infra/projects/acmefleet` and `infra/projects/acmefleet/db` (v0.11.0). Replaced
the list with automatic **Root_Discovery** so every root (and any future root) is
validated with no pipeline edit; the first green run surfaced latent
`terraform validate` warnings in `acmefleet/db` that CI had never shown. Also adds
a documented, drift-guarded set of local **Test_Slices** for `infra/tests` so the
64-file tree can be run offline within the routine command budget. Patch bump:
additive CI/verification hardening + docs, no runtime or service behavior change.

### Fixed
- **CI `terraform validate` coverage gap** (spec `ci-offline-gate-hardening`,
  Problem 1): `.gitlab-ci.yml`'s `terraform:fmt-validate` validated a hardcoded
  six-root list, silently skipping `svc-17-18-observability`, `acmefleet`, and
  `acmefleet/db`. A new pure-stdlib `scripts/ci/discover_tf_roots.py` discovers
  every Terraform root under `infra/` by the committed `backend`-block marker
  (comment-robust, nested roots kept, fail-loud on zero roots); a new
  `discover:tf-roots` CI job emits the stable-sorted list as an artifact and
  `terraform:fmt-validate` (`needs:` it) validates each discovered root. A
  newly-added root is now `validate`-checked with no `.gitlab-ci.yml` edit. The
  per-root `init -backend=false -input=false`, `fmt -check -recursive`, and the
  accumulate-don't-stop-at-first-failure loop are unchanged. CI-verified: the gate
  now logs `--- terraform validate <root> ---` for all nine roots, surfacing
  previously-hidden `acmefleet/db` validation warnings.

### Added
- **Local `infra/tests` Test_Slices** (spec `ci-offline-gate-hardening`,
  Problem 2): `infra/tests/slices.py` defines a drift-guarded partition of the
  `infra/tests` tree into named slices, each runnable offline within the ~120s
  routine command budget (the single inherently-slow
  `test_offline_plan_preservation.py` is isolated in its own `plan-preservation`
  slice). `infra/tests/test_slice_completeness.py` enforces the invariant that the
  slice union equals exactly the on-disk `test_*.py` set (no file unassigned, no
  stale entry, no empty slice), so adding a test without slotting it fails offline.
  CI is unchanged — the `pytest:infra` job still runs the whole tree in one
  invocation; the slices are a local-only convenience. Documented in
  `docs/TESTING.md` ("Local slices for `infra/tests`").

### Changed
- **`testing-strategy.md`** — "Offline gate — how CI runs it" now states CI
  `terraform validate` coverage is **Root_Discovery**-driven (not a hardcoded
  list); the runtime-signal note points at the documented Test_Slice mechanism as
  the reproducible within-budget way to run `infra/tests` offline. Cross-references
  `ci-offline-test-pipeline` and the new `ci-offline-gate-hardening` spec.

## [0.11.0] - 2026-10-30

The **per-project consumer path** lands and is proven end-to-end on the throwaway
cluster: a project declares the catalog services it consumes in a
`consumer-manifest.yml`, and the manifest-driven `project-consumer-bootstrap.yml`
orchestrator wires them by COMPOSING the existing per-service onboarders — never
reimplementing them. Three feature specs make this real: **OpenBao workload
AppRole auth** (`openbao-workload-auth`), **ZITADEL SPA/PKCE + two-client
onboarding** (`zitadel-spa-pkce-onboarding`), and the **consumer onboarding
orchestrator + per-project SVC-01 consumer root** (`project-consumer-onboarding`).
A full live acceptance for the `acmefleet` project — a dedicated SVC-01 DB on its
own VLAN 100 coexisting with the shared services on VLAN 20, the OpenBao isolation
triple, a workload AppRole, and a two-client SSO org (public SPA + API) in one
ZITADEL org/project — completed `failed=0`. Seven correctness fixes surfaced by
that live acceptance also land, each fixed in its own spec (never hand-patched).
Minor version bump: all additive (the per-project consumer vertical slice + its
onboarders) plus fixes — no breaking changes. The implemented-services set is
unchanged (SVC-01/06/07/09 + SVC-17/18 + platform prerequisites); this release
adds the per-project CONSUMER path on top of them.

### Added
- **Consumer onboarding orchestrator + per-project SVC-01 consumer root** (spec
  `project-consumer-onboarding`): a per-project PostgreSQL guest on the project's
  OWN VLAN (100+) via the `db/` SVC01_Consumer_Root, plus the manifest-driven
  `ansible/playbooks/project-consumer-bootstrap.yml` 4-phase orchestrator that
  reads a project's `consumer-manifest.yml` and wires its declared DB + SSO +
  secrets by COMPOSING the per-service onboarders (feature-gated per manifest
  block, idempotent/resumable). Ships `scripts/installer/consumer_manifest.py`
  (pure-Python schema validator) and the `acmefleet` scaffold project
  (VLAN 100) with its `INSTALL-RUNBOOK.md`. The first per-project-VLAN SVC-01
  consumer; live-validated end-to-end on the throwaway cluster.
- **OpenBao workload AppRole auth path** (spec `openbao-workload-auth`): the
  `openbao_workload_approle` onboarder mints `auth/approle/role/<slug>-workload`
  bound to `[policy-<slug>]` with manifest-driven TTLs, plus the agent-side
  AppRole login/credential-fetch role, handing the `role_id`/`secret_id` off over
  the PF FR-8 first-secret channel (0600 host file or GitLab CI/CD variable). The
  workload fetches its DB credential + OIDC client secret from OpenBao via its own
  Agent/AppRole at container start — never a plaintext secret in a repo.
  Live-validated.
- **ZITADEL SPA/PKCE + two-client onboarding** (spec
  `zitadel-spa-pkce-onboarding`): the `zitadel-org-provision` role +
  `zitadel_provision.py` helper now onboard MULTIPLE app registrations of multiple
  types (public SPA with PKCE + `NONE` auth, and an API resource server) in ONE
  org/project in a single run, via the `zop_app_registrations` list — a superset
  of the legacy single confidential-web `<slug>-webapp` default (preserved for an
  empty list). Live-validated.

### Fixed
- **Consumer manifest → role app_type/auth_method vocabulary gap** (spec
  `fix-consumer-manifest-app-type-mapping`): `consumer_bootstrap` STEP 4 now maps
  the manifest's descriptive vocabulary (`public-spa`/`confidential-web`/`api`,
  `none`/`basic`/`jwt-profile`) to the `zitadel-org-provision` role's short forms
  (`spa`/`web`/`api`, `none`/`basic`/`jwt`) at the composition boundary — a
  single-source-of-truth mapping with a fail-closed per-entry assert — instead of
  passing the descriptive values through untranslated (which the role rejected
  `unrecognized app_type 'public-spa'`). Manifest schema and role accepted-set
  unchanged; `name`/`redirect_uris` preserved. Live-caught, live-validated.
- **ZITADEL org-provision production-path TLS verification** (spec
  `fix-zitadel-org-provision-production-path-insecure-tls`): the production
  (control-node → Traefik HTTPS) helper invocation now appends a gated
  `--insecure` (new `zop_base_url_tls_skip_verify`, default true for the
  self-signed `traefik_tls_self_signed` mock reality, flip to false once SVC-08 /
  Let's-Encrypt real certs land) so SSO onboarding no longer fails
  `CERTIFICATE_VERIFY_FAILED` against Traefik's self-signed mock cert. The
  dev-guest HTTP path and the helper are unchanged. Live-caught, live-validated.
- **SVC-06 clean-slate OpenBao provision_token residue** (spec
  `fix-svc06-clean-slate-provision-token-residue`): a SVC-06 clean-slate now
  clears the stale ZITADEL `provision_token` FIELD from OpenBao (a field-scoped
  `bao kv patch` — the co-resident `masterkey` and the sibling backing-DB
  `app_password` are left intact, NEVER a whole-entry delete), gated on OpenBao
  reachability with a de-masked failure. Without this, a clean-slate left the
  prior instance's token in OpenBao (a different, untouched guest) and
  zitadel-server's absolute persist idempotency refused to replace it on the next
  re-bootstrap, so a consumer reading it got HTTP 401 `Errors.Token.Invalid`. Now
  the re-bootstrap persists a fresh, coherent PAT. Live-caught, live-validated
  (masterkey confirmed 32 bytes intact after the clear).
- **SVC-06 clean-slate backing-DB residue** (spec
  `fix-svc06-clean-slate-backing-db-residue`): the backing-DB identity
  (`svc06_db_vmid`/`svc06_db_project_slug`/`svc06_db_vlan_id`) is hoisted to
  play-level `vars` so it is visible on the `clean_slate=true` branch (it was only
  in `svc06_provision/defaults`, unloaded on that branch, so VMID 1102 was never
  destroyed), plus a hardened empty-baseline gate (pre-survivor assert + whole-
  token `select('in', stdout.split())`). Live-caught, live-validated.
- **Composed OpenBao onboarder primary delegation** (spec
  `fix-composed-openbao-onboarder-primary-delegation`): `openbao_project_onboard`
  and `openbao_workload_approle` now carry a `delegate_to` ternary on every
  `docker exec`/`cp` task so that when composed on `hosts: localhost` they reach
  the OpenBao primary over SSH (instead of running on the control node →
  `No such container`); the empty default preserves the standalone run-in-place
  behavior byte-for-byte. Live-caught, live-validated.
- **Composed workload-cred handoff writable path** (spec
  `fix-composed-workload-creds-dir-writable-path`): the composed
  `openbao_workload_approle` file-channel handoff writes the workload credentials
  under `$HOME/.openbao-workload/<slug>` owned by the invoking user (not the
  standalone role's `/etc/openbao-workload/<slug>` + root), so the unprivileged
  control-node consumer run can write them. Live-caught, live-validated.
- **SVC-01 per-instance local Terraform state** (spec
  `fix-svc01-local-backend-per-instance-state`): the SVC-01 local backend path is
  now per-instance (`<svc01_state_name>.tfstate`) so two SVC-01 instances (the
  shared-zitadel backing DB and a per-project consumer DB) do not share one state
  file — honoring one-state-per-service.

### Changed
- **README** — the per-project consumer-onboarding row in the implemented-paths
  index is updated to reflect the end-to-end live validation (two-client SSO +
  workload AppRole + per-project-VLAN DB coexistence proven, not merely built).

## [0.10.0] - 2026-10-28

The fifth implemented service lands: **SVC-17/18 (Prometheus + Grafana + Loki
observability)** on three VLAN-20 LXC guests, wiring a v1 scrape set across the four
already-built services at `up==1`. Alongside it, **cross-guest Traefik ingress is
generalized** — each HTTP backend on a separate guest from Traefik now renders and
delegate-copies its own file-provider static route (ADR-0018), converting SVC-06
(ZITADEL, h2c) and SVC-07 (OpenBao, https) onto the mechanism and completing the
http/https/h2c three-scheme set without Docker Swarm. A single authoritative
**dependency-ordered all-services from-scratch walkthrough + reverse-order teardown**
is added to `docs/TESTING.md` and proven live on the throwaway cluster. Six
correctness fixes surfaced by that from-scratch validation also land. Minor version
bump: all additive (one new implemented service, one new cross-cutting ingress
feature, new operator docs) plus fixes — no breaking changes. This release brings the
implemented-services set to SVC-01/06/07/09 + SVC-17/18 + platform prerequisites.

### Added
- **SVC-17/18 — Observability stack (Prometheus + Grafana + Loki)** (spec
  `svc-17-18-observability`, ADR-0017): the shared metrics/dashboards/logs stack on
  THREE VLAN-20 LXC guests (Prometheus+Alertmanager, Grafana, Loki) at
  Host_Index_Authority indices 8/9/10 (`10.0.20.18`/`.19`/`.20`). Prometheus with a
  30-day local TSDB + `file_sd`-generated scrape targets; Grafana fronted by Traefik;
  Loki + Promtail shipping fleet-wide logs; node_exporter/cAdvisor fleet exporters. The
  v1 scrape set wires up the four already-built services (SVC-01/06/07/09) at `up==1`.
  Ships three PERMANENT default-off mock stand-ins (Grafana OIDC until a client is
  registered in SVC-06; self-signed TLS until the SVC-08 CA; GPU `dcgm-exporter` until
  an SVC-23 GPU host) that fail closed when off. Own Terraform root +
  `svc-17-18-bootstrap.yml` 4-phase orchestrator + `svc-17-18-health.yml` +
  `INSTALL-RUNBOOK.md`. Live-validated on the throwaway cluster.
- **ADR-0017**
  (`.kiro/decisions/0017-svc-17-18-three-lxc-split-and-mock-flip-convention.md`): the
  three-LXC split (not the catalog's one-VM) honoring the host-index ledger, the
  per-slot svc_code split (svc17 prometheus/grafana, svc18 loki), and the three
  default-off mock-to-real flip convention.
- **Cross-guest Traefik ingress via file-provider static routes** (specs
  `traefik-cross-guest-ingress`, `svc-07-cross-guest-ingress`,
  `svc-06-cross-guest-ingress`, ADR-0018): each HTTP backend on a SEPARATE guest from
  Traefik now renders its own Route_Fragment (one `http.routers` + one `http.services`
  pointing at the backend's VLAN-20 `IP:port`) and delegate-copies it onto the Traefik
  guest's file-provider dir — solving cross-guest discovery (a host-local `edge` Docker
  network cannot span guests) WITHOUT Docker Swarm (rejected: violates the Compose-only
  constitution). SVC-07 OpenBao (verified https backend) and SVC-06 ZITADEL (h2c
  backend) converted to this mechanism, completing the http/https/h2c three-scheme set.
  `integration-boundaries.md` §1 clarified: a VLAN-20-internal port bound to the
  backend's own VLAN-20 IP and consumed only by Traefik is NOT a second ingress.
  Live-validated.
- **ADR-0018**
  (`.kiro/decisions/0018-traefik-cross-guest-ingress-via-file-provider-static-routes.md`):
  the file-provider static-route mechanism + the §1 clarification; Docker Swarm overlay
  rejected.
- **All-services provision walkthrough** (spec `all-services-provision-walkthrough`): a
  single authoritative dependency-ordered from-scratch bring-up + reverse-order
  teardown of every implemented service in `docs/TESTING.md` (platform-foundation →
  SVC-07 → SVC-09 → SVC-06 incl. its backing SVC-01 → SVC-17/18), each step
  tier-annotated and linking its INSTALL-RUNBOOK, proven live on the throwaway cluster
  cluster. Documents the two default-off dev mocks required pre-SVC-06/pre-SVC-08 and
  the OpenBao-admin-token resolution. The README roadmap is reconciled with the box,
  and the walkthrough is cross-linked from the SVC-01/06/09/17-18 runbooks.

### Changed
- **`integration-boundaries.md` §1** clarified (not rewritten) per ADR-0018: a
  VLAN-20-internal backend port bound to the backend's own VLAN-20 IP and consumed only
  by Traefik is the same private-VLAN-bound-port exception the fleet exporters and Loki
  already use — Traefik stays the sole LAN-facing ingress.
- **SVC-01 / SVC-17/18 OpenBao admin-token resolution** now resolves
  `OPENBAO_ADMIN_TOKEN` process-env → cluster-env-file (so the one-command bring-up
  works without a manual export); SVC-06 still reads it from the process env only.
  `docs/TESTING.md`'s prerequisite + the SVC-01 install runbook are updated to the
  accurate per-service picture.

### Fixed
- **SVC-01 cold-first-run DB-install diagnosability** (spec
  `fix-svc01-db-install-first-run-transient`): the investigation DISPROVED a suspected
  cold-start "transient" (a clean sanctioned-path run converges first-try); the real
  defect was that a wired-but-empty `OPENBAO_ADMIN_TOKEN` failed inside a `no_log`
  Phase-3 step with a generic censored error. Fixed with a fail-fast preflight gate
  (names the var + remedy, secret-free) + a cluster-env-file token fallback, plus a
  fail-fast on an empty `project_slug`. Live-validated; offline guard test added.
- **SVC-17/18 scrape-target multi-inventory discovery + `__param_format` template bug**
  (spec `fix-obs-scrape-targets-multi-inventory`): the configurator now merges every
  generated inventory as SEPARATE `-i` flags so the V1 scrape-set service_role groups
  are visible. Live-validated.
- **SVC-17/18 AC-3 V1_Scrape_Set `up==1`** (spec `fix-obs-ac3-targets-up`): the four
  built services scraped at `up==1` (traefik + zitadel + openbao TLS). Live-validated.
- **SVC-17/18 one-command bring-up OpenBao admin-token bridging** (spec
  `fix-obs-bootstrap-first-run-transient`): the one-command flow bridges
  `OPENBAO_ADMIN_TOKEN` from the cluster env file (previously the child received an
  empty token → delegated `bao kv put` 403). Live-validated.
- **SVC-07 OpenBao `:8200` metrics port-publish** (spec
  `fix-svc07-openbao-metrics-port-publish`): decoupled the metrics port-publish from
  the edge path (AC-3 4/4). Live-validated.
- **SVC-06 org-provision `delegate_to` crash + homelab guest-run path wiring** (spec
  `fix-svc06-org-provision-delegate-to-crash`): fixed. Live-validated.

### Known limitations
- SVC-17/18's Grafana OIDC (SVC-06 client), real TLS (SVC-08 CA), and GPU metrics
  (SVC-23) remain default-off mocks until those dependencies land — by design,
  fail-closed when off.
- SVC-06 still reads `OPENBAO_ADMIN_TOKEN` from the process env only (no
  cluster-env-file fallback yet); its from-scratch bring-up requires the token
  exported.
- Onboarding a sample project (acmefleet/VLAN 100) with a standalone per-project
  SVC-01 is deferred to a future spec (no existing root wires a per-project VNet);
  SVC-01 is validated here via the ZITADEL backing DB.

## [0.9.0] - 2026-10-22

The first substantive feature release since v0.7.x: it stands up **three new
implemented services** — **SVC-09 (Traefik reverse proxy)**, **SVC-01 (PostgreSQL)**,
and **SVC-06 (ZITADEL identity provider)** — adds an **automated offline CI
test/lint gate**, and completes the SVC-06 bring-up end-to-end so a from-scratch
install onboards its first org with **no human-minted token**
(`svc06-org-provision-token-wiring`, ADR-0016). Three correctness fixes surfaced
by the all-services from-scratch validation also land
(`fix-vlan-host-index-collision` / ADR-0015,
`fix-svc07-clean-slate-terraform-data-residue`,
`fix-svc06-zitadel-db-app-password-mismatch`). SVC-07 and the platform
prerequisites were already released; this release brings the implemented-services
set to SVC-01/06/07/09 + platform prerequisites. Minor version bump: all additive
(new services, new CI gate, new feature) plus fixes — no breaking changes.

### Added
- **SVC-09 — Reverse proxy (Traefik)** (spec `svc-09-reverse-proxy`, ADR-0013): the
  shared HTTP/HTTPS ingress + TLS-termination edge on one LXC — a `traefik_install`
  role with a static `traefik.yml` (web/websecure entrypoints, internal metrics,
  `exposedByDefault: false`, read-only Docker socket, HTTP→HTTPS redirect), Docker-label
  backend auto-discovery, a persistent `acme` volume, and ownership of the real
  external `edge` Docker network. Ships two PERMANENT default-off mock stand-ins for
  its not-yet-built dependencies — self-signed TLS (SVC-08 CA) and a dashboard with
  forward-auth disabled (SVC-06 SSO) — that fail closed when off and flip to the real
  path once the dependency lands. Terraform root `infra/projects/svc-09-reverse-proxy/`
  (own state, `prevent_destroy` acme seatbelt) + `INSTALL-RUNBOOK.md`. Live-validated.
- **SVC-01 — SQL database (PostgreSQL)** (spec `svc-01-sql-database`): a
  dedicated-per-project `postgres:17` + `postgres_exporter` stack, delivered as a
  REUSABLE Terraform root (per-slug state) and a `postgres-server` Ansible role behind
  a thin `svc-01-bootstrap.yml` 4-phase orchestrator parameterized by `project_slug`.
  Least-privilege per-project app role, per-flag pgvector/PostGIS/TimescaleDB, nightly
  `pg_dump` backup, and all credentials stored in OpenBao. A `mariadb-server` skeleton
  is selectable via `db_engine` (strict-EU alternative). `INSTALL-RUNBOOK.md`.
  Live-validated on the throwaway cluster.
- **SVC-06 — Identity provider (ZITADEL)** (spec `svc-06-identity-provider`,
  ADR-0014): the shared OIDC/SAML SSO backbone — one ZITADEL LXC (image `v4.18.0`) on
  VLAN 20 fronted by Traefik, backed by its OWN dedicated SVC-01 PostgreSQL instance;
  masterkey + OIDC client secrets held only in OpenBao; idempotent per-project
  org/OIDC-app onboarding via a pure-Python management-API helper. Ships two PERMANENT
  default-off mocks (self-signed TLS, placeholder `edge` network) for dev/offline
  targets. Stood up end-to-end on the throwaway cluster (OIDC discovery HTTP 200,
  issuer `https://auth.platform.example.test`). `INSTALL-RUNBOOK.md`.
- **Automated offline CI test/lint gate** (spec `ci-offline-test-pipeline`): a
  `.gitlab-ci.yml` that runs the offline verification as a BLOCKING gate on every MR
  to `main` (and on `main` after merge) — the four pytest roots as SEPARATE invocations
  (same-named `conftest.py` collision), `yamllint`, `ansible-playbook --syntax-check`,
  and `terraform fmt -check` + `validate` (`-backend=false`, never touching remote
  state). Offline by construction (`pytest.ini` `-m "not requires_infra"`); the
  live/`requires-infra` tier is excluded. The two branch-context meta-tests
  (`scope_guard`, `no_pre_existing_test_fails`) are deselected only on MR/feature
  pipelines and run in full on `main`. Toolchain pinned (Python 3.12 + `requirements.txt`,
  Ansible + Galaxy collections, pinned Terraform). This is the automated realization of
  the offline gate that `testing-strategy.md`'s trip-wire flagged as warranted.
- **SVC-06 zero-human-token org-provision** (spec `svc06-org-provision-token-wiring`,
  ADR-0016): ZITADEL seeds a dedicated `provision-sa` machine user and emits its
  PAT at first-init; `zitadel-server` stores it in OpenBao
  (`secret/proj-shared-zitadel/zitadel` field `provision_token`,
  gen-once/read-back mirroring the masterkey); `zitadel-org-provision` reads it
  from OpenBao by default, with the `ZITADEL_PROVISION_TOKEN` env override
  preserved for manual/CI. A from-scratch bring-up onboards the first org + OIDC
  app with no human-minted token; an idempotent re-run never re-mints. New
  `infra/tests/test_svc06_provision_token_wiring.py`. Live-validated on the
  throwaway cluster.
- **ADR-0016**
  `.kiro/decisions/0016-zitadel-provisioning-token-is-instance-scoped-by-necessity.md`
  (+ project-constitution Decision Log row): the provisioning PAT is
  `IAM_OWNER`-scoped by ZITADEL necessity — creating a new org is instance-level,
  no narrower grant exists, and FirstInstance has no narrower option. Blast radius
  bounded by a dedicated non-human machine user + a bounded `Pat.ExpirationDate` +
  OpenBao-only storage + `no_log` + emit-file scrub.
- **Implemented-services index + CHANGELOG** updated for the newly-shipped
  SVC-01/06/09 (and the token-wiring feature): the `docs/README.md` index lists all
  four implemented services, each linking its `INSTALL-RUNBOOK.md` and spec per
  `structure.md` (the root README already listed them).
- **Per-VLAN host-index ledger** `infra/platform-foundation/host-indices.yaml`
  (ADR-0015) documented in the platform-foundation README.

### Changed
- **`scripts/installer/zitadel_provision.py`** — switched to the ZITADEL v4
  organization API paths (`/v2/organizations`, `/v2/organizations/_search`; the old
  `/management/v1/orgs` returns 404 on v4.18.0), plus non-secret
  `--host-header`/`--insecure` dev-transport knobs (the access token still travels
  only in the child-process env, never argv). The production Traefik path is
  unchanged.
- **Documentation** — the `docs/README.md` implemented-services index is completed
  and its topology diagram IP corrected (ZITADEL `10.0.20.15`, not `.10`);
  `docs/TESTING.md` "where to go deeper" extended to the SVC-01/06/09 runbooks plus
  a zero-human-token note; the root README SVC-06 row notes the no-human-token
  onboarding.

### Fixed
- **SVC-06 ZITADEL backing-DB SASL auth (28P01)** (spec
  `fix-svc06-zitadel-db-app-password-mismatch`): `svc06_openbao_addr` defaulted to
  `""`, disabling the whole OpenBao credential handoff while SVC-01 still set a
  random `shared_zitadel_app` role password — ZITADEL then presented an empty
  password and crash-looped. Fixed by defaulting `svc06_openbao_addr` to the
  OpenBao primary `10.0.20.10` at all three layers, plus a fail-fast in
  `zitadel-server` when OpenBao is wired but the password read is empty.
  Live-validated.
- **Service clean-slate left `terraform_data` residue in state** (spec
  `fix-svc07-clean-slate-terraform-data-residue`): a reported-clean service
  clean-slate left non-guest `terraform_data` resources (the host-index
  ledger-check + `input_guards` anchors) in Terraform state, so the platform
  halt-before-fabric check correctly refused teardown and forced a manual
  `terraform state rm`. Fixed with a provider-free full-state sweep + a tightened
  empty-baseline gate across the svc07/svc09/svc01/svc06 clean-slate roles.
  Live-validated.
- **VLAN-20 host-index/IP collision** (spec `fix-vlan-host-index-collision`,
  ADR-0015): SVC-07's OpenBao primary and SVC-09's Traefik both defaulted to
  `host_index = 0` → both `10.0.20.10`, so Traefik was unreachable when
  co-deployed. Fixed with a committed per-VLAN host-index ledger
  (`host-indices.yaml`) feeding a `proxmox-compute` plan-time uniqueness
  precondition; SVC-09 moved to `host_index = 2` (`10.0.20.12`). General to every
  multi-root-per-VLAN subnet. Live-validated: all five VLAN-20 guests on distinct
  IPs.

### Known limitations
- The SVC-06 provisioning token is `IAM_OWNER`-scoped by ZITADEL necessity
  (ADR-0016) — a leaked token is instance-admin-capable until its PAT expiry;
  mitigated by bounded expiry (operator-shortenable), OpenBao-only storage, and a
  dedicated non-human identity.

## [0.8.0] - 2026-10-01

A **documentation-only** release that polishes the Developer-B front-door
`README.md` ahead of making the repository public. Minor version bump: no code,
provisioning, Ansible, or runtime behavior changes, and no breaking changes — the
bump reflects the substantive rework of the public entry point, not an API change.

### Changed
- **README overhaul for the public launch.** Reworked the accessible front-door
  README: added a table of contents; reframed "cluster" as "Proxmox instance" and
  added an explicit definition of a **project** (your own custom-developed software
  deployed on the same instance); sharpened the "proof is in the deployment"
  framing (build against real, already-deployed services from day one, not mocks);
  expanded the VLAN table with subnet and example-address columns; added an
  **"Addressing by example"** table (how `svc01-100-01` / `10.0.100.10` is derived)
  and a **"How Terraform keeps projects apart"** roots-and-state explainer using an
  apartment-building analogy; and removed the maintainer-oriented "Development"
  section from the consumer front door (the in-depth guidance remains in
  `docs/README.md`).
- **Contributing / mirror positioning updated.** The note now states the primary
  repository at `git.xenopz.com` is **private**, so merge requests are not accepted
  yet, while still welcoming contributions via `CONTRIBUTING.md`.
- **Link + convention integrity preserved.** The implemented-services index keeps
  its **Spec** column (platform prerequisites and SVC-07 each link both their
  `INSTALL-RUNBOOK.md` and their `.kiro/specs/` directory, per `structure.md`); the
  Documentation table's testing-guide link was corrected to `./docs/TESTING.md` and
  the maintainer-README pointer (`./docs/README.md`) re-added. The offline
  link-integrity test (`infra/tests/test_accessible_root_readme_links.py`) covers
  all of this and passes.

### Notes
- One human follow-up the offline test cannot assert: eyeball the GitHub render to
  confirm the `<picture>` light/dark logo switch and the Mermaid diagrams display
  correctly before publishing. Both degrade gracefully on renderers lacking
  support (single-logo `<img>` fallback; Mermaid renders as fenced text).

## [0.7.6] - 2026-10-01

A **documentation-only** release. It restructures the repository's front door so
the public GitHub release mirror leads with an accessible, consumer-oriented
(Developer-B) README, while the in-depth maintainer (Developer-A) documentation
is preserved under `docs/`. No code, provisioning, Ansible, or runtime behavior
changes; no breaking changes; no architectural-boundary or security-posture
changes.

### Added
- **Accessible Developer-B root `README.md` ("The Pudding").** A new front-door
  README aimed at platform consumers landing on the read-only GitHub release
  mirror: what the platform is, a quick-start path (offline + `requires-infra`
  command blocks), an at-a-glance architecture with a Mermaid topology diagram,
  the Tier-1 roadmap, a documentation map, and release-mirror positioning that
  routes development/issues/MRs to the primary repository. It retains the
  implemented-services index (platform prerequisites + SVC-07), each entry linking
  its `INSTALL-RUNBOOK.md` and its spec directory, and references light/dark logo
  assets under `docs/assets/`.
- **Offline link-integrity test** (`infra/tests/test_accessible_root_readme_links.py`,
  12 checks) as the automated evidence for the restructure: file/asset presence,
  `docs/` path prefix-disjointness, intra-repo link + image + anchor-fragment
  resolution (GitHub slugification; external hosts skipped), no-links-into-the-
  staging-bundle, doctest-tier annotation coverage with the two bring-up blocks
  tagged `requires-infra`, implemented-services-index link integrity, and a
  documentation-only git-diff scope guard. Spec:
  `.kiro/specs/accessible-root-readme/`.

### Changed
- **Developer-A documentation relocated into `docs/`.** The previous root
  `README.md` → `docs/README.md` and the root `TESTING.md` → `docs/TESTING.md`,
  with every repository-root-relative link re-prefixed so it still resolves from
  the new depth, and the mutual README↔TESTING links kept as same-folder links.
  Content is otherwise preserved verbatim. The new root README links to both via
  `./docs/README.md` and `./docs/TESTING.md`.
- **Staging bundle removed.** The `The Pudding GitHub README bundle/` staging
  folder was deleted after its README basis and logo assets were extracted to
  their authoritative locations, leaving a single source of truth for the front
  door.

### Notes
- One human follow-up the offline test cannot assert (recorded in the spec's
  `validation.md`): eyeball the GitHub render to confirm the `<picture>`
  light/dark logo switch and the Mermaid diagrams display correctly. Both degrade
  gracefully (single-logo `<img>` fallback; Mermaid renders as fenced text) on
  renderers lacking support.

## [0.7.5] - 2026-10-01

First substantive release since v0.7.0 (v0.7.1–v0.7.4 were no-op webhook-test
tags with identical trees). This is a **patch** release: two Ansible bug fixes in
the SVC-07 OpenBao bring-up plus a large, honest **validation/documentation
reconciliation** — the live acceptance evidence for the SVC-07 end-to-end
from-scratch milestone and its supporting fixes was captured from real
throwaway-cluster runs and recorded across the affected specs, and the spec task
lists were reconciled to match what is actually on `main`. No feature additions,
no breaking changes, no architectural-boundary or security-posture changes.

### Fixed
- **Unsealer readiness probe crashed on empty `bao status` output.** The
  `openbao_init_unseal` role's readiness/JSON-probe expressions used the
  empty-stdout-unsafe Jinja idiom `... | trim | first`, which raises
  `No first item, sequence was empty` on an empty/transient `bao status` body
  (including when `-tls-skip-verify` is omitted against a self-signed cert and the
  TLS error goes to stderr) — aborting the `until` poll instead of retrying.
  Replaced with the empty-safe slice `(... | trim)[:1]` at all 8 readiness/
  status/mounts probe sites in `unsealer_bootstrap.yml`, with a new offline
  regression guard (`tests/installer/test_unsealer_readiness_empty_stdout_guard.py`).
  Behaviour is preserved for every non-empty JSON body; only the empty case now
  retries rather than crashing. Spec:
  `.kiro/specs/fix-svc07-unsealer-readiness-empty-stdout/`.
- **`openbao_init_unseal` sysctl task used the wrong collection FQCN.** Corrected
  to resolve from the pinned `ansible.posix` collection, guarded by the
  `ansible-lint fqcn[canonical]` rule. Spec:
  `.kiro/specs/fix-openbao-sysctl-posix-collection/`.

### Changed
- **Validation evidence + spec task-list reconciliation (no behavior change).**
  Live acceptance from throwaway-cluster runs was recorded, and task lists closed
  to match `main`, across: the Terraform→Ansible handoff (`terraform-ansible-handoff`,
  live provision→generate→configure, Req 6.1–6.3); the SVC-07 automated installer
  from-scratch acceptance (`svc-07-automated-installer`); the primary health-check
  reachability and recreate-churn milestone (`fix-svc07-primary-health-check-reachability`,
  `fix-svc07-primary-recreate-churn` — `docker events` no-post-bootstrap-recreate
  proof); the live-apply backend-init fix (`fix-live-apply-backend-init`); the SDN
  privilege model per ADR-0001 (`fix-sdn-privilege-model`); the SDN NIC double-tag
  fix (`fix-svc07-sdn-nic-double-tag`); the unsealer bootstrap delegation with the
  bug-#9 end-to-end closure (`svc07-unsealer-bootstrap-delegation`); OpenBao swap
  hardening per ADR-0006 (`fix-openbao-swap-hardening`, live unprivileged-LXC init
  re-test); the cluster-env quote-stripping and endpoint-path installer fixes
  (`fix-cluster-env-quote-stripping`, `fix-cluster-env-endpoint-path`); the
  per-host Docker install model per ADR-0003 (`lxc-docker-base-template`, live
  P1/P2); the agent live-test authorization gate (`agent-live-test-authorization`);
  the installer simplification (`svc07-installer-simplification`); and the
  provision-then-test documentation navigation (`docs-provision-then-test-navigation`).
- **Known residual (documented, not blocking):** the live idempotent-re-run
  (`changed=0` against an already-converged cluster) is deferred — the SVC-07
  orchestrator re-run fail-closes by design on an already-initialised unsealer
  without a supplied `OPENBAO_BOOTSTRAP_TRANSIT_TOKEN`; the structural idempotency
  gate is offline-verified. Recorded in the affected specs' `validation.md`.

## [0.7.4] - 2026-11-06

Maintenance release with **no code, documentation, or behavior change** since
v0.7.3. Cut solely to emit another release/tag event for verifying the project's
release webhook integration. The tree is identical to v0.7.3 apart from this
changelog entry.

### Changed
- Nothing functional. This is a no-op release used to trigger and validate the
  release webhook; if you are on v0.7.3 there is nothing to upgrade for.

## [0.7.3] - 2026-11-06

Maintenance release with **no code, documentation, or behavior change** since
v0.7.2. Cut solely to emit another release/tag event for verifying the project's
release webhook integration. The tree is identical to v0.7.2 apart from this
changelog entry.

### Changed
- Nothing functional. This is a no-op release used to trigger and validate the
  release webhook; if you are on v0.7.2 there is nothing to upgrade for.

## [0.7.2] - 2026-11-06

Maintenance release with **no code, documentation, or behavior change** since
v0.7.1. Cut solely to emit a second release/tag event for verifying the project's
release webhook integration. The tree is identical to v0.7.1 apart from this
changelog entry.

### Changed
- Nothing functional. This is a no-op release used to trigger and validate the
  release webhook; if you are on v0.7.1 there is nothing to upgrade for.

## [0.7.1] - 2026-11-06

Maintenance release with **no code, documentation, or behavior change** since
v0.7.0. Cut solely to emit a release/tag event for verifying the project's release
webhook integration. The tree is identical to v0.7.0 apart from this changelog
entry.

### Changed
- Nothing functional. This is a no-op release used to trigger and validate the
  release webhook; if you are on v0.7.0 there is nothing to upgrade for.

## [0.7.0] - 2026-11-06

Adds **Platform Install Simplification** — the post-v1 milestone that reduces the
from-nothing platform bring-up, as experienced by a platform user (Developer B),
to a minimal, documented command set: a **guided config-authoring wizard** plus a
**two-command** bring-up shape, without weakening any architectural boundary,
security posture, or the agent-live throwaway-guard flow. The core design decision
(ADR-0012) is an **author-then-apply** split: interactive prompting is confined to
a single up-front, non-cluster-mutating config-authoring step that produces/
validates the env file and STOPS; the automation phase stays prompt-free,
file-driven, and fail-closed at preflight, and the env file remains the single
source of truth (a fully non-interactive hand-edit / pre-provisioned-file path
stays first-class). Validated by the full offline suite; no live acceptance was
required (the wizard is non-mutating and offline-testable, and the two-command
shape reuses bring-up logic already live-validated by v0.5.0/v0.6.0). Spec:
`.kiro/specs/platform-install-simplification/`.

### Added
- **Guided env-fill wizard** `scripts/installer/cluster_env_wizard.py` — reuses
  `cluster_env.py`'s `SCHEMA` + `validate()` (no schema duplication), prompts for
  the non-secret cluster parameters and writes them to the gitignored env file at
  mode 0600, validates the result, and stops. Invoked by absolute venv path; it
  performs no host/API/Terraform mutation and triggers no bring-up. Offered as one
  way to author the env file — hand-editing or a pre-provisioned file remains
  first-class.
- **Admin-credential hygiene** — the admin bootstrap credential is prompted
  NO-ECHO (`getpass`), held in memory only, and NEVER written to disk or echoed;
  only the least-privilege minted `terraform@pve` token is persisted (0600), by
  the existing identity phase.
- **ADR-0012** `.kiro/decisions/0012-config-authoring-step-permitted-outside-the-prompt-free-automation-phase.md`
  (+ project-constitution Decision Log row) recording the scoped `service-installer.md`
  §2.2 relaxation with invariants I1 (single source of truth) and I2
  (author-then-apply separation).
- **Open-source distribution classification** recorded in `project-constitution.md`
  (previously absent), noting the hybrid self-hosted/internally-operated posture.
- **README platform-user Quickstart** — a new, minimal-friction
  `## Quick start (platform users)` section (guided env-fill + the two bring-up
  commands) linking to the install runbook for depth; the existing developer
  quickstart is renamed `## Development quick start`. Existing OSS entry-point docs
  (`LICENSE.md` Apache-2.0, `CONTRIBUTING.md`, `SECURITY.md`) verified and linked
  from the README Documentation map.
- **Offline tests** `tests/installer/test_cluster_env_wizard.py` (12 tests)
  pinning correctness properties P1–P4: automation-never-prompts, env-file-is-
  single-source-of-truth / schema-reuse, admin-credential-never-persisted, and
  non-secret-authoring-complete-or-fails-closed — plus the mint-mode token-only
  exception.
- **`oss-doc-baseline-followup`** spec stub tracking the deferred `CODE_OF_CONDUCT`
  + the community-participation decision + a wider OSS-doc-baseline audit.
- Two new steering documents: `documentation-strategy.md` and
  `documentation-types.md` (documentation vocabulary + which docs a project
  requires).

### Changed
- `service-installer.md` §2.2 — the "no interactive variable prompts" ban is
  scoped to the automation phase; a single up-front, non-cluster-mutating
  config-authoring step is now explicitly permitted (invariants I1/I2). The
  Ansible-only orchestration rule is unchanged.

### Fixed
- **Mint-mode / API-token validation reconciliation** — `cluster_env.SCHEMA` marks
  the API token mandatory (correct for the non-mint path), but the live
  `platform_preflight` deliberately tolerates a blank token when the host bucket
  mints it first. The wizard now applies a narrow, mint-mode-only exception
  (tolerate a blank API token ONLY when identity-mint is opted in, by reusing
  `cluster_env.resolve` — no schema change), so the wizard's mint-mode happy path
  matches the real bring-up behavior; any other missing mandatory var, or a
  missing token when not minting, still fails closed at authoring time.

## [0.6.0] - 2026-11-05

Adds **Platform Clean-Slate** — the tear-DOWN counterpart to the v0.5.0
prerequisites bootstrap. A `-e clean_slate=true` branch on
`ansible/playbooks/platform-bootstrap.yml` (delegating to a new
`platform_clean_slate` role) returns the shared platform prerequisites layer to a
from-nothing baseline so the from-scratch provision path can be re-run cleanly,
satisfying the `service-installer.md` §4 clean-slate contract the bootstrap
orchestrator previously lacked. The core boundary (ADR-0011): the platform
clean-slate **orchestrates each service's OWN clean-slate** (child
`ansible-playbook` run) so per-service Terraform state stays authoritative and
isolated (`integration-boundaries.md` §5) — it never `pct destroy`s a service
guest nor `terraform destroy`/`state rm`s a service's per-service state, owning
only the `platform-foundation` state + host gateway config. Validated by the full
offline suite plus a live throwaway-cluster acceptance: clean-slate to a
verified-empty baseline (`p20` stays absent across a host reboot), then a
from-scratch bring-up + SVC-07 apply succeeding against the freshly-cleaned
prerequisites, and an operator-confirmed full manual run
(clean-slate → prerequisites → SVC-07) end-to-end. Spec:
`.kiro/specs/platform-clean-slate/`.

### Added
- **Clean-slate branch + role** — `ansible/playbooks/platform-bootstrap.yml`
  gains a `-e clean_slate=true` branch delegating to the new
  `ansible/roles/platform_clean_slate/` role, which runs the destroy-safe
  REVERSE order: throwaway-guard consult → confirmation → file-mediated
  Service_Discovery → per-service Service_Clean_Slate (child run) →
  Fabric_Teardown (`terraform destroy` of `platform-foundation` + `sdn_gateway`
  decommission) → Reboot_Teardown_Step (SDN-absence verify / opt-in reboot,
  no-false-clean) → three-way Verification_Gate.
- **Controls** (all default to the safe/off position): `clean_slate` (route to
  teardown), `clean_slate_confirm=force` (skip the interactive prompt),
  `platform_clean_slate_reboot=true` (opt-in host reboot to clear the stuck SDN
  zone — recommended on a throwaway cluster), `clean_slate_scope=all|fabric-only`,
  `platform_clean_slate_proxmox_host` (fail-closed if unset).
- **Install runbook** — `infra/platform-foundation/INSTALL-RUNBOOK.md` §5 gains
  an automated clean-slate section (5a, primary) reconciled with the manual
  fallback (5b), correct doctest tiers, and a `p20` create↔delete cross-reference.
- **ADR-0011** `.kiro/decisions/0011-platform-clean-slate-orchestrates-service-clean-slates.md`
  (+ project-constitution Decision Log row); an ADR-0010 addendum recording the
  reboot-as-teardown-step finding.
- **Offline drift-guards** — `tests/installer/test_platform_clean_slate_wiring.py`
  pinning correctness properties P1–P6 (guard-before-destruction,
  service-clean-slate-before-fabric-teardown, confirmation-unless-force,
  reboot-opt-in-default-OFF + no-false-clean, three-way gate, boundary invariant),
  and `tests/installer/test_sdn_gateway_vlan_set_normalization.py`. The agent-live
  meta-drift-guard recognizes the new destructive orchestrator role with no new
  leaf-exemption (second cross-service proof).

### Changed
- Bring-up phases in `platform-bootstrap.yml` switched `import_role`→`include_role`
  so a `clean_slate=true` run skips them entirely rather than pushing the phase
  gate down onto tasks (behavior-preserving for the normal bring-up path).
- `ansible/roles/sdn_gateway/` — VLAN-id sets are normalized (a string like `20`
  passed via `--extra-vars` is no longer iterated char-by-char) and the
  decommissioned set is subtracted from the served set, so a decommission of the
  shared VLAN 20 tears its stanza down instead of being re-served. Shared-role
  fix; affects the bring-up gateway path too.

### Fixed
- **Interactive confirmation prompt could never be confirmed** — the clean-slate
  `ansible.builtin.pause` used both `prompt:` and `seconds:` (timed mode discards
  typed input), so typing `yes` was ignored and the run always aborted; only
  `-e clean_slate_confirm=force` worked. Switched to a prompt-only pause (Option
  B); the P3 drift-guard now asserts no `seconds:`/`minutes:` so it cannot regress.
- **Stuck-SDN-zone reboot documentation** — the 5a runbook now recommends
  `-e platform_clean_slate_reboot=true` on the first run (the survive-then-halt
  case is the common one) and documents the fail-closed halt as expected behavior
  with its one-line remedy, instead of surfacing the flag only after a failed run.
- **Three live-found fixes** (all fail-closed — nothing wrongly destroyed): the
  Proxmox host address is threaded into each child clean-slate via a
  service-agnostic `proxmox_host_var` catalog field; the verification gate counts
  only REAL resources via per-row `state_ignore_patterns` (tolerating inert
  `terraform_data.*` module anchors) instead of "zero state lines"; and the SDN
  absence probe no longer misreads `Device "p20" does not exist` as present.

## [0.5.0] - 2026-11-04

Adds **Platform Prerequisites Bootstrap** — a single config-driven Ansible
orchestrator (`ansible/playbooks/platform-bootstrap.yml`) that takes a fresh
Proxmox cluster from nothing to a state where any catalog service can be
provisioned: the `terraform@pve` identity + token, the base LXC/VM template, the
shared SDN VLAN-20 fabric, and the Proxmox host L3 gateway — plus
developer-workstation reachability. Mirrors the SVC-07 installer UX (edit
`cluster.env`, run one command) and reuses existing mechanisms (the
`platform-foundation` Terraform root, the `sdn_gateway` role, `cluster_env.py`,
the agent-live throwaway guard) rather than reimplementing them. Validated by the
full offline suite plus a live from-nothing acceptance on the throwaway cluster
(host+api bootstrap → SVC-07 from-scratch apply reaching healthy → devmachine
apply idempotent). Spec: `.kiro/specs/platform-prerequisites-bootstrap/`.

### Added
- **Config-driven orchestrator** `ansible/playbooks/platform-bootstrap.yml` with
  selectable buckets via `-e bootstrap_scope=all|host|api|devmachine`
  (comma-list), `platform_preflight` running first for every invocation, and
  per-phase block/rescue naming.
- **Roles**: `platform_preflight` (resolve/validate cluster.env + fail-closed
  per-bucket & cross-bucket preconditions), `platform_pve_identity` (opt-in
  `pveum` mint of the least-privilege `terraform@pve` role/user/token, `no_log`,
  token persisted at 0600 — default OFF), `platform_host_prep` (idempotent
  `pveam` ensure-template), `platform_api` (child-process `terraform apply` of
  `platform-foundation`), `platform_gateway` (host L3 SDN gateway via the
  existing `sdn_gateway` role), `platform_devmachine` (emit-by-default /
  apply-after-GO static route + `~/.ssh/config` pin).
- **cluster.env schema extension** (`scripts/installer/cluster_env.py`) — new
  OPTIONAL host-prep / gateway / dev-machine rows (per-bucket mandatory-ness
  decided by the orchestrator), with the admin bootstrap credential + API token
  never surfaced in a human-facing message; delimited subsections in
  `cluster.env.example`.
- **Throwaway-guard consult** wired into all destructive phases (host, api,
  gateway), gated `when: agent_live_run`, before any mutation; the agent-live
  meta-drift-guard generalized to recognize destructive orchestrator PLAYBOOKS
  (first cross-service proof beyond SVC-07).
- **Install runbook** `infra/platform-foundation/INSTALL-RUNBOOK.md` — a
  provision-then-test walkthrough with correct doctest tiers, plus a manual
  clean-slate reset section (incl. the required host reboot to clear the stale
  SDN zone/bridge). README implemented-index entry.
- **Offline drift-guards** pinning the seven correctness properties (bucket
  selection, PVE-identity opt-in + secret hygiene + least-privilege,
  ensure-template idempotence, api token precondition, devmachine emit-default,
  guard wiring, cluster.env parse).

### Changed
- Extended `cluster_env.py` SCHEMA additively (new optional rows only) — no
  existing mandatory var, alias, or the pure parse/resolve/validate contract
  changed; SVC-07 callers unaffected.

### Fixed
- **Phase order identity→api→gateway (ADR-0010)** — the host L3 gateway binds
  `.1` to the SDN VNet bridge `p<vlan>` that the api bucket's `terraform apply`
  creates, so it is sequenced as its own phase AFTER the api bucket; the original
  host→api order could not satisfy this on a true clean slate. A preflight
  cross-bucket precondition fails closed if `host` runs without `api` and the
  bridge is absent.
- **Minted token needs `SDN.Use` (ADR-0009)** — the least-privilege
  `terraform@pve` role gained `SDN.Use` (guest-NIC attach to an existing VNet,
  per NET-00 §6) in addition to `SDN.Allocate`/`SDN.Audit`, so a service apply
  can place guests onto the shared VNet; never `Administrator`.

## [0.4.0] - 2026-09-27

Adds **Agent Live-Test Authorization** — a service-agnostic, off-by-default
safety control that lets the Kiro agent run destructive live operations
(from-scratch bring-ups, `clean_slate` resets, `terraform apply`/`destroy`)
against a **designated throwaway Proxmox cluster only**, behind a per-run
interlock and a machine-checked, fail-closed cluster-identity guard. Validated by
the full offline suite plus a live positive+negative acceptance on the throwaway
cluster. Spec: `.kiro/specs/agent-live-test-authorization/`.

### Added
- **Throwaway-cluster authorization guard** (`scripts/installer/throwaway_guard.py`)
  — a pure, offline-testable decision core (`decide` / `normalize_host` /
  `is_armed` / `parse_services_scope`) plus a thin `main()` CLI. AUTHORIZED only
  when the `AGENT_LIVE_AUTHORIZED` interlock is armed AND (any
  `AGENT_LIVE_AUTHORIZED_SERVICES` scope grants the service) AND the resolved
  cluster identity (normalized endpoint host + exact node name) is on the
  allowlist; fails CLOSED on any ambiguity. Reads only the non-secret identity —
  never a credential.
- **Committed, non-secret allowlist** (`scripts/installer/throwaway-clusters.yml`)
  of throwaway-cluster identities.
- **Isolated agent env source** — `.env.throwaway.example` (committed template;
  `.env.throwaway` gitignored) distinct from a developer's manual `.env`, so an
  automated agent run cannot target a developer's separate Proxmox. The interlock
  is an environment variable set per run, never a committed file key.
- **SVC-07 reference wiring** — the guard is consulted (consult + INFO decision
  log + rc-assert, gated `when: agent_live_run`) in `svc07_clean_slate` before
  any destroy and in `svc07_preflight` before the first Proxmox call.
- **Meta-drift-guard** (`tests/installer/test_agent_live_wiring_coverage.py`) —
  enforces that every destructive-live orchestrator entry point carries the guard
  consult, so a future service cannot ship an unguarded destructive path.
- **Steering** — a new "Agent Live-Test Authorization" subsection in
  `testing-strategy.md`, cross-referenced from `dev-workflow.md` and
  `security-standards.md`.

### Changed
- **`normalize_host` scheme comparison** is case-insensitive (`re.IGNORECASE`) so
  the allowlist host match honors the "scheme ignored" contract
  (`HTTPS://Node.LAN` == `https://node.lan`).
- **SVC-07 install runbook** gains an "Agent-driven acceptance (throwaway
  cluster)" walkthrough with correct doctest tiers, and the `.env.throwaway`
  operator SSH public key is documented as required for a from-scratch bring-up.

### Security
- The control only NARROWS what may act on live infrastructure; unarmed operator
  runs are byte-for-byte unchanged. The interlock is a local-development
  affordance — never in CI/acceptance/production. The guard is defense-in-depth
  atop operator-scoped Proxmox tokens: even a mis-scoped token cannot drive a
  destructive agent run against a non-allowlisted cluster. No secret value is
  read, logged, or embedded (pinned by a sentinel-token non-secrecy test).

### Known limitations
- Only SVC-07 is wired as the reference consumer; the meta-drift-guard enforces
  the pattern for future services. Cross-service resource-scoping on a shared
  throwaway cluster (one service's clean-slate vs another's guests) is a noted
  future follow-up, out of scope here.

## [0.3.0] - 2026-09-27

Maintainability rework of the **SVC-07 (OpenBao) Day-0 installer** — extracts the
~1900-line orchestrator monolith into five focused Ansible roles behind a
189-line thin orchestrator, with **zero behavioral change to the working install
path** plus four targeted hygiene/correctness fixes. Validated by the full
offline suite and a live from-scratch bring-up on the cluster (green Phase 4,
`PLAY RECAP ... failed=0`, exit 0). Spec:
`.kiro/specs/svc07-installer-simplification/`.

### Added
- **Five SVC-07 installer roles** — `svc07_preflight` (Phase 1), `svc07_provision`
  (Phase 2), `svc07_bootstrap` (Phase 3), `svc07_handoff` (Phase 4), and
  `svc07_clean_slate` (reset branch); the phase logic moved into them verbatim.
- **`svc07-health.yml` child configurator play** — the Phase-4 two-stage
  recreate-robust health gate (`docker inspect` → `docker exec bao status`) now
  runs `hosts: openbao` natively on the guest, invoked by `svc07_handoff` via
  `ansible-playbook -i {{ svc07_generated_inventory }}`.
- **Consolidated, guarded debug includes** — `svc07_bootstrap/tasks/debug_probes.yml`
  (Phase 3) and `ansible/playbooks/tasks/svc07-health-debug-probes.yml` (Phase 4),
  each imported once under `when: svc07_debug_instrumentation | default(false) | bool`.
- **Offline drift-guard tests** pinning correctness properties P1–P8 in
  `tests/installer/` (thin play, entry unchanged, secret hygiene, no-delegate_to
  health, swap-gate, health child-run selection, clean-slate purge, debug
  consolidation), plus a regression guard for the child-play var-scope fix.

### Changed
- **`svc-07-bootstrap.yml` thinned to a 189-line orchestrator** — exactly five
  `import_role` calls wrapped in per-phase `block`/`rescue` phase-naming; no inline
  phase tasks. The Developer B entry command is unchanged.
- **`terraform_clean_slate`** now issues `pct destroy <vmid> --purge` (scoped to the
  two SVC-07 VMIDs 1070/1071) so a guest's backing volumes are purged with it — no
  more manual Proxmox-GUI deletion before a from-scratch reinstall.
- **`INSTALL-RUNBOOK.md`** updated for the five-role layout, the child-play health
  gate, `--purge` clean-slate, and the restored secret-hygiene posture (doctest
  tiers preserved); README implemented-services index extended with this spec.

### Fixed
- **Secret hygiene restored** — the primary-bootstrap task is `no_log: true` again
  (the baseline carried a preserved `no_log: false` debug edit that revealed the
  Admin token in the run log); every token-handling task defaults to `no_log: true`,
  with dev exposure only via off-by-default opt-ins routed to 0600 gitignored
  artifacts.
- **Child-play variable scope** — the `svc07_handoff` role bridges the health-gate
  knobs (`svc07_openbao_primary_container_name`, `svc07_openbao_bao_bin`,
  `svc07_openbao_primary_tls_skip_verify`, retry budget) into the standalone
  `svc07-health.yml` child play via `-e`; without this the child play (which does
  not load the role's defaults) threw `'svc07_openbao_primary_container_name' is
  undefined` at argv render — caught by the live acceptance and now guarded offline.

### Security
- No secret value reaches any log at the default posture; the completion banner
  references `OPENBAO_ADMIN_TOKEN` by name only. Clean-slate destruction stays
  scoped to the two SVC-07 VMIDs — never a global/cross-tenant volume prune.

## [0.2.0] - 2026-09-22

First platform release delivering **SVC-07 (OpenBao) secrets manager** end-to-end,
the **Terraform → Ansible provisioning handoff**, and the **SDN VLAN network
foundation**, validated from-scratch on the live cluster.

### Added
- **SVC-07 Secrets Manager (OpenBao)** — full buildout: two-LXC primary + Transit
  unsealer topology, Ansible roles (`openbao_install`, `openbao_init_unseal`,
  `openbao_project_onboard`), one-time bootstrap (init/unseal/engines/audit,
  Root_Token revoke), and per-project onboarding creating the isolation triple
  (`policy-<slug>`, `auth/jwt/role/<slug>-ci`, KV path). Includes the SVC-07
  Terraform root and its `INSTALL-RUNBOOK.md` provision-then-test walkthrough.
- **Opt-in platform-admin token bootstrap mint** — homelab/no-ZITADEL onboarding
  path (off by default; obtains admin tokens via OIDC/ZITADEL in production).
- **Terraform → Ansible handoff** — one-directional, file-mediated dynamic
  inventory generator (`generate_inventory.py`) rendered from `terraform output`.
- **SDN VLAN gateway reachability** (`sdn_gateway` role, ADR-0004) — Proxmox host
  as L3 router/firewall for SDN VLAN subnets, developer static-route path.
- **Canonical clean-slate reset** (`terraform_clean_slate`) — guarded `pct destroy`
  + `terraform state rm` for from-scratch rebuilds.
- **Repository governance files** — `LICENSE.md` (Apache-2.0), `SECURITY.md`,
  `CONTRIBUTING.md`, `AI_USAGE.md`, `NOTICE.md`.

### Changed
- **LXC base template / Docker install** (ADR-0003, supersedes ADR-0002) — services
  boot the stock `debian-12-standard` template; the `common` role installs Docker +
  Compose per host (no custom pre-baked template).
- **OpenBao swap hardening** (ADR-0006) — encrypted host swap + per-container
  `memory.swap.max=0`; removed the in-container `vm.swappiness` write and
  `IPC_LOCK`, pinned `disable_mlock = true`.

### Fixed
- **Onboard `projects.yaml` path** — re-anchored the registry default two levels up
  to the repo root (was resolving to a non-existent `ansible/infra/...` path).
- **Onboard TLS verification** — every `bao` call now conditionally splices
  `-tls-skip-verify` (gated on the mock-cert toggle); added an off-by-default
  `openbao_dev_expose_secrets` debug affordance.
- **Onboard jwt-role write** — sends `bound_claims` as a JSON map on stdin instead
  of a stringified `key=value` positional (OpenBao rejected the string with a 400).
- **Platform-admin token mint** — use `-orphan` so the Root_Token revoke does not
  cascade-revoke it.
- Onboard registry read and clean-slate state ops correctly delegate to the control
  node with `become: false`; OpenBao audit stanza fixed to two-label HCL; SVC-07
  metrics listener telemetry sub-block; unsealer bootstrap fixes.

### Security
- Unsealer seal-API intra-VLAN scoping investigated and recorded as a known
  limitation (ADR-0007/ADR-0008); NIC-firewall approach reverted after live testing.

### Known limitations
- Real GitLab CI-JWT / ZITADEL OIDC IdP wiring is deferred (homelab uses the opt-in
  admin-token mint until SVC-06/ZITADEL is deployed).
- A mock-cert (`openbao_tls_self_signed=true`) onboard run must pass that flag
  explicitly; auto-deriving the mock-cert state is a recorded follow-up.

## [0.1.0] - 2026-09-04

### Added
- First stable release of the Developer Services Platform foundation (Proxmox +
  Terraform `bpg/proxmox` + Ansible; SDN VLAN-per-project addressing; offline
  test suite made offline-by-construction).

[Unreleased]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.19.0...HEAD
[0.19.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.18.0...v0.19.0
[0.18.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.17.0...v0.18.0
[0.17.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.16.0...v0.17.0
[0.16.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.15.0...v0.16.0
[0.15.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.14.0...v0.15.0
[0.14.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.13.0...v0.14.0
[0.13.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.12.0...v0.13.0
[0.12.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.11.3...v0.12.0
[0.11.3]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.11.2...v0.11.3
[0.11.2]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.11.1...v0.11.2
[0.11.1]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.11.0...v0.11.1
[0.11.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.10.0...v0.11.0
[0.10.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.9.0...v0.10.0
[0.9.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.8.0...v0.9.0
[0.8.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.6...v0.8.0
[0.7.6]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.5...v0.7.6
[0.7.5]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.4...v0.7.5
[0.7.4]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.3...v0.7.4
[0.7.3]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.2...v0.7.3
[0.7.2]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.1...v0.7.2
[0.7.1]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.7.0...v0.7.1
[0.7.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.6.0...v0.7.0
[0.6.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.5.0...v0.6.0
[0.5.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.4.0...v0.5.0
[0.4.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.3.0...v0.4.0
[0.3.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.2.0...v0.3.0
[0.2.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/compare/v0.1.0...v0.2.0
[0.1.0]: https://git.xenopz.com/xenopzsd_internal/devinfra/-/releases/v0.1.0
