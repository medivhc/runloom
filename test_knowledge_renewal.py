"""New evidence can reopen an overdue lesson before the coordinator's next sweep."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3
from threading import Barrier

import pytest
from fastapi import HTTPException

import coordinator
import evolution
from test_access import api
from test_coordinator_batch import cycle, lesson, propose
from test_evolution import complete
from test_knowledge_retry import idea
from test_proposal_window import routine, window
from test_review_signals import q


TEXT = "记录非零起点的倒计时结果"


def active(q, scope="*"):
    lesson(q, "original", TEXT, 1)
    key = propose(q, "original", TEXT, scope)
    evolution.resolve(q, "owner", dict(action="approve", verified=True, id=key))
    return key


def age(q, key, stamp="2000-01-01T00:00:00+00:00"):
    q("update proposals set updated=? where id=?", (stamp, key))


@pytest.mark.parametrize("new_scope", ["Login", "*"])
def test_new_run_can_renew_without_changing_original_evidence(q, new_scope):
    old = active(q, "Login")
    age(q, old)
    lesson(q, "fresh", TEXT, 2)
    lesson(q, "third", TEXT, 3)
    before = tuple(q("select * from proposals where id=?", (old,)).fetchone())
    new = propose(q, "fresh", " " + TEXT + " ", new_scope)
    assert new != old
    assert propose(q, "original", TEXT, "Login") == old
    assert propose(q, "third", TEXT, new_scope) == new
    with pytest.raises(HTTPException, match="适用范围"):
        propose(q, "original", TEXT, "login")
    with pytest.raises(HTTPException, match="适用范围"):
        propose(q, "third", TEXT, "login")
    assert tuple(q("select * from proposals where id=?", (old,)).fetchone()) == before
    row = q("select status,source,scope from proposals where id=?", (new,)).fetchone()
    assert tuple(row) == ("pending", "fresh", new_scope)
    assert evolution.proposal_source(q, "fresh", new)["report"].endswith(TEXT)
    proposal = q("select * from proposals where id=?", (new,)).fetchone()
    evolution.resolve(
        q, "owner", dict(action="approve", verified=True, id=new,
                         review=evolution.review_snapshot(proposal), reviewed_corrections={old: 0})
    )
    assert dict(q("select id,status from proposals")) == {old: "stale", new: "active"}
    assert propose(q, "third", TEXT, new_scope) == new


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_retry_and_automatic_window_share_strict_expiry(q, monkeypatch, offset):
    old = active(q)
    lesson(q, "fresh", TEXT, 2)
    instant = datetime.now(timezone.utc).replace(microsecond=222222)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant

    monkeypatch.setattr(evolution, "datetime", Clock)
    age(q, old, (instant - timedelta(days=90, microseconds=offset)).isoformat())
    q("pragma query_only=on")
    data = window(q)
    ref = data["proposals"][0]
    assert "summary" not in ref and "updated" not in ref
    assert ("summary_sha256" in ref) == (offset <= 0)
    assert [i["run"] for i in coordinator.proposal_batch(data)] == (
        ["fresh"] if offset > 0 else []
    )
    q("pragma query_only=off")
    assert (propose(q, "fresh", TEXT, "*") != old) == (offset > 0)


def test_overdue_summary_does_not_bypass_quota_or_displace_pending(q, monkeypatch):
    old = active(q)
    age(q, old)
    lesson(q, "fresh", TEXT, 2)
    lesson(q, "third", TEXT, 3)
    monkeypatch.setattr(evolution, "LIMIT", 1)
    blocker = propose(q, "third", "其他步骤", "*")
    with pytest.raises(HTTPException, match="上限"):
        propose(q, "fresh", TEXT, "*")
    assert propose(q, "original", TEXT, "*") == old
    evolution.resolve(q, "owner", dict(action="reject", id=blocker))
    new = propose(q, "fresh", TEXT, "*")
    age(q, new)
    assert propose(q, "third", TEXT, "*") == new != old
    assert not list(coordinator.proposal_batch(window(q)))


@pytest.mark.parametrize("backfill", [False, True])
def test_automatic_renewal_uses_new_source_once_even_before_report(q, backfill):
    old = active(q, "Login")
    age(q, old)
    lesson(q, "fresh", TEXT, 2)
    if backfill:
        routine(q, 300)
    # This fixture deliberately omits agent/report so no sweep masks a stale read.
    sent = cycle(q)
    assert [(i["run"], i["automatic_lesson"]) for i in sent] == [("fresh", True)]
    assert not cycle(q)
    assert dict(q("select source,status from proposals")) == {
        "original": "active",
        "fresh": "pending",
    }
    assert q("select count(*) from knowledge_reviews").fetchone()[0] == 1
    assert not q("select 1 from tasks where status='queued'").fetchone()


@pytest.mark.parametrize("different", [False, True])
def test_two_sources_competing_to_renew_create_one_pending_proposal(
    api, tmp_path, different
):
    post, client, team = api
    original, first, second = [complete(post)["run"] for _ in range(3)]
    old = post("evolution/propose", "member", **idea(original))
    post("evolution/resolve", id=old, action="approve", verified=True)
    with sqlite3.connect(tmp_path / "state.db") as db:
        age(db.execute, old)
    barrier = Barrier(2)

    def attempt(item):
        run, scope = item
        barrier.wait(timeout=5)
        return client.post(
            "/api/evolution/propose",
            json=idea(run, scope),
            headers={"Authorization": "Bearer " + team["member"]},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(
            pool.map(attempt, [(first, "*"), (second, "login" if different else "*")])
        )
    assert sorted(r.status_code for r in replies) == (
        [200, 409] if different else [200, 200]
    )
    with sqlite3.connect(tmp_path / "state.db") as db:
        pending = db.execute(
            "select id,source from proposals where status='pending'"
        ).fetchall()
        assert len(pending) == 1 and pending[0][1] in (first, second)
        assert {r.json() for r in replies if r.status_code == 200} == {pending[0][0]}
        assert pending[0][0] != old
    assert not post("queue")
