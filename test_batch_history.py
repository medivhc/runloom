"""Owner recovery after losing the tab, including older, overlapping previews."""

import secrets
import sqlite3
import time

import leases
from test_access import api, create


def history(client, team, task, actor="owner", code=200):
    response = client.get("/api/batch/history", params={"task": task},
                          headers={"Authorization": "Bearer " + team[actor]})
    assert response.status_code == code
    if code == 200:
        assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_history_after_audit_rollover(api, monkeypatch):
    post, client, team = api
    first = create(post, "private title")
    second = create(post, "other")
    ticket = post("batch/preview", ids=[first, second])["ticket"]
    unused = post("batch/preview", ids=[first])["ticket"]
    start = time.time()
    monkeypatch.setattr(time, "time", lambda: start + 12)
    post("batch/confirm", ticket=ticket, confirm=True)
    for index in range(101):
        create(post, str(index))
    events = post("audit", method="GET")["events"]
    assert len(events) == 100 and ticket not in str(events)
    result = history(client, team, first.upper())
    assert result["task"] == first and result["actor"] == "owner" and not result["more"]
    assert all(value not in str(result) for value in [ticket, unused, "private title", second])
    done, pending = result["items"]
    assert done["status"] == "confirmed" and done["confirmed_at"]
    assert done["suffix"] == ticket[-6:] and done["count"] == 2
    assert pending["status"] == "unconfirmed" and pending["confirmed_at"] is None
    assert pending["suffix"] == unused[-6:] and pending["count"] == 1
    monkeypatch.setattr(time, "time", lambda: start + 301)
    current, expired = history(client, team, first)["items"]
    assert current == done and expired["status"] == "expired"


def test_exact_owner_task_and_no_writes(api, monkeypatch, tmp_path):
    post, client, team = api
    team["owner:other"] = secrets.token_urlsafe(32)
    task = create(post)
    decoy = create(post, "mentions " + task)
    post("batch/preview", ids=[decoy])
    post("batch/preview", "owner:other", ids=[task])
    post("batch/history", status=405)

    def no_sweep(*_):
        raise AssertionError("lookup must not expire leases")

    monkeypatch.setattr(leases, "expire", no_sweep)
    with sqlite3.connect(tmp_path / "state.db") as db:
        snapshot = list(db.iterdump())
        for role in ("viewer", "member", "worker"):
            history(client, team, task, role, 403)
        for invalid in ("", task[:-1], "g" * 12, [task, decoy]):
            history(client, team, invalid, code=422)
        assert not history(client, team, task)["items"]
        assert len(history(client, team, task, "owner:other")["items"]) == 1
        assert snapshot == list(db.iterdump())


def test_oldest_preview_confirmed_is_never_hidden(api, monkeypatch):
    post, client, team = api
    task = create(post)
    tickets = [post("batch/preview", ids=[task])["ticket"] for _ in range(12)]
    start = time.time()
    monkeypatch.setattr(time, "time", lambda: start + 12)
    post("batch/confirm", ticket=tickets[0], confirm=True)
    result = history(client, team, task)
    assert result["more"] and len(result["items"]) == 10
    assert result["items"][0]["status"] == "confirmed"
    assert result["items"][1]["suffix"] == tickets[-1][-6:]


def test_history_keeps_escaped_ids_and_rejects_substrings(api, tmp_path):
    post, client, team = api
    task = create(post)
    ticket = post("batch/preview", ids=[task])["ticket"]
    # The raw text does not contain the ID, but the JSON item still does.
    escaped = r"\u%04x" % ord(task[0]) + task[1:]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update batches set items=replace(items,?,?) where id=?", (task, escaped, ticket))
        db.execute(
            "insert into batches select ?,actor,replace(items,?,?),created,confirmed "
            "from batches where id=?",
            ("f" * 24, escaped, task + "0", ticket),
        )
    result = history(client, team, task)
    assert [item["suffix"] for item in result["items"]] == [ticket[-6:]]


def test_dense_previews_stop_after_filling_the_page(tmp_path):
    """Count decoded task IDs instead of relying on machine-specific timing."""
    import json
    from queue_ops import batch_history

    task = "a" * 12
    items = json.dumps([{"id": task}])
    with sqlite3.connect(tmp_path / "dense.db") as db:
        db.row_factory = sqlite3.Row
        db.execute("create table batches(id, actor, items, created, confirmed)")
        db.executemany(
            "insert into batches values(?, 'owner', ?, 0, ?)",
            [(f"{i:024x}", items, "done" if i == 0 else None) for i in range(100)],
        )
        decoded = []

        def extract(value, path):
            assert path == "$.id"
            decoded.append(value)
            return json.loads(value)["id"]

        db.create_function("json_extract", 2, extract)
        result = batch_history(db.execute, "owner", task)
        assert result["more"]
        assert [item["suffix"] for item in result["items"]] == [
            f"{i:06x}" for i in [0, *range(99, 90, -1)]
        ]
        assert len(decoded) <= 11
