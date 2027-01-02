"""An interrupted batch confirmation can be checked without repeating it."""

import secrets
import sqlite3
import time

import leases
from test_access import api, create


def receipt(client, team, ticket, actor="owner", status=200):
    headers = {"Authorization": "Bearer " + team[actor]}
    if ticket:
        headers["X-Runloom-Batch-Ticket"] = ticket
    response = client.get("/api/batch/status", headers=headers)
    assert response.status_code == status
    if status == 200:
        assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_original_owner_only(api, monkeypatch, tmp_path):
    post, client, team = api
    team["owner:second"] = secrets.token_urlsafe(32)
    ids = [create(post, "private title")]
    ticket = post("batch/preview", ids=ids)["ticket"]
    post("batch/status", status=405)
    monkeypatch.setattr(leases, "expire", fail_sweep)
    with sqlite3.connect(tmp_path / "state.db") as db:
        before = list(db.iterdump())
        for role in ("member", "viewer", "worker"):
            receipt(client, team, ticket, role, 403)
        hidden = receipt(client, team, ticket, "owner:second", 404)
        assert receipt(client, team, "f" * 24, status=404) == hidden
        for invalid in (None, "bad", ticket + "0"):
            receipt(client, team, invalid, status=422)
        assert receipt(client, team, ticket) == dict(
            actor="owner", ticket=ticket, ids=ids, status="unconfirmed", confirmed_at=None
        )
        assert list(db.iterdump()) == before


def fail_sweep(*_):
    raise AssertionError("Reading a receipt must not sweep leases")


def test_commit_outlives_deadline_and_other_ticket_stays_unused(api, monkeypatch):
    post, client, team = api
    ids = [create(post), create(post, "second")]
    ticket, unused = [post("batch/preview", ids=ids)["ticket"] for _ in range(2)]
    start = time.time()
    monkeypatch.setattr(time, "time", lambda: start + 15)
    post("batch/confirm", ticket=ticket, confirm=True)
    done = receipt(client, team, ticket)
    assert done["status"] == "confirmed" and done["confirmed_at"]
    assert done["ticket"] == ticket and set(done["ids"]) == set(ids)
    assert receipt(client, team, unused)["status"] == "unconfirmed"
    post("batch/confirm", status=409, ticket=ticket, confirm=True)
    monkeypatch.setattr(time, "time", lambda: start + 301)
    assert receipt(client, team, ticket) == done
    expired = receipt(client, team, unused)
    assert expired["status"] == "expired" and expired["confirmed_at"] is None
