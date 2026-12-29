"""Server-controlled route labels, with no provider/model invocations."""

import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import route_policy

INFO = dict(projects=["demo"], routes={"default": "dev", "review": "reviewer"})
ROUTES = INFO["routes"]
OTHER = {"default": "other", "review": "other-review"}


def write_policy(path, workers, mode="server-pinned"):
    (path / "trusted-routes.json").write_text(
        json.dumps(dict(version=1, mode=mode, workers=workers))
    )


def open_api(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    monkeypatch.setenv("RUNLOOM_OPERATOR", "0")
    spec = importlib.util.spec_from_file_location(
        "route_policy_test_app", Path(__file__).with_name("app.py")
    )
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    client = TestClient(api.app)

    def post(op, actor="worker", code=200, **data):
        r = client.post(
            "/api/" + op,
            json=data,
            headers={"Authorization": "Bearer " + api.team[actor]},
        )
        assert r.status_code == code, r.text
        return r.json()

    post.api = api
    return post


def task(post):
    post("tasks", "owner", project="demo", grade="S", title="route check", eta=1)


def claim(post, actor="worker"):
    return post("claim", actor, projects=["demo"])


def result(job, model="dev", delivery=None):
    data = dict(
        run=job["run"],
        lease=job["lease"],
        model=model,
        session="dev-1",
        verdict="PASS",
        report="fixture",
    )
    if delivery:
        data["delivery"] = delivery
    return data


def test_server_authorization_precedes_registration_and_renewal(tmp_path, monkeypatch):
    write_policy(tmp_path, {"worker": ROUTES})
    post = open_api(tmp_path, monkeypatch)
    task(post)
    post("heartbeat", code=409, projects=["demo"], routes=OTHER)
    assert not claim(post)
    post("heartbeat", **INFO)
    job = claim(post)
    assert job["model"] == "dev" and job["route_authority"] == "server-pinned"
    with post.api.db() as q:
        old = q("select renewed from lease_clock").fetchone()[0]
    post(
        "heartbeat",
        code=409,
        projects=["demo"],
        routes=OTHER,
        run=job["run"],
        lease=job["lease"],
    )
    with post.api.db() as q:
        assert q("select renewed from lease_clock").fetchone()[0] == old
        assert json.loads(q("select routes from agents").fetchone()[0]) == ROUTES
    post("result", code=409, **result(job, "other"))
    assert not post("state", "owner")["runs"][0]["history"]
    post("heartbeat", **INFO, run=job["run"], lease=job["lease"])
    body = result(job, delivery="a" * 32)
    assert post("result", **body)
    assert post("result", **body)  # unchanged delivery replay
    state = post("state", "owner")
    assert state["agents"][0]["route_authority"] == "server-pinned"
    assert state["runs"][0]["history"][0]["route_authority"] == "server-pinned"
    assert any("拒绝心跳" in e["event"] for e in state["events"])
    review = claim(post)
    assert review["phase"] == "review" and review["model"] == "reviewer"


def test_authenticated_worker_identity_not_body(tmp_path, monkeypatch):
    post = open_api(tmp_path, monkeypatch)
    team = post.api.team
    team["worker:backup"] = "example-backup-token"
    (tmp_path / "team.json").write_text(json.dumps(team))
    write_policy(tmp_path, {"worker": ROUTES, "worker:backup": OTHER})
    post = open_api(tmp_path, monkeypatch)
    task(post)
    post("heartbeat", "worker:backup", 409, **INFO, worker="worker")
    assert not claim(post, "worker:backup")
    post("heartbeat", "worker:backup", projects=["demo"], routes=OTHER)
    assert claim(post, "worker:backup")["model"] == "other"


def test_policy_change_requires_drain_and_fresh_heartbeat(tmp_path, monkeypatch):
    write_policy(tmp_path, {"worker": ROUTES})
    post = open_api(tmp_path, monkeypatch)
    task(post)
    post("heartbeat", **INFO)
    job = claim(post)
    write_policy(tmp_path, {"worker": OTHER})
    with pytest.raises(RuntimeError, match="Drain existing leases"):
        open_api(tmp_path, monkeypatch)
    # Original authority remains in force; no changed config accepted.
    body = result(job, delivery="b" * 32)
    assert post("result", **body)
    new = open_api(tmp_path, monkeypatch)
    assert not claim(new)
    assert new("result", **body)  # stored receipt remains idempotent after policy change
    post("heartbeat", code=409, **INFO)  # stale server config cannot mutate the ledger
    post("claim", code=409, projects=["demo"])
    new("heartbeat", code=409, **INFO)
    new("heartbeat", projects=["demo"], routes=OTHER)
    review = claim(new)
    assert review["phase"] == "review" and review["model"] == "other-review"


def test_strict_missing_file_never_silently_downgrades(tmp_path, monkeypatch):
    write_policy(tmp_path, {"worker": ROUTES})
    open_api(tmp_path, monkeypatch)
    (tmp_path / "trusted-routes.json").unlink()
    with pytest.raises(RuntimeError, match="explicit operator downgrade"):
        open_api(tmp_path, monkeypatch)
    write_policy(tmp_path, {}, "worker-reported")
    post = open_api(tmp_path, monkeypatch)
    task(post)
    post("heartbeat", projects=["demo"], routes=OTHER)
    assert claim(post)["route_authority"] == "worker-reported"


def test_strict_claim_requires_recent_matching_observation(tmp_path, monkeypatch):
    write_policy(tmp_path, {"worker": ROUTES})
    post = open_api(tmp_path, monkeypatch)
    task(post)
    post("heartbeat", **INFO)
    with post.api.db() as q:
        q("update agents set seen=seen-10000")
    assert not claim(post)
    post("heartbeat", **INFO)
    assert claim(post)["model"] == "dev"


@pytest.mark.parametrize(
    "raw",
    [
        '{"version":1,"mode":"server-pinned","workers":{}}',
        '{"version":1,"version":1,"mode":"worker-reported","workers":{}}',
        '{"version":1,"mode":"server-pinned","workers":{"worker":{"default":"dev","bad":"x"}}}',
        '{"version":1,"mode":"server-pinned","workers":{"worker":{"default":"ghp_example"}}}',
        '{"version":1,"mode":"server-pinned","workers":{"worker":{"default":null}}}',
        '{"version":true,"mode":"worker-reported","workers":{}}',
        '{"version":1,"mode":"worker-reported","workers":{"worker":{"default":"dev"}}}',
    ],
)
def test_malformed_or_incomplete_policy_fails_closed(tmp_path, raw):
    file = tmp_path / "trusted-routes.json"
    file.write_text(raw)
    with pytest.raises(RuntimeError, match="Invalid trusted-routes"):
        route_policy.load(file, ["worker"], ["review"])


def test_legacy_without_policy_keeps_previous_behavior(tmp_path, monkeypatch):
    post = open_api(tmp_path, monkeypatch)
    task(post)
    post("heartbeat", **INFO)
    job = claim(post)
    assert job["route_authority"] == "worker-reported"
    post("result", **result(job))
    assert post("state", "owner")["runs"][0]["history"][0]["route_authority"] == "worker-reported"
