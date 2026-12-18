"""The adoption preview (before the CITADEL upgrade): ``plan`` shows per service what apply would do with an earlier release's install
(adopt / reinstall / unadoptable), from the same health checks as apply, and writes nothing. The first live adoption is never blind.
Offline: the v0.21.0 state and the fake health answers of ``test_service_adopt``.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import consumer_apply as ca
import consumer_plan as cp
import service_adopt as sa
from test_local_mode_install import EXPOSE, manifest_with
from test_local_mode_registration import TODAY, FakeCluster, repo  # noqa: F401
from test_service_adopt import Health, _apply, _v021


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file() and ".apply-state" not in p.parts}


def _plan(root: Path, health, fmt: str = "json") -> tuple[int, dict | str]:
    out = io.StringIO()
    code = ca.run_read("plan", _manifest(root), "cluster.dev.env", fmt, False, 2, out=out, state_dir=root / ".apply-state",
                       repo_root=root, proxmox=FakeCluster(), today=TODAY, adopt_check=health)
    return code, (json.loads(out.getvalue()) if fmt == "json" else out.getvalue())


def _manifest(root: Path) -> str:
    """The test manifest (expose: SVC-07, 10, 08, 09, 06, 03 needed); written once, before a test takes its file snapshot."""
    return manifest_with(root, EXPOSE)


def _decisions(doc: dict) -> dict[str, str]:
    return {s["service"]: s["decision"] for s in doc["adoption_preview"]["services"]}


def test_plan_previews_the_adoption_of_a_v021_platform_and_writes_nothing(repo):  # noqa: F811
    _v021(repo)
    _manifest(repo)
    before = _files(repo)
    health = Health()
    code, doc = _plan(repo, health)
    assert code == 0 and cp.validate_plan(doc) == []
    assert _decisions(doc) == {s: "adopt" for s in ("SVC-07", "SVC-10", "SVC-08", "SVC-09", "SVC-06", "SVC-03")}
    assert all(s["checks"] and all(c["ok"] for c in s["checks"]) for s in doc["adoption_preview"]["services"])
    assert health.calls, "the preview runs the health checks"
    assert _files(repo) == before, "the preview writes nothing: no completion marker, no other file"
    assert not list((repo / "ansible" / "inventory").glob("*.installed.json"))
    installs = [i["service"] for i in (doc.get("local") or {}).get("installs") or []]
    assert not set(installs) & set(_decisions(doc)), f"a service apply adopts is not listed as an install: {installs}"


def test_an_unhealthy_service_is_previewed_as_unadoptable_and_warned(repo):  # noqa: F811
    _v021(repo)
    _manifest(repo)
    before = _files(repo)
    code, doc = _plan(repo, Health(sick=["openbao-openbao-1"]))
    svc07 = next(s for s in doc["adoption_preview"]["services"] if s["service"] == "SVC-07")
    assert code == 0 and svc07["decision"] == "unadoptable" and svc07["blocks_apply"] is True
    assert "openbao 10.0.20.10 initialised and unsealed" in svc07["reason"]
    warning = next(w for w in doc["warnings"] if w["code"] == "platform_service_unadoptable")
    assert warning["context"]["service"] == "SVC-07" and "svc-07-bootstrap.yml" in warning["context"]["command"]
    assert "never reinstall" in warning["message"] and cp.validate_plan(doc) == []
    assert _decisions(doc)["SVC-10"] == "adopt" and _files(repo) == before


def test_an_install_this_clone_started_is_previewed_as_reinstall(repo):  # noqa: F811
    _v021(repo)
    (repo / "ansible/inventory/svc-07-secrets-manager.install-started.json").write_text("{}\n", encoding="utf-8")
    health = Health()
    _code, doc = _plan(repo, health)
    assert _decisions(doc)["SVC-07"] == "reinstall"
    assert not any("openbao" in " ".join(c) for c in health.calls), "a partial install is not health-checked: apply reinstalls it"


def test_the_preview_agrees_with_what_apply_then_does(repo):  # noqa: F811
    _v021(repo)
    _code, doc = _plan(repo, Health(sick=["svc10-20-01"]))  # SVC-10's lookup fails; expose needs SVC-10, so apply stops on it
    preview = _decisions(doc)
    code, result, _runner, installer = _apply(repo, Health(sick=["svc10-20-01"]))
    adopted = {a["service"] for a in (result.get("adoption") or {}).get("adopted") or []}
    unadoptable = {u["service"] for u in (result.get("adoption") or {}).get("unadoptable") or []}
    assert adopted == {s for s, d in preview.items() if d == "adopt"}
    assert unadoptable == {s for s, d in preview.items() if d == "unadoptable"}
    blocking = {s["service"] for s in doc["adoption_preview"]["services"] if s.get("blocks_apply")}
    assert (code == 8) == bool(blocking) and installer.calls == []


def test_the_text_plan_names_each_decision(repo):  # noqa: F811
    _v021(repo)
    _code, text = _plan(repo, Health(sick=["openbao-openbao-1"]), fmt="text")
    assert "ADOPTION SVC-07 unadoptable" in text and "ADOPTION SVC-10 adopt" in text


def test_a_library_plan_without_the_check_runs_no_check(repo):  # noqa: F811
    _v021(repo)
    _code, doc = _plan(repo, None)
    assert "adoption_preview" not in doc


def test_the_cli_plan_runs_the_preview_with_the_real_checks(monkeypatch):
    seen = {}
    monkeypatch.setattr(ca, "run_read", lambda *a, **k: seen.update(k) or 0)
    assert ca.main(["plan", "--manifest", "m.yaml", "--cluster-env", "c.env"]) == 0
    assert seen["adopt_check"] is sa.default_run
    assert ca.main(["status", "--manifest", "m.yaml", "--cluster-env", "c.env"]) == 0
    assert seen["adopt_check"] is None


def test_preview_and_adopt_share_one_evaluation(repo):  # noqa: F811
    _v021(repo)
    import cluster_env  # noqa: PLC0415
    import consumer_closure as cc  # noqa: PLC0415
    import consumer_local as cl  # noqa: PLC0415
    env = cluster_env.load_env_file(str(repo / "cluster.dev.env"))
    graph = cc.load_graph()
    sick = ["https://10.0.20.12/"]  # traefik's own check only (ZITADEL's check resolves through the same address)
    preview = sa.preview(graph, repo, env, run=Health(sick=sick))
    assert {p["service"]: p["decision"] for p in preview}["SVC-09"] == "unadoptable"
    assert {p["service"]: p["decision"] for p in preview}["SVC-06"] == "adopt"
    assert not list((repo / "ansible" / "inventory").glob("*.installed.json"))
    result = sa.adopt(graph, repo, env, cl.legacy_nodes(graph, repo), run=Health(sick=sick))
    assert {a["service"] for a in result["adopted"]} == {p["service"] for p in preview if p["decision"] == "adopt"}
    assert {u["service"] for u in result["unadoptable"]} == {p["service"] for p in preview if p["decision"] == "unadoptable"}
