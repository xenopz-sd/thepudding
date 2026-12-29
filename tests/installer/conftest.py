"""Pytest bootstrap for the SVC-07 automated-installer helper tests.

Adds the ``scripts/installer/`` directory to ``sys.path`` so that
``import cluster_env`` resolves regardless of the pytest invocation cwd.

This mirrors the repo's established conftest idiom (see
``ansible/inventory/tests/conftest.py`` and
``infra/platform-foundation/scripts/tests/conftest.py``) and the dev-workflow
rule that tests run via the project venv (``~/venv/devinfra/bin/pytest``)
without relying on an ambient install of the helper module.
"""

from __future__ import annotations

import sys
from pathlib import Path

# tests/installer/conftest.py -> repo root is parents[2]; the helper lives at
# scripts/installer/cluster_env.py.
_INSTALLER_DIR = Path(__file__).resolve().parents[2] / "scripts" / "installer"

if str(_INSTALLER_DIR) not in sys.path:
    sys.path.insert(0, str(_INSTALLER_DIR))

# WS-C46: no Hypothesis per-example deadline. The default 200 ms check made a cold or loaded run fail
# intermittently (testing-strategy.md: no time-dependent flakes); the examples themselves still run.
try:
    from hypothesis import settings as _hyp_settings

    _hyp_settings.register_profile("devinfra", deadline=None)
    _hyp_settings.load_profile("devinfra")
except ImportError:  # pragma: no cover - hypothesis is in requirements.txt
    pass


# platform-address-plan R7: plan and apply read the installed platform's p20 subnet through proxmox_read. The offline suite never
# reaches a real Proxmox API: a test that does not inject its own reader or transport gets a bare cluster (no SDN VNet, every
# other read refused), instead of a 20 s HTTPS timeout against a documentation address. A bare cluster is a fresh platform, so the
# index check lets it through, as before.
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_proxmox_network(monkeypatch):
    import proxmox_read

    def offline(url, headers):  # noqa: ARG001
        if url.endswith("/api2/json/cluster/sdn/vnets"):
            return 200, {"data": []}
        raise proxmox_read.ProxmoxReadError("the Proxmox API did not answer (offline test)")

    monkeypatch.setattr(proxmox_read, "urllib_transport", offline)

# workstation-networking: the launcher writes the workstation's SSH pin and route through workstation_network. The offline suite
# never touches the developer's own ~/.ssh/config, /etc, NetworkManager or sudo: a test that does not inject its own Workstation gets a
# scratch home, /etc and helper root, and a runner that finds no NetworkManager and no helper (the announced path, nothing changed).
@pytest.fixture(autouse=True)
def _no_workstation_changes(monkeypatch, tmp_path_factory):
    import workstation_network

    home = tmp_path_factory.mktemp("workstation-home")
    monkeypatch.setattr(workstation_network, "_home", lambda: home)
    monkeypatch.setattr(workstation_network, "default_run", lambda argv: (127, f"{argv[0]}: not available (offline test)"))
    etc = tmp_path_factory.mktemp("workstation-etc")
    (etc / "systemd" / "resolved.conf.d").mkdir(parents=True)  # a desktop with systemd-resolved, nothing set up yet
    monkeypatch.setattr(workstation_network, "_etc", lambda: etc)  # never the developer's own resolver files
    helper_root = tmp_path_factory.mktemp("workstation-root")  # never the developer's own /usr/local/libexec/thepudding/
    monkeypatch.setattr(workstation_network, "_helper_root", lambda: helper_root)
    monkeypatch.setattr(workstation_network, "query_a", lambda _server, _name, timeout=2.0: [])


# fix-dns-external-routing-check: with PLATFORM_DNS_MODE=external the workstation preflight asks the developer's own resolver for the
# SOA of the platform domain. The offline suite never queries a real resolver: a test that does not inject its own probe gets an
# undecided answer (no stop). The probe itself is tested with crafted packets (test_dns_external_routing_check.py).
@pytest.fixture(autouse=True)
def _no_soa_query(monkeypatch):
    import consumer_install

    monkeypatch.setattr(consumer_install, "default_soa_probe",
                        lambda _domain: {"state": "unknown", "owner": None, "reason": "offline test", "server": None})


# fix-workstation-collections-preflight: apply --install-missing first checks the venv's Ansible collections with ansible-galaxy. The
# offline suite does not depend on what the developer's or CI's venv has installed: a test that does not inject its own probe gets
# "all present". The check itself is tested with injected listings (test_workstation_collections_preflight.py).
@pytest.fixture(autouse=True)
def _collections_present(monkeypatch):
    import consumer_install

    monkeypatch.setattr(consumer_install, "default_collections_probe",
                        lambda _root: {"ok": True, "missing": [], "collections": "", "reason": "", "command": None})
