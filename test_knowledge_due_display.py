"""Read-only expiry hints must never rewrite a decision or a run binding."""

from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

import evolution
from test_access import api
from test_evolution import complete
from test_knowledge_impact import approve, propose
from test_knowledge_source import trace


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_server_clock_drives_each_projection_without_mutation(
    trace, tmp_path, monkeypatch, offset
):
    post, _, _, source, run, entry = trace
    instant = datetime.now(timezone.utc).replace(microsecond=500000)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant

    monkeypatch.setattr(evolution, "datetime", Clock)
    stamp = (instant - timedelta(days=90, microseconds=offset)).isoformat()
    post("viewer-access", allow=True)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update proposals set updated=? where id=?", (stamp, entry))
        db.commit()
        before = list(db.iterdump())
        for actor in ("owner", "member", "viewer"):
            state = post("state", actor, method="GET")
            row = next(p for p in state["evolution"]["proposals"] if p["id"] == entry)
            item = post(f"runs/{run}", actor, method="GET")["learning"]["knowledge"][0]
            assert row["status"] == item["status"] == "active"
            assert row["source"] == item["source"] == source
            assert "updated" not in item
            proposal = post(f"runs/{source}/proposals/{entry}", actor, method="GET")
            injection = post(f"runs/{run}/knowledge/{entry}", actor, method="GET")
            assert proposal["report"] == injection["report"] == "NOT_RUN"
            for record in (row, item, proposal, injection):
                assert record.get("review_due", False) is (offset > 0)
        assert before == list(db.iterdump())


def test_same_summary_new_source_and_sweep_keep_history_distinct(api, tmp_path):
    post, _, _ = api
    source = complete(post)["run"]
    old = propose(post, source, "核对旧记录", "*")
    approve(post, old)
    new_run = complete(post)["run"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update proposals set updated='2000-01-01' where id=?", (old,))
        db.commit()
        new = propose(post, new_run, "核对旧记录", "*")
        assert new != old
        db.execute("update proposals set updated='2000-01-01' where id=?", (new,))
        db.commit()
        before = list(db.iterdump())
        rows = {
            p["id"]: p
            for p in post("state", "viewer", method="GET")["evolution"]["proposals"]
        }
        assert rows[old]["review_due"] and rows[old]["source"] == source
        assert rows[new]["status"] == "pending" and rows[new]["source"] == new_run
        assert not rows[new].get("review_due")
        post(f"runs/{source}/proposals/{old}", "viewer", 403, method="GET")
        assert list(db.iterdump()) == before
        post("agent/report", "coordinator")
        after = list(db.iterdump())
        entries = {p["id"]: p for p in post("state")["evolution"]["proposals"]}
        assert entries[old]["status"] == "stale" and not entries[old].get("review_due")
        assert entries[new]["status"] == "pending"
        bound = post("runs/" + new_run, method="GET")["learning"]["knowledge"][0]
        assert bound["id"] == old and bound["status"] == "stale"
        assert not bound.get("review_due")
        proof = post(f"runs/{new_run}/knowledge/{old}", method="GET")
        assert proof["source"] == source and not proof.get("review_due")
        assert list(db.iterdump()) == after
        assert db.execute(
            "select count(*) from audit where event='改进提案 · stale' and detail=?",
            (old,),
        ).fetchone() == (1,)
