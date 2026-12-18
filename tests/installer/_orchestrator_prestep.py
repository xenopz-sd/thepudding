"""The tasks a thin bootstrap orchestrator may run before its phases.

Every bootstrap imports shared resolver roles as its FIRST tasks, in this order:

* ``platform_domain`` (SVC-10 design D5): ``PLATFORM_DOMAIN`` in the cluster env file becomes the
  platform-domain default. Bootstraps that name no domain (``svc-01-bootstrap.yml``) do not import it.
* ``platform_address`` (platform-address-plan R5): ``PLATFORM_INDEX`` sets ``platform_index`` and the
  address prefix ``10.<N>`` before any role builds an address or runs Terraform.

The thin-orchestrator guards pin the phase structure that follows them; they call :func:`phase_tasks` to
drop exactly these pre-steps, after asserting they come first, once each, in this order, and carry no
``when``/``tags``/``block``. It also drops the one post-step, the ``install_marker`` import that must be the
last task (the completion marker of the install).
"""
from __future__ import annotations

#: The one post-step: a service bootstrap's LAST task writes its completion marker (install_marker; tests/installer/test_install_marker.py).
MARKER_ROLE = "install_marker"
PRESTEP_ROLE = "platform_domain"
ADDRESS_ROLE = "platform_address"
PRESTEP_ROLES = (PRESTEP_ROLE, ADDRESS_ROLE)


def _role_of(task: dict) -> str | None:
    spec = task.get("ansible.builtin.import_role") or task.get("import_role")
    return spec.get("name") if isinstance(spec, dict) else None


def is_prestep(task: dict) -> bool:
    return _role_of(task) in PRESTEP_ROLES


def phase_tasks(tasks: list[dict] | None, domain: bool = True) -> list[dict]:
    """Top-level tasks without the leading pre-steps.

    ``domain`` True: the pre-steps must be exactly ``platform_domain`` then ``platform_address``;
    False: exactly ``platform_address``.
    """
    tasks = list(tasks or [])
    expected = list(PRESTEP_ROLES) if domain else [ADDRESS_ROLE]
    head = tasks[:len(expected)]
    assert [_role_of(t) for t in head] == expected, (
        f"the first tasks must import {' then '.join(expected)}; found {[_role_of(t) for t in head]}"
    )
    rest = tasks[len(expected):]
    if rest and _role_of(rest[-1]) == MARKER_ROLE:
        assert rest[-1].get("when") == "not (clean_slate | default(false) | bool)", "the completion marker runs on the install path only"
        rest = rest[:-1]
    assert not any(_role_of(t) == MARKER_ROLE for t in rest), "the completion marker is the last task only"
    assert not any(is_prestep(t) for t in rest), "each pre-step role may be imported only once, first"
    for task in head:
        assert set(task) <= {"name", "ansible.builtin.import_role", "import_role", "vars"}, (
            "a pre-step must carry no when/tags/block"
        )
    return rest
