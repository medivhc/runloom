"""Keep owner batch actions inside the selected worker's current bindings."""

import secrets
import time

import pytest

from test_access import api


@pytest.fixture()
def scope(api):
    post, _, team = api
    worker = "worker:alpha "
    for actor in (worker, worker.strip(), "owner:second"):
        team[actor] = secrets.token_urlsafe(32)
    ids = []
    for project in ("shop", "docs"):
        post("projects/save", name=project, worker=worker, paused=False, version=0)
        ids.append(post("tasks", project=project, title="test", grade="S", eta=1))
    return post, worker, ids


def advance(monkeypatch, seconds=15):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + seconds)


@pytest.mark.parametrize("unbind", [True, False])
def test_reassignment_rejects_entire_worker_batch(scope, monkeypatch, unbind):
    post, worker, ids = scope
    before = post("queue")
    preview = post("batch/preview", ids=ids, worker=worker)
    ticket = preview["ticket"]
    post("projects/save", "owner:second", name="shop", worker=None if unbind else worker.strip(),
         paused=False, version=1)
    advance(monkeypatch)
    result = post("batch/confirm", status=409, ticket=ticket, confirm=True)
    assert "执行机" in result["detail"]
    post("batch/preview", status=409, ids=ids, worker=worker)
    assert post("queue") == before
    assert preview["worker"] == worker


def test_unrelated_project_change_preserves_ticket_guards(scope, monkeypatch):
    post, worker, ids = scope
    post("batch/preview", "member", 403, ids=ids, worker=worker)
    post("batch/preview", status=409, ids=ids, worker=worker.strip())
    preview = post("batch/preview", ids=ids, worker=worker)
    ticket = preview["ticket"]
    post("batch/confirm", status=409, ticket=ticket, confirm=True)
    post("projects/save", name="other", worker=worker.strip(), paused=False, version=0)
    advance(monkeypatch)
    post("batch/confirm", "owner:second", 409, ticket=ticket, confirm=True)
    post("batch/confirm", status=422, ticket=ticket, confirm=True, worker=worker.strip())
    post("batch/confirm", ticket=ticket, confirm=True)
    post("batch/confirm", status=409, ticket=ticket, confirm=True)
    assert not post("queue")


@pytest.mark.parametrize("invalid", ["", None, [], 1, False])
def test_explicit_invalid_scope_never_falls_back_to_unfiltered(scope, invalid):
    post, _, ids = scope
    post("batch/preview", status=422, ids=ids, worker=invalid)


def test_task_based_batch_is_not_a_worker_batch(scope, monkeypatch):
    post, worker, ids = scope
    preview = post("batch/preview", ids=ids[:1])
    assert "worker" not in preview
    post("projects/save", name="shop", worker=worker.strip(), paused=False, version=1)
    advance(monkeypatch)
    post("batch/confirm", ticket=preview["ticket"], confirm=True)
    assert [item["id"] for item in post("queue")] == ids[1:]


def test_worker_batch_preserves_expiration_and_dependents(scope, monkeypatch):
    post, worker, ids = scope
    post("tasks", project="shop", title="child", grade="S", eta=1, dep=ids[0])
    post("batch/preview", status=409, ids=ids, worker=worker)
    preview = post("batch/preview", ids=ids[1:], worker=worker)
    advance(monkeypatch, 301)
    post("batch/confirm", status=409, ticket=preview["ticket"], confirm=True)
    assert len(post("queue")) == 3
