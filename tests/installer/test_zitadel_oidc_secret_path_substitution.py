"""Bug-condition test: each confidential-web client secret is written to its OWN OpenBao path (live E2E L1 finding).

THE BUG: the write, the read-back and the failure message built the path with ``regex_replace('\\\\{app_name\\\\}', ...)`` inside a
folded (``>-``) YAML scalar. A folded scalar keeps both backslashes, the regex never matched, and every app's client_id and
client_secret went to the literal path ``secret/proj-<slug>/zitadel/oidc/{app_name}``. The consumer OIDC bridge then found no
record at ``.../oidc/<app_name>`` and apply failed with ``secret_write_failed``. Dronefleet never hit it: it has no confidential-web app.
THE FIX: a plain ``replace('{app_name}', ...)``, which has no escaping to get wrong.
These tests render the role's real task templates with ansible-core's Templar.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytest.importorskip("ansible")
from ansible.parsing.dataloader import DataLoader  # noqa: E402
from ansible.template import Templar, trust_as_template  # noqa: E402

_ROLE = Path(__file__).resolve().parents[2] / "ansible/roles/zitadel-org-provision"
_WRITE = "ZITADEL-org | Persist each new client_id/secret to its unique OpenBao path (no_log)"
_READ = "ZITADEL-org | Read back each written client_secret from its OpenBao path (no_log)"
_VERIFY = "ZITADEL-org | Verify each read-back equals the written client_secret (fail names the path, no value echoed)"
_TMPL = "secret/proj-e2e-notes/zitadel/oidc/{app_name}"


def _task(name):
    hits = [t for t in yaml.safe_load((_ROLE / "tasks/main.yml").read_text(encoding="utf-8")) if isinstance(t, dict) and t.get("name") == name]
    assert len(hits) == 1, (name, len(hits))
    return hits[0]


def _render(expr, variables):
    return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(expr))


def _vars(item):
    return {"zop_openbao_app_secret_path_tmpl": _TMPL, "zop_openbao_cli_bao_addr": "https://127.0.0.1:8200", "zop_bao_token": "t",
            "zop_openbao_primary_container_name": "openbao-openbao-1", "zop_openbao_bao_bin": "bao", "zop_openbao_tls_skip_verify": False,
            "item": item}


def test_the_default_template_still_carries_the_app_name_token():
    defaults = (_ROLE / "defaults/main.yml").read_text(encoding="utf-8")
    assert "zitadel/oidc/{app_name}" in defaults


@pytest.mark.parametrize("task", [_WRITE, _READ])
def test_the_write_and_the_read_back_use_the_apps_own_path(task):
    item = {"item": {"name": "e2e-notes-web"}, "stdout": '{"oidc_app": {"client_id": "id", "client_secret": "s", "already_existed": false}}'}
    argv = _render(_task(task)["ansible.builtin.command"]["argv"], _vars(item))
    assert "secret/proj-e2e-notes/zitadel/oidc/e2e-notes-web" in argv
    assert not any("{app_name}" in str(a) for a in argv)


def test_the_mismatch_message_names_the_apps_own_path():
    item = {"item": {"item": {"name": "e2e-notes-web"}}, "stdout": ""}
    msg = _render(_task(_VERIFY)["ansible.builtin.assert"]["fail_msg"], _vars(item))
    assert "secret/proj-e2e-notes/zitadel/oidc/e2e-notes-web" in msg and "{app_name}" not in msg
