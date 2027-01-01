"""Read-only execution progress behind an approved improvement proposal."""

import sqlite3

import pytest

from test_access import api
from test_evolution import complete, submit


@pytest.fixture
def followup(api, tmp_path):
    post, _, _ = api
    source = complete(post)["run"]
    entry = post(
        "evolution/propose",
        "member",
        kind="task",
        run=source,
        n=3,
        summary="复核已入队任务",
    )
    path = f"runs/{source}/proposal-status/{entry}"
    assert "followup" not in post(path, method="GET")
    post("evolution/resolve", id=entry, action="approve", verified=True)
    (task,) = post("queue")
    post(
        "heartbeat",
        "worker",
        projects=["core"],
        routes={
            "default": "develop",
            "grill": "grill",
            "contract-review": "contract-review",
            "review": "review",
            "re-verify": "re-verify",
            "evidence": "evidence",
        },
    )

    def progress():
        with sqlite3.connect(tmp_path / "state.db") as db:
            before = list(db.iterdump())
            result = post(path, method="GET")
            assert before == list(db.iterdump())
        assert (
            result["status"] == "queued" and result["decision"]["action"] == "approve"
        )
        return result["followup"]

    return post, task["id"], progress


@pytest.mark.parametrize("choice", ["drop", "approve"])
def test_followup_tracks_actual_work_and_preserves_approval(followup, choice):
    post, task, progress = followup
    assert progress() == dict(id=task, status="queued", run=None)
    for phase in [
        "grill",
        "contract-review",
        "develop",
        "review",
        "re-verify",
        "evidence",
    ]:
        job = post("claim", "worker", projects=["core"])
        assert job["phase"] == phase
        assert progress() == dict(
            id=task,
            status="running",
            run=job["run"],
            worker="worker",
            phase=phase,
            claimed=True,
        )
        submit(
            post,
            job,
            report="阶段验收通过\nTRIAGE: open=0" if phase != "review" else "评审通过",
        )
        after = progress()
        assert not after["claimed"]
        if phase in ("contract-review", "evidence"):
            assert after["status"] == "awaiting_decision"
            decision = next(d for d in post("state")["decisions"] if not d["choice"])
            post(f"decisions/{decision['id']}/resolve", choice=choice)
            if choice == "drop":
                break
        else:
            assert after["status"] == "running"
    end = progress()
    assert (
        end["status"] == end["phase"] == ("done" if choice == "approve" else "dropped")
    )
    assert end["run"] == job["run"] and not post("queue")


@pytest.mark.parametrize(
    "damage",
    [
        "update tasks set run='missing' where id=?",
        "update tasks set project='elsewhere' where id=?",
        "update runs set task='unrelated' where task=?",
        "delete from tasks where id=?",
    ],
)
def test_damaged_link_never_picks_a_similarly_named_task(followup, tmp_path, damage):
    post, task, progress = followup
    post("claim", "worker", projects=["core"])
    post("tasks", project="core", title="复核已入队任务", grade="M", eta=60)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(damage, (task,))
    assert progress() is None


def test_requeue_distinguishes_old_worker_from_current_claim(
    followup, tmp_path, monkeypatch
):
    post, task, progress = followup
    monkeypatch.setenv("RUNLOOM_MAX_ATTEMPTS", "3")
    job = post("claim", "worker", projects=["core"])
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update lease_clock set renewed=0 where run=?", (job["run"],))
    post("queue")
    assert progress() == dict(
        id=task,
        status="queued",
        run=job["run"],
        phase="grill",
        worker="worker",
        claimed=False,
    )


@pytest.mark.parametrize("damage", ["missing", "duplicate", "resolved", "claimed"])
def test_pending_link_requires_one_unclaimed_live_decision(followup, tmp_path, damage):
    post, task, progress = followup
    for phase in ["grill", "contract-review"]:
        job = post("claim", "worker", projects=["core"])
        assert job["phase"] == phase
        submit(post, job)
    decision, = [d for d in post("state")["decisions"] if not d["choice"]]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("insert into decisions values('other','elsewhere','same','develop',null,'now')")
        db.commit()
        assert progress()["pending_id"] == decision["id"]
        if damage == "missing":
            db.execute("delete from decisions where id=?", (decision["id"],))
        elif damage == "resolved":
            db.execute("update decisions set choice='approve' where id=?", (decision["id"],))
        elif damage == "duplicate":
            db.execute("update decisions set run=? where id='other'", (job["run"],))
        else:
            db.execute("update runs set lease='invalid' where task=?", (task,))
    assert "pending_id" not in progress()



def test_inbox_snapshot_never_sweeps_an_expired_lease(followup, tmp_path, monkeypatch):
    post, task, progress = followup
    monkeypatch.setenv("RUNLOOM_MAX_ATTEMPTS", "3")
    job = post("claim", "worker", projects=["core"])
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update lease_clock set renewed=0 where run=?", (job["run"],))
        db.commit()
        before = list(db.iterdump())
        post("state?readonly=1", "member", status=403, method="GET")
        state = post("state?readonly=1", method="GET")
        assert any(t["id"] == task and t["status"] == "running" for t in state["tasks"])
        assert before == list(db.iterdump())
    post("state", method="GET")
    assert progress()["status"] == "queued"
