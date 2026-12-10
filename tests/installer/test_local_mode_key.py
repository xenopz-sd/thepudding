"""consumer-local-mode L1: the REGISTRATION_MODE key (LM-MODE-01, LM-MODE-03). Offline."""
from __future__ import annotations
import pytest
import cluster_env
from test_consumer_apply_launcher import ENV_TEXT as GITLAB_ENV_TEXT, FakeRunner, facts_doc, put_manifest, repo, result_of, run  # noqa: F401

ENV_TEXT = GITLAB_ENV_TEXT.replace("REGISTRATION_MODE=gitlab\n", "")


@pytest.mark.parametrize("value, expected", [(None, "local"), ("local", "local"), ("gitlab", "gitlab")])
def test_the_mode_defaults_to_local(value, expected):
    env = {} if value is None else {"REGISTRATION_MODE": value}
    assert cluster_env.resolve_registration_mode(env) == expected


@pytest.mark.parametrize("value", ["Local", "team", "git", " "])
def test_another_value_is_refused(value):
    if not value.strip():
        assert cluster_env.resolve_registration_mode({"REGISTRATION_MODE": value}) == "local"
        return
    with pytest.raises(cluster_env.ValidationError, match="REGISTRATION_MODE"):
        cluster_env.resolve_registration_mode({"REGISTRATION_MODE": value})


def test_an_invalid_mode_stops_apply_before_anything_runs(repo):
    (repo / "cluster.dev.env").write_text(ENV_TEXT + "REGISTRATION_MODE=team\n", encoding="utf-8")
    runner = FakeRunner(facts=facts_doc())
    code, text = run(repo, put_manifest(repo), runner)
    doc = result_of(text)
    assert code == 2 and doc["errors"][0]["code"] == "cluster_env_invalid" and runner.calls == []


def test_the_result_states_the_mode(repo):
    (repo / "cluster.dev.env").write_text(GITLAB_ENV_TEXT, encoding="utf-8")
    code, text = run(repo, put_manifest(repo), FakeRunner(facts=facts_doc()))
    assert result_of(text)["registration_mode"] == "gitlab"  # local mode: test_local_mode_registration.py
