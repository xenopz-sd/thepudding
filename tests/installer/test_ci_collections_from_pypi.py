"""The CI jobs get the Ansible collections of ansible/requirements.yml from the PyPI package `ansible`, never from Galaxy.

galaxy.ansible.com answered 503 (2026-12-26) and every job that ran `ansible-galaxy collection install` failed before any test ran. The
pinned `ansible` package bundles all four collections. The structure tests run everywhere; the version test runs where the package is
installed (the CI jobs that need the collections) and skips elsewhere, because a developer venv may get its collections from Galaxy.
"""
from __future__ import annotations
import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
INSTALL = 'python -m pip install "ansible==$ANSIBLE_PACKAGE_VERSION"'
#: The jobs whose tests or checks resolve the collections.
JOBS = ("pytest:infra", "pytest:installer", "syntax:ansible", "release:export")


def _ci() -> dict:
    return yaml.safe_load((REPO / ".gitlab-ci.yml").read_text(encoding="utf-8"))


def _lines(job: dict) -> list[str]:
    out: list[str] = []
    for key in ("before_script", "script"):
        value = job.get(key) or []
        out += value if isinstance(value, list) else [value]
    return [str(line) for line in out]


def test_the_package_version_is_pinned_once():
    version = _ci()["variables"]["ANSIBLE_PACKAGE_VERSION"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), version


@pytest.mark.parametrize("name", JOBS)
def test_every_job_that_needs_the_collections_installs_the_pinned_package(name):
    lines = _lines(_ci()[name])
    assert INSTALL in lines, name


def test_no_job_installs_from_galaxy_and_no_job_installs_a_bare_ansible_core():
    ci = _ci()
    for name, job in ci.items():
        if isinstance(job, dict):
            text = "\n".join(_lines(job))
            assert "ansible-galaxy collection install" not in text, name
            assert "pip install ansible-core" not in text, name


def _installed_collection(fqcn: str) -> str | None:
    """The version of a collection bundled with the `ansible` package, from its MANIFEST.json; None when it is not there."""
    spec = importlib.util.find_spec("ansible_collections")
    if spec is None or not spec.submodule_search_locations:
        return None
    namespace, name = fqcn.split(".")
    for root in spec.submodule_search_locations:
        manifest = Path(root) / namespace / name / "MANIFEST.json"
        if manifest.is_file():
            return json.loads(manifest.read_text(encoding="utf-8"))["collection_info"]["version"]
    return None


def _tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def test_the_bundled_collections_meet_every_minimum_of_requirements_yml():
    wanted = yaml.safe_load((REPO / "ansible/requirements.yml").read_text(encoding="utf-8"))["collections"]
    if importlib.util.find_spec("ansible_collections") is None or _installed_collection("community.docker") is None:
        pytest.skip("the `ansible` package is not installed here (CI installs it; a developer venv may use Galaxy)")
    for item in wanted:
        minimum = re.fullmatch(r">=\s*([\d.]+)", str(item["version"]).strip())
        assert minimum, f"{item['name']}: only '>=X.Y.Z' minimums are checked here"
        found = _installed_collection(item["name"])
        assert found is not None, f"{item['name']} is not bundled with the installed ansible package"
        assert _tuple(found) >= _tuple(minimum.group(1)), f"{item['name']} {found} < {minimum.group(1)}"
