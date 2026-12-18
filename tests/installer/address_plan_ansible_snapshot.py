"""Rendered Ansible role snapshots for the address plan (spec: platform-address-plan, phases 3 and 4).

Renders, with Ansible's own templating engine and a fixed set of inputs:

* every value of the role's ``defaults/main.yml``,
* every string argument of every task in the listed task files (``cmd``,
  ``argv``, ``--dest=…`` items, template ``dest`` and so on), once per input
  case and once per loop item when the task loops over a list it can resolve,
* every listed template.

A value that cannot be rendered offline (it reads a registered result or a
fact) is recorded as ``{"unrendered": <raw text>}``; the address-carrying
values all render.

Run as a script to (re)generate a golden from the current tree::

    ~/venv/devinfra/bin/python tests/installer/address_plan_ansible_snapshot.py --write sdn_gateway

The golden of each phase is generated from ``main`` before the phase changes the
roles it covers (R3, AC-1).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import yaml  # noqa: E402
from ansible.parsing.dataloader import DataLoader  # noqa: E402
from ansible.plugins.loader import add_all_plugin_dirs  # noqa: E402
from ansible.template import Templar, trust_as_template  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible" / "roles"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "address-plan"

#: The inputs a play would give; fixed so the snapshot is stable.
#: The facts ``platform_address`` sets for index 0. Only :func:`render_value` adds them; the snapshots render without them, so the
#: goldens and the N = 1 checks see exactly what each case passes.
PLAY_N0 = {"platform_index": 0, "platform_net_prefix": "10.0"}
COMMON_INPUTS = {
    "ansible_managed": "Ansible managed",
    "inventory_hostname": "pve-test",
    "ansible_host": "192.168.0.50",
}

_VLAN_CASES = [{"sdn_gateway_vlan_id": v} for v in (20, 100, 254)]

#: role -> what to render. ``inputs`` are play-level variables; ``task_files``
#: and ``templates`` map a file to its input cases.
CASES: dict[str, dict] = {
    "sdn_gateway": {
        "inputs": {
            "sdn_gateway_admin_source_cidr": "192.168.0.0/24",
            "sdn_gateway_active_vlan_ids": [20, 100],
            "sdn_gateway_decommissioned_vlan_ids": [254],
            "sdn_gateway_served_project_vlan_ids": [100],
        },
        "task_files": {
            "configure.yml": _VLAN_CASES,
            "teardown.yml": _VLAN_CASES,
            "isolation.yml": [{}],
            "openbao_unsealer_scoping.yml": [{}],
            "openbao_unsealer_scoping_teardown.yml": [{}],
        },
        "templates": {"interfaces.d-vlan-gateway.j2": _VLAN_CASES},
    },
}

#: Play-level inputs for roles rendered with the generic case (phase 4): only what their address-carrying values need.
_PROJECT = {"project_slug": "acmefleet", "consumer_vlan_id": 100, "consumer_repo_root": "/repo"}
_ROLE_INPUTS = {
    "consumer_credential_refresh": _PROJECT,
    "consumer_handoff": _PROJECT,
    "consumer_provision": _PROJECT,
    "obs_bootstrap": {"ansible_env": {"HOME": "/home/operator"}, "role_path": "/repo/ansible/roles/obs_bootstrap"},
    "openbao_install": {"openbao_role": "primary", "playbook_dir": "/repo/ansible/playbooks",
                        "openbao_transit_token": "<transit-token>"},
    "platform_devmachine": {"cluster_env_file": "cluster.env", "platform_devmachine_lan_ip": "192.168.0.50",
                            "platform_devmachine_served_vlans": [20, 100],
                            "platform_devmachine_ssh_identity": "/home/operator/.ssh/id_ed25519",
                            "ansible_env": {"HOME": "/home/operator"}, "platform_repo_root": "/repo",
                            "platform_venv_python": "/home/operator/venv/devinfra/bin/python"},
    "svc01_handoff": {"project_slug": "acmefleet", "vlan_id": 100, "host_index": 0, "svc01_repo_root": "/repo"},
    "svc01_provision": {"project_slug": "acmefleet", "vlan_id": 100, "host_index": 0, "svc01_repo_root": "/repo"},
    "svc08_bootstrap": {"svc08_platform_domain": "example.test", "svc08_repo_root": "/repo"},
}
for _role, _inputs in _ROLE_INPUTS.items():
    CASES.setdefault(_role, {})["inputs"] = _inputs
#: The workstation routes in both scopes: one /16 for the platform, or one /24 per served VLAN.
CASES["platform_devmachine"]["task_files"] = {
    "main.yml": [{"platform_devmachine_route_scope": "platform_range"}, {"platform_devmachine_route_scope": "per_vlan"}],
}

_TASK_KEYS_SKIPPED = {"name", "when", "loop", "with_items", "loop_control", "register", "changed_when", "failed_when",
                      "no_log", "tags", "become", "delegate_to", "run_once", "until", "retries", "delay", "notify",
                      "listen", "check_mode", "ignore_errors", "environment", "vars", "args"}


def _trust(value):
    if isinstance(value, str):
        return trust_as_template(value)
    if isinstance(value, list):
        return [_trust(v) for v in value]
    if isinstance(value, dict):
        return {k: _trust(v) for k, v in value.items()}
    return value


_NOW = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")

#: The clock of every render: Jinja's now() reads it, so a value computed from the date (an age in days) does not move at midnight.
#: The day the goldens were taken.
FIXED_NOW = __import__("datetime").datetime(2026, 12, 12, 12, 0, 0)


class _FixedClock:
    """Stands in for the ``datetime`` module that Ansible's ``now()`` reads: ``datetime.datetime.now()`` is :data:`FIXED_NOW`."""

    import datetime as _real

    timezone = _real.timezone

    class datetime(_real.datetime):  # noqa: N801 (mirrors the module attribute)
        @classmethod
        def now(cls, tz=None):
            value = FIXED_NOW.replace(tzinfo=__import__("datetime").timezone.utc) if tz else FIXED_NOW
            return cls.fromtimestamp(value.timestamp(), tz) if tz else cls(*value.timetuple()[:6])


