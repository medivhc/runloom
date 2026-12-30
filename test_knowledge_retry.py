"""Knowledge resubmission must not silently acknowledge a different scope."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
from threading import Barrier
from urllib.error import HTTPError

import pytest
from fastapi import HTTPException

import coordinator
import evolution
from test_access import api
from test_evolution import complete
from test_review_signals import add, q, review


def idea(run, scope="*", summary="核对登录后的剩余时间"):
    return dict(kind="knowledge", run=run, n=1, scope=scope, summary=summary)


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("same_run", [False, True])
def test_retries_preserve_knowledge_and_original_evidence(api, active, same_run):
    post, _, _ = api
    first = complete(post)["run"]
    retry = first if same_run else complete(post)["run"]
    entry = post("evolution/propose", "member", **idea(first, " login "))
    if active:
        post("evolution/resolve", id=entry, action="approve", verified=True)

    def snapshot():
        data = post("state")
        return data["evolution"]["proposals"], data["events"]

    before = snapshot()
    assert post("evolution/propose", "coordinator", **idea(retry, "login")) == entry
    for scope in ("*", "LOGIN", "logout"):
        response = post(
            "evolution/propose", "coordinator", status=409, **idea(retry, scope)
        )
        assert "适用范围" in response["detail"]
    assert snapshot() == before
    assert not post("queue")


def test_default_scope_and_other_projects_are_independent(q):
    for run, project in [("first", "core"), ("second", "other")]:
        add(q, run, review(), project=project)
    original = idea("first")
    del original["scope"]
    first = evolution.propose(q, "member", original)
    assert evolution.propose(q, "member", idea("first", " * ")) == first
    with pytest.raises(HTTPException) as exc:
        evolution.propose(q, "member", idea("first", "login"))
    assert exc.value.status_code == 409
    second = evolution.propose(q, "member", idea("second", "login"))
    assert second != first
    assert q("select count(*) from proposals").fetchone()[0] == 2


def test_dedup_precedes_pending_limit_only_for_existing_knowledge(q, monkeypatch):
    for run in ("one", "two"):
        add(q, run, review())
    entry = evolution.propose(q, "member", idea("one"))
    monkeypatch.setattr(evolution, "LIMIT", 1)
    assert evolution.propose(q, "member", idea("two")) == entry
    with pytest.raises(HTTPException) as conflict:
        evolution.propose(q, "member", idea("two", "login"))
    assert "适用范围" in conflict.value.detail
    with pytest.raises(HTTPException) as limit:
        evolution.propose(q, "member", idea("two", summary="新的知识"))
    assert "上限" in limit.value.detail
    assert q("select count(*) from proposals").fetchone()[0] == 1


def test_concurrent_different_scopes_cannot_both_succeed(api):
    post, client, team = api
    run = complete(post)["run"]
    start = Barrier(2)

    def attempt(scope):
        start.wait(timeout=5)
        return client.post(
            "/api/evolution/propose",
            json=idea(run, scope),
            headers={"Authorization": "Bearer " + team["member"]},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(attempt, ["*", "login"]))
    assert sorted(resp.status_code for resp in responses) == [200, 409]
    proposals = post("state")["evolution"]["proposals"]
    assert len(proposals) == 1
    success = next(r for r in responses if r.status_code == 200)
    assert proposals[0]["id"] == success.json()
    assert proposals[0]["scope"] == json.loads(success.request.content)["scope"]


def test_scope_error_does_not_leak_response_or_mask_other_conflicts():
    def fail(path, body):
        raise HTTPError(path, 409, "private detail", {}, io.BytesIO(b"private report"))

    msg = dict(
        jsonrpc="2.0",
        id=1,
        method="tools/call",
        params=dict(name="propose", arguments=idea("one")),
    )
    result = coordinator.rpc(msg, fail)["result"]
    assert result["isError"]
    assert result["content"][0]["text"] == "Runloom request failed: 409"


def test_mcp_reports_scope_conflict_and_watch_continues(api, monkeypatch):
    post, client, team = api
    original = complete(post)["run"]
    other = complete(post)["run"]
    entry = post("evolution/propose", "member", **idea(original, "login"))

    def call(path, body=None):
        request = client.post(
            "/api/" + path,
            json=body or {},
            headers={"Authorization": "Bearer " + team["coordinator"]},
        )
        if request.is_error:
            raise HTTPError(
                path,
                request.status_code,
                "private",
                request.headers,
                io.BytesIO(request.content),
            )
        return request.json()

    msg = dict(
        jsonrpc="2.0",
        id=1,
        method="tools/call",
        params=dict(name="propose", arguments=idea(other)),
    )
    result = coordinator.rpc(msg, call)["result"]
    assert result["isError"]
    text = result["content"][0]["text"]
    assert "409 knowledge-scope" in text and "原提案未修改" in text
    assert idea(other)["summary"] not in text
    monkeypatch.setattr(
        coordinator,
        "suggestions",
        lambda data: [idea(other), idea(other, summary="核对新步骤")],
    )
    for _ in range(2):
        coordinator.cycle(call)
    proposals = post("state")["evolution"]["proposals"]
    assert len(proposals) == 2
    assert {p["id"] for p in proposals if p["scope"] == "login"} == {entry}
    assert {p["summary"] for p in proposals if p["scope"] == "*"} == {"核对新步骤"}
    assert not post("queue")
