"""Coordinator requests must not load every archived task into Python."""

import sqlite3

import pytest

import evolution
from test_access import api
from test_evolution import complete


@pytest.fixture
def observed(api, tmp_path, monkeypatch):
    post, _, _ = api
    run = complete(post)["run"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.executemany(
            "insert into tasks values(?, 'archive', 'core', 'S', 1, null, 'done', '', null)",
            [(f"old-{i}",) for i in range(500)],
        )
    received = []
    handle = evolution.handle

    def inspect(q, actor, op, body, ts):
        received.append((op, {t["id"] for t in ts}))
        return handle(q, actor, op, body, ts)

    monkeypatch.setattr(evolution, "handle", inspect)
    return post, run, received


@pytest.mark.parametrize("actor", ["coordinator", "member"])
def test_proposal_only_reads_its_own_source(observed, actor):
    post, run, received = observed
    idea = dict(kind="knowledge", run=run, n=1, summary="复验步骤", scope="Login")
    key = post("evolution/propose", actor, **idea)
    assert post("evolution/propose", actor, **idea) == key
    post("evolution/propose", actor, 409, **(idea | {"scope": "*"}))
    post("evolution/propose", actor, 422, **(idea | {"n": 999}))
    post("evolution/propose", "viewer", 403, **idea)
    assert all(not ids for _, ids in received) and len(received) == 5
    assert not post("queue")


def test_both_inboxes_and_report_only_need_queue_and_completed_dependencies(
    observed, tmp_path
):
    post, _, received = observed
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("insert into projects values('paused',1,null,1)")
        for pos, (task, project, dep) in enumerate(
            [
                ("blocked", "core", "ready"),
                ("onhold", "paused", "old-1"),
                ("ready", "core", "old-1"),
                ("other", "core", None),
            ]
        ):
            db.execute(
                "insert into tasks values(?,?,?,'S',1,?,'queued','',null)",
                (task, task, project, dep),
            )
            db.execute("insert into queue_order values(?,?)", (task, pos))
    for options in (
        {},
        {"proposal_window": True},
        {"proposal_window": True, "backfill": True},
    ):
        data = post("agent/inbox", "coordinator", **options)
        assert [(t["id"], t["held"]) for t in data["queue"]] == [
            ("blocked", "dependency"),
            ("onhold", "paused"),
            ("ready", None),
            ("other", None),
        ]
    summary = post("agent/report", "coordinator")
    assert summary["next"] == "ready" and summary["queue"] == 4
    assert len(received) == 4
    expected = {"blocked", "ready", "onhold", "other", "old-1"}
    assert all(ids == expected for _, ids in received), [
        len(ids) for _, ids in received
    ]

    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update tasks set status='done' where id='ready'")
    assert post("agent/report", "coordinator")["next"] == "blocked"
    assert received[-1][1] == expected