@__import__("contextlib").contextmanager
def _fixed_clock():
    from ansible._internal._templating import _jinja_plugins

    real = _jinja_plugins.datetime
    _jinja_plugins.datetime = _FixedClock
    try:
        yield
    finally:
        _jinja_plugins.datetime = real


def _plain(value):
    """Rendered value -> plain JSON-able data (Ansible returns tagged/lazy containers); ``now()`` stamps become ``<NOW>``."""
    if isinstance(value, str):
        return _NOW.sub("<NOW>", str(value))
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return str(value)


def _with_controller(variables: dict) -> dict:
    """The play runs on the controller (``localhost``), so ``hostvars['localhost']`` holds the same platform facts that
    ``platform_address`` set. Values that delegated tasks use in connection vars read them from there (AC-12 run 1)."""
    facts = {k: variables[k] for k in ("platform_index", "platform_net_prefix") if k in variables}
    if not facts or "hostvars" in variables:
        return variables
    return {**variables, "hostvars": {"localhost": facts}}
class _Renderer:
    def __init__(self, role: str, variables: dict):
        self.role_dir = ROLES / role
        add_all_plugin_dirs(str(self.role_dir))
        defaults_file = self.role_dir / "defaults" / "main.yml"
        self.defaults = yaml.safe_load(defaults_file.read_text(encoding="utf-8")) or {} if defaults_file.is_file() else {}
        self.base = {**_trust(self.defaults), **_trust(COMMON_INPUTS), **_trust(variables)}
        self.loader = DataLoader()

    def render(self, value, extra: dict | None = None):
        templar = Templar(loader=self.loader, variables=_with_controller({**self.base, **_trust(extra or {})}))
        try:
            with _fixed_clock():
                return _plain(templar.template(_trust(value)))
        except Exception as exc:  # noqa: BLE001 - an offline render reads no registered results or facts
            if os.environ.get("ADDRESS_PLAN_RENDER_DEBUG"):
                print(f"unrendered in {self.role_dir.name}: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
            return {"unrendered": _plain(value)}

    def defaults_view(self) -> dict:
        return {key: self.render(value) for key, value in sorted(self.defaults.items())}

    def _walk(self, tasks, case: dict, out: list, prefix: str = "") -> None:
        for index, task in enumerate(tasks or []):
            if not isinstance(task, dict):
                continue
            name = task.get("name", "?")
            # A name that states an address through the prefix is rendered, so it reads as the address it describes.
            if isinstance(name, str) and "platform_net_prefix" in name:
                name = self.render(name, case)
            label = f"{prefix}{index}:{name}"
            for nested in ("block", "rescue", "always"):
                if nested in task:
                    self._walk(task[nested], case, out, prefix=f"{label}/{nested}/")
            if any(k in task for k in ("block", "rescue", "always")):
                continue
            items = [None]
            loop = task.get("loop", task.get("with_items"))
            if loop is not None:
                rendered = self.render(loop, case)
                items = rendered if isinstance(rendered, list) and rendered else [None]
            loop_var = (task.get("loop_control") or {}).get("loop_var", "item")
            args = {k: v for k, v in task.items() if k not in _TASK_KEYS_SKIPPED}
            if isinstance(task.get("args"), dict):
                args["args"] = task["args"]
            task_vars = task.get("vars") if isinstance(task.get("vars"), dict) else {}
            for item in items:
                extra = {**case, **task_vars}
                if item is not None:
                    extra[loop_var] = item
                rendered = self.render_leaves(args, extra)
                out.append({"task": label, "item": item, "args": rendered})
            # A set_fact that renders offline is visible to the tasks after it, as in a play.
            facts = task.get("ansible.builtin.set_fact", task.get("set_fact"))
            if isinstance(facts, dict) and loop is None:
                for key, value in facts.items():
                    if key == "cacheable":
                        continue
                    value_rendered = self.render(value, {**case, **task_vars})
                    if not (isinstance(value_rendered, dict) and set(value_rendered) == {"unrendered"}):
                        case[key] = value_rendered

    def render_leaves(self, value, extra: dict):
        """Render each string on its own, so one value that reads a registered result leaves the others rendered."""
        if isinstance(value, dict):
            return {str(k): self.render_leaves(v, extra) for k, v in value.items()}
        if isinstance(value, list):
            return [self.render_leaves(v, extra) for v in value]
        return self.render(value, extra)

    def task_file(self, name: str, cases: list[dict]) -> list:
        tasks = yaml.safe_load((self.role_dir / "tasks" / name).read_text(encoding="utf-8"))
        result = []
        for case in cases:
            rendered: list = []
            self._walk(tasks, dict(case), rendered)  # a copy: set_fact results stay inside this case
            result.append({"case": case, "tasks": rendered})
        return result

    def template(self, name: str, cases: list[dict]) -> list:
        text = (self.role_dir / "templates" / name).read_text(encoding="utf-8")
        return [{"case": case, "text": self.render(text, case)} for case in cases]


def generic_case(role: str) -> dict:
    """Every task file and every template of a role, each with one case (no extra inputs)."""
    base = ROLES / role
    tasks = sorted(p.name for p in (base / "tasks").glob("*.yml")) if (base / "tasks").is_dir() else []
    templates = sorted(p.relative_to(base / "templates").as_posix() for p in (base / "templates").rglob("*")
                       if p.is_file() and p.name != ".gitkeep") if (base / "templates").is_dir() else []
    return {"inputs": {}, "task_files": {t: [{}] for t in tasks}, "templates": {t: [{}] for t in templates}}


def render_value(value, variables: dict | None = None):
    """One value as a play renders it (Ansible's templating, nested Jinja resolved), with ``variables`` in scope.

    The play is one that imported ``platform_address`` with index 0 (``PLAY_N0``): the roles have no fallback for the prefix any
    more (fail closed, AC-11), so a play without the import cannot render an address. ``variables`` may set another index. Tests
    that pin a default's N = 0 value use this so they keep checking the value after the default became a template.
    """
    templar = Templar(loader=DataLoader(),
                      variables=_with_controller({**_trust(PLAY_N0), **_trust(COMMON_INPUTS), **_trust(variables or {})}))
    with _fixed_clock():
        return _plain(templar.template(_trust(value)))


def render_role(role: str, extra_vars: dict | None = None) -> dict:
    spec = {**generic_case(role), **CASES.get(role, {})}
    r = _Renderer(role, {**spec.get("inputs", {}), **(extra_vars or {})})
    return {
        "defaults": r.defaults_view(),
        "tasks": {name: r.task_file(name, cases) for name, cases in spec.get("task_files", {}).items()},
        "templates": {name: r.template(name, cases) for name, cases in spec.get("templates", {}).items()},
    }


def snapshot(roles: list[str], extra_vars: dict | None = None) -> dict:
    return {role: render_role(role, extra_vars) for role in roles}


PLAYBOOKS = REPO / "ansible" / "playbooks"


def render_playbook(name: str, extra_vars: dict | None = None) -> dict:
    """Every play's ``vars`` and the string arguments of its tasks, rendered with the play's vars."""
    plays = yaml.safe_load((PLAYBOOKS / name).read_text(encoding="utf-8")) or []
    out = []
    for play in plays:
        if not isinstance(play, dict) or "hosts" not in play:
            continue
        r = _Renderer.__new__(_Renderer)
        r.role_dir = PLAYBOOKS
        r.defaults = play.get("vars") or {}
        r.base = {**_trust(r.defaults), **_trust(COMMON_INPUTS), **_trust(extra_vars or {})}
        r.loader = DataLoader()
        rendered: list = []
        for section in ("pre_tasks", "tasks", "post_tasks"):
            r._walk(play.get(section), {}, rendered, prefix=f"{section}/")
        out.append({"hosts": play["hosts"], "vars": r.defaults_view(), "tasks": rendered})
    return {"plays": out}


#: Phase 4: every role and playbook that named a 10.0 address on main after phase 3 (the guard's list).
PHASE4_ROLES = sorted("""
consumer_bootstrap consumer_clean_slate consumer_credential_refresh consumer_expose consumer_handoff consumer_preflight
consumer_provision consumer_ready_guest consumer_status dns_records_sync docker-compose-app garage_bucket_provision
garage_install hello_workload_deploy mailcatcher_clean_slate mailcatcher_handoff mailcatcher_install mailcatcher_provision
mariadb-server obs_bootstrap obs_clean_slate obs_handoff obs_provision observability_stack openbao-agent openbao_init_unseal
openbao_install openbao_project_onboard openbao_workload_approle pdns_install pki_ca platform_devmachine postgres-server
promtail_agent svc01_handoff svc01_provision svc03_bootstrap svc03_clean_slate svc06_bootstrap svc06_clean_slate
svc06_handoff svc06_provision svc07_bootstrap svc07_clean_slate svc07_provision svc08_bootstrap svc09_handoff
svc09_provision svc10_bootstrap svc10_handoff svc10_provision traefik_install traefik_route zitadel-org-provision
zitadel-server zitadel-user-provision zitadel_smtp_catcher
""".split())
PHASE4_PLAYBOOKS = sorted("""
mailcatcher-bootstrap.yml project-consumer-bootstrap.yml svc-03-bootstrap.yml svc-06-bootstrap.yml svc-07-bootstrap.yml
svc-08-bootstrap.yml svc-09-bootstrap.yml svc-10-bootstrap.yml svc-17-18-bootstrap.yml svc10-health.yml
""".split())


def services_snapshot(extra_vars: dict | None = None) -> dict:
    return {"roles": snapshot(PHASE4_ROLES, extra_vars),
            "playbooks": {name: render_playbook(name, extra_vars) for name in PHASE4_PLAYBOOKS}}


def dumps(data: dict) -> str:
    return json.dumps(data, indent=1, sort_keys=True) + "\n"


def golden_path(name: str) -> Path:
    return FIXTURES / f"ansible-{name}-n0.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("roles", nargs="+", help="roles to render, or 'services' for the phase 4 set")
    parser.add_argument("--write", action="store_true", help="write the N = 0 golden named after the first role")
    parser.add_argument("--name", help="golden name (default: the first role)")
    ns = parser.parse_args(argv)
    text = dumps(services_snapshot() if ns.roles == ["services"] else snapshot(ns.roles))
    if ns.write:
        path = golden_path(ns.name or ns.roles[0])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.relative_to(REPO)}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
