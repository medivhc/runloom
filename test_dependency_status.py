"""Coordinator dependency diagnosis must leave dispatch and approvals unchanged."""

import json
import sqlite3

import coordinator
from test_access import api


def enqueue(post, project, dep=None):
    return post("tasks", project=project, title="same", grade="S", eta=1, dep=dep)


def test_drop_cross_project_and_pause_without_rewriting_queue(api):
    post, _, _ = api
    post("heartbeat", "worker", projects=["alpha", "beta"], routes={"default": "demo"})
    parent = enqueue(post, "alpha")
    job = post("claim", "worker", projects=["alpha"])
    post(
        "result",
        "worker",
        run=job["run"],
        lease=job["lease"],
        model=job["model"],
        session="s",
        verdict="BLOCKED",
        report="private worker report",
    )
    key = post("runs/" + job["run"])["pending"][0]["id"]
    child = enqueue(post, "beta", parent)
    grandchild = enqueue(post, "alpha", child)
    ready = enqueue(post, "alpha")
    pending = post("agent/inbox", "coordinator")["queue"][0]
    assert pending["dependency_status"] == "awaiting_decision"
    assert pending["held"] == "dependency"
    post("decisions/" + key + "/resolve", "coordinator", 403, choice="drop")
    post("decisions/" + key + "/resolve", choice="drop")
    before = post("queue")
    reply = coordinator.rpc(
        {"id": 1, "method": "tools/call", "params": {"name": "inbox"}},
        lambda path, body: post(path, "coordinator", **body),
    )
    queue = json.loads(reply["result"]["content"][0]["text"])["queue"]
    assert [(t["id"], t["dep"], t["dependency_status"], t["held"]) for t in queue] == [
        (child, parent, "dropped", "dependency"),
        (grandchild, child, "queued", "dependency"),
        (ready, None, None, None),
    ]
    assert "private worker report" not in json.dumps(queue)
    for options in (
        {"proposal_window": True},
        {"proposal_window": True, "backfill": True},
    ):
        assert post("agent/inbox", "coordinator", **options)["queue"] == queue
    assert post("queue") == before
    post("projects/save", name="beta", worker="worker", paused=True, version=0)
    paused = post("agent/inbox", "coordinator")["queue"][0]
    assert paused["held"] == "paused" and paused["dependency_status"] == "dropped"
    report = post("agent/report", "coordinator")
    assert report["next"] == ready
    assert report["dependency_alerts"] == {"dropped": 1, "failed": 0, "unknown": 0}
    post("agent/inbox", "viewer", 403)


def test_unverified_dependencies_stay_held_and_done_releases(api, tmp_path):
    post, _, _ = api
    parent = enqueue(post, "alpha")
    child = enqueue(post, "beta", parent)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("delete from queue_order where id=?", (parent,))
        for state in ("running", "blocked", "failed", "invalid-private", "done", None):
            if state:
                db.execute("update tasks set status=? where id=?", (state, parent))
            else:
                db.execute("delete from tasks where id=?", (parent,))
            db.commit()
            (row,) = post("agent/inbox", "coordinator")["queue"]
            expected = state if state and state != "invalid-private" else "unknown"
            assert row["dependency_status"] == expected
            assert row["held"] == (None if state == "done" else "dependency")
            report = post("agent/report", "coordinator")
            assert report["next"] == (child if state == "done" else None)
            assert sum(report["dependency_alerts"].values()) == int(
                expected in ("failed", "unknown")
            )


def test_alerts_count_direct_queue_rows_not_distinct_parents(api, tmp_path):
    post, _, _ = api
    parent = enqueue(post, "alpha")
    first = enqueue(post, "beta", parent)
    enqueue(post, "alpha", parent)
    enqueue(post, "beta", first)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("delete from queue_order where id=?", (parent,))
        db.execute("update tasks set status='failed' where id=?", (parent,))
        db.execute(
            "insert into tasks values('other', 'unrelated', 'alpha', 'S', "
            "1, null, 'dropped', '', null)"
        )
    report = post("agent/report", "coordinator")
    assert report["dependency_alerts"] == {"dropped": 0, "failed": 2, "unknown": 0}
    assert report["queue"] == 3 and report["next"] is None
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update tasks set status='done' where id=?", (parent,))
    report = post("agent/report", "coordinator")
    assert report["dependency_alerts"] == {"dropped": 0, "failed": 0, "unknown": 0}
    assert report["next"] == first
