"""Knowledge approval and first claims apply the same 90-day window."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3
from threading import Barrier

import pytest

import evolution
from test_access import api
from test_evolution import complete, start
from test_knowledge_impact import approve, propose, read


def backdate(db, entry, at="2000-01-01T00:00:00+00:00"):
    db.execute("update proposals set updated=? where id=?", (at, entry))
    db.commit()


def status(db, entry):
    return db.execute("select status from proposals where id=?", (entry,)).fetchone()[0]


def stale_events(db):
    return db.execute(
        "select actor,detail from audit where event='改进提案 · stale' order by detail"
    ).fetchall()


def activate(post, run, scope, text):
    key = propose(post, run, text, scope)
    approve(post, key)
    return key


@pytest.mark.parametrize("microseconds", [-1, 0, 1])
def test_cutoff_is_strict_and_preview_is_read_only(api, tmp_path, monkeypatch, microseconds):
    post, _, _ = api
    run = complete(post)["run"]
    key = activate(post, run, "*", "原知识")
    new = propose(post, run, "新知识", "*")
    instant = datetime.now(timezone.utc).replace(microsecond=500000)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant

    monkeypatch.setattr(evolution, "datetime", Clock)
    monkeypatch.setattr(evolution, "LIMIT", 1)
    stamp = instant - timedelta(days=90, microseconds=microseconds)
    overdue = microseconds > 0
    with sqlite3.connect(tmp_path / "state.db") as db:
        backdate(db, key, stamp.isoformat())
        before = list(db.iterdump())
        impact = read(post, run, new)["impact"]
        assert list(db.iterdump()) == before
        assert impact.get("due_count", 0) == int(overdue)
        assert impact.get("budget_full", False) is not overdue
        approve(post, new, status=200 if overdue else 409)
        assert status(db, key) == ("stale" if overdue else "active")
        assert stale_events(db) == ([("system", key)] if overdue else [])


@pytest.mark.parametrize("scope", ["login", "LOGIN"])
def test_expiring_after_preview_invalidates_old_replacement_or_variant(api, tmp_path, scope):
    post, _, _ = api
    run = complete(post)["run"]
    old = activate(post, run, scope, "旧登录步骤")
    new = propose(post, run, "新登录步骤", "login")
    impact = read(post, run, new)["impact"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        backdate(db, old)
        approve(
            post, new, status=409, replace=old if scope == "login" else None,
            reviewed_replacement=impact["prior"], reviewed_variants=impact["variants"],
        )
        assert status(db, old) == "active" and not stale_events(db)
        fresh = read(post, run, new)["impact"]
        assert fresh["due_count"] == 1
        assert fresh["prior"] is None and fresh["variants"] == []
        approve(post, new, reviewed_replacement=None, reviewed_variants=[])
        assert status(db, old) == "stale" and stale_events(db) == [("system", old)]
        assert db.execute(
            "select supersedes from knowledge_reviews where entry=?", (new,)
        ).fetchone() == (None,)


def test_reject_and_failed_approval_do_not_expire_or_change_existing_runs(api, tmp_path):
    post, _, _ = api
    run = complete(post)["run"]
    old = activate(post, run, "*", "已有记录")
    other = activate(post, run, "other", "另一项目记录")
    bound = start(post, title="旧任务")["run"]
    reject = propose(post, run, "不采用", "*")
    new = propose(post, run, "新做法", "*")
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update proposals set project='other' where id=?", (other,))
        backdate(db, other)
        backdate(db, old)
        post("evolution/resolve", action="reject", id=reject)
        approve(post, new, status=422, category="invalid")
        assert status(db, old) == "active" and not stale_events(db)
        approve(post, new)
        assert status(db, other) == "active"
        assert status(db, old) == "stale" and stale_events(db) == [("system", old)]
        ids = db.execute("select entry from injections where run=?", (bound,)).fetchall()
        assert ids == [(old,)]
        assert db.execute("select count(*) from learning where run=?", (bound,)).fetchone() == (1,)


def test_two_owners_compete_for_one_due_slot_once(api, tmp_path):
    post, client, team = api
    run = complete(post)["run"]
    team["owner:second"] = "second-owner-fixture"
    keys = [activate(post, run, "*", f"已有知识 {i}") for i in range(40)]
    entries = [propose(post, run, f"待批准 {i}", "*") for i in range(2)]
    with sqlite3.connect(tmp_path / "state.db") as db:
        backdate(db, keys[0])
    docs = [read(post, run, key) for key in entries]
    barrier = Barrier(2)

    def decide(i):
        actor = ["owner", "owner:second"][i]
        barrier.wait(timeout=5)
        return client.post(
            "/api/evolution/resolve",
            json=dict(id=entries[i], review=docs[i]["review"], action="approve", verified=True),
            headers={"Authorization": "Bearer " + team[actor]},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(decide, range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert all(d["impact"]["due_count"] == 1 for d in docs)
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert sorted(status(db, key) for key in entries) == ["active", "pending"]
        assert stale_events(db) == [("system", keys[0])]
        assert db.execute("select count(*) from proposals where status='active'").fetchone() == (40,)
        assert db.execute("select count(*) from knowledge_reviews").fetchone() == (41,)
