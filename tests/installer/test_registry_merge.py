"""The unattended merge (slice S15b, decision D3 a): a job on main merges only requests whose gate passes there. Offline."""
from __future__ import annotations
import io
import sys
import urllib.error
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "ci"))
import registry_merge as rm  # noqa: E402


def mr(iid, branch="onboard/x", sha="s1", status="success", pipeline_sha=None, **extra):
    return {"iid": iid, "source_branch": branch, "sha": sha, "head_pipeline": {"status": status, "sha": pipeline_sha or sha},
            "source_project_id": 1, "target_project_id": 1, **extra}


class Api:
    def __init__(self, mrs, refuse=()):
        self.mrs, self.refuse, self.calls = mrs, set(refuse), []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET" and path.startswith("/merge_requests?"):  # the list omits head_pipeline, as GitLab does
            return [{k: v for k, v in m.items() if k != "head_pipeline"} for m in self.mrs]
        if method == "GET":
            return next(m for m in self.mrs if m["iid"] == int(path.rsplit("/", 1)[1]))
        iid = int(path.split("/")[2])
        if iid in self.refuse:
            raise urllib.error.HTTPError(path, 405, "no", {}, io.BytesIO(b""))
        return {}


def merges(api):
    return [(c[1], c[2]) for c in api.calls if c[0] == "PUT"]


def test_a_passed_request_is_merged_with_the_gated_sha():
    api = Api([mr(1, sha="abc")])
    seen = []
    out = rm.merge_passed(api, lambda sha: seen.append(sha) or True)
    assert out["merged"] and seen == ["abc"]
    assert merges(api) == [("/merge_requests/1/merge", {"sha": "abc", "should_remove_source_branch": True})]


def test_the_gate_of_main_decides_not_the_request_pipeline():
    api = Api([mr(1)])
    out = rm.merge_passed(api, lambda sha: False)
    assert merges(api) == [] and "gate failed" in out["skipped"][0]


def test_unsuccessful_stale_draft_and_foreign_requests_are_not_merged():
    api = Api([mr(1, status="failed"), mr(2, pipeline_sha="old"), mr(3, draft=True), mr(4, branch="feature/x"), mr(5, has_conflicts=True),
               {**mr(6), "source_project_id": 2}])
    out = rm.merge_passed(api, lambda sha: True)
    assert merges(api) == [] and len(out["skipped"]) == 4, "feature branches and forks are ignored silently"


def test_a_refusal_by_gitlab_leaves_the_request_open():
    out = rm.merge_passed(Api([mr(1), mr(2)], refuse=[1]), lambda sha: True)
    assert len(out["merged"]) == 1 and "refused" in out["skipped"][0]


def test_main_only_runs_on_main_with_the_token(capsys):
    env = {"CI_API_V4_URL": "https://g.example.test/api/v4", "CI_PROJECT_ID": "7", "REGISTRY_MERGE_TOKEN": "SENTINEL-bot"}
    assert rm.main({k: v for k, v in env.items() if k != "REGISTRY_MERGE_TOKEN"}) == 1
    assert rm.main({**env, "CI_COMMIT_BRANCH": "onboard/x"}) == 1
    assert "SENTINEL" not in capsys.readouterr().err


def test_the_ci_job_runs_on_scheduled_main_only_and_no_merge_request_job_holds_the_token():
    ci = yaml.safe_load((REPO / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    job = ci["registry:merge"]
    rule = job["rules"][0]["if"]
    assert "schedule" in rule and "main" in rule and "merge_request_event" not in rule
    assert " ".join(job["script"]) == "python scripts/ci/registry_merge.py"
    others = [n for n, j in ci.items() if isinstance(j, dict) and n != "registry:merge" and "REGISTRY_MERGE_TOKEN" in yaml.safe_dump(j)]
    assert others == []


def test_a_scheduled_pipeline_runs_only_the_merge_job():
    import yaml as _y
    ci = _y.safe_load((REPO / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    base = ci[".py-base"]["rules"]
    for name, job in ci.items():
        if not isinstance(job, dict) or "script" not in job or name == "registry:merge":
            continue
        rules = job.get("rules", base)
        never = any("schedule" in str(r.get("if", "")) and r.get("when") == "never" for r in rules)
        only_mr = all("merge_request_event" in str(r.get("if", "")) for r in rules)
        assert never or only_mr, name
