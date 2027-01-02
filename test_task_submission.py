"""Actual API task submission recovery with an authenticated request key."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from test_access import api  # noqa: F401


BODY = dict(title="compile fixed revision", project="core", grade="S", eta=10)
KEY = "fixture-request-0001"


def test_lost_reply_and_parallel_replay(api):
    post, _, _ = api
    with ThreadPoolExecutor(5) as pool:
        ids = list(pool.map(lambda _: post("tasks", "member", request_id=KEY, **BODY), range(5)))
    assert len(set(ids)) == 1
    task = ids[0]
    assert [t["id"] for t in post("queue")] == [task]
    post("heartbeat", "worker", projects=["core"], routes={"default": "dev"})
    job = post("claim", "worker", projects=["core"])
    assert job["task"]["id"] == task
    assert post("tasks", "member", request_id=KEY, **BODY) == task
    assert len(post("state")["tasks"]) == 1
    assert len([a for a in post("audit", method="GET")["events"] if a["detail"] == task and a["event"] == "tasks"]) == 1


def test_actor_scope_conflict_and_legacy(api):
    post, _, _ = api
    first = post("tasks", "member", request_id=KEY, **BODY)
    for field, value in (("title", "different"), ("project", "other"), ("grade", "M"), ("eta", 11)):
        post("tasks", "member", 409, request_id=KEY, **(BODY | {field: value}))
    other = post("tasks", "owner", request_id=KEY, **BODY)
    legacy = [post("tasks", "member", **BODY) for _ in range(2)]
    assert len({first, other, *legacy}) == 4
    post("tasks", "viewer", 403, request_id=KEY, **BODY)
    assert len(post("state")["tasks"]) == 4


@pytest.mark.parametrize("key", [None, False, 0, [], "", "too short", "x" * 129, "测试" * 10])
def test_invalid_key_rejected_without_creating(api, key):
    post, _, _ = api
    post("tasks", "member", 422, request_id=key, **BODY)
    assert post("queue") == []


def test_receipt_survives_server_restart_and_dependency(api):
    post, _, team = api
    dep = post("tasks", "owner", **BODY)
    task = post("tasks", "member", request_id=KEY, dep=dep, **BODY)
    post("tasks", "member", 409, request_id=KEY, **BODY)
    spec = importlib.util.spec_from_file_location("task_restarted", Path(__file__).with_name("app.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)
    response = client.post("/api/tasks", json=dict(BODY, request_id=KEY, dep=dep),
                           headers={"Authorization": "Bearer " + team["member"]})
    assert response.status_code == 200 and response.json() == task
    assert {t["id"] for t in post("queue")} == {dep, task}
