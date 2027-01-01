"""Read-only execution progress behind an approved improvement proposal."""

import json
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


@pytest.fixture
def pending_followup(followup, tmp_path):
    post, task, _ = followup
    for phase in ("grill", "contract-review"):
        job = post("claim", "worker", projects=["core"])
        assert job["phase"] == phase
        submit(post, job, report="private stage contents")
    with sqlite3.connect(tmp_path / "state.db") as db:
        source, entry = db.execute("select source,id from proposals where task=?", (task,)).fetchone()
        key, = db.execute("select id from decisions where run=?", (job["run"],)).fetchone()
    return post, f"runs/{source}/proposal-status/{entry}?pending={key}", key, job["run"]


def test_focus_reads_only_the_requested_decision(pending_followup, tmp_path, monkeypatch):
    import diagnostics

    post, path, key, run = pending_followup
    post(path, "member", status=403, method="GET")
    post(path, "viewer", status=403, method="GET")
    post(path + "&pending=other", status=422, method="GET")
    post(path.split("?")[0] + "?pending=", status=422, method="GET")
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update runs set history='invalid unrelated history' where id<>?", (run,))
        db.execute("insert into decisions values('other','elsewhere','private reason','done',null,null)")
        db.commit()
        before = list(db.iterdump())
        monkeypatch.setattr(diagnostics, "report", lambda *a, **kw: pytest.fail("global diagnostics"))
        data = post(path, method="GET")
        focused = data["decision_page"]
        assert focused["pending_count"] == 2
        assert focused["item"]["id"] == key and focused["item"]["run"] == run
        assert [stage["phase"] for stage in focused["history"]] == ["grill", "contract-review"]
        assert all(set(stage) == {"phase", "verdict", "weak"} for stage in focused["history"])
        assert "private" not in json.dumps(data)
        assert "decision_page" not in post(path.split("?")[0], method="GET")
        assert before == list(db.iterdump())


@pytest.mark.parametrize("damage", ["duplicate", "replaced", "wrong", "missing"])
def test_focus_does_not_substitute_another_decision(pending_followup, tmp_path, damage):
    post, path, key, run = pending_followup
    with sqlite3.connect(tmp_path / "state.db") as db:
        if damage == "duplicate":
            db.execute("insert into decisions values('extra',?,'another','done',null,null)", (run,))
        elif damage == "replaced":
            db.execute("update decisions set id='replacement' where id=?", (key,))
        elif damage == "wrong":
            path += "wrong"
        else:
            db.execute("delete from decisions where id=?", (key,))
    page = post(path, method="GET")["decision_page"]
    assert page["item"] is None and "history" not in page


def test_focus_preserves_weak_warning_and_return_to_fix(pending_followup, tmp_path):

    post, path, key, run = pending_followup
    events = [
        dict(phase="develop", weak=True, verdict="PASS"),
        dict(phase="review", weak=False, verdict="PASS", triage_open=1),
    ]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update runs set phase='review', history=? where id=?", (json.dumps(events), run))
        db.execute("update decisions set target='re-verify' where id=?", (key,))
    page = post(path, method="GET")["decision_page"]
    assert page["item"]["can_request_fix"]
    assert page["history"][0]["weak"] and page["history"][-1]["verdict"] == "PASS"


def test_focus_badge_skips_accepted_goals_but_counts_pending_and_actionable(
    pending_followup, tmp_path, monkeypatch
):
    import goal_tracking

    post, path, _, _ = pending_followup
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.executemany(
            "insert into goals values(?,'owner','core','example',null,'[]',null,?)",
            [(status, status) for status in ("accepted", "queued", "pending", "rejected")],
        )

    def inspect(q, goal):
        assert goal["status"] == "queued"
        return dict(can_accept=True, can_replan=False)

    monkeypatch.setattr(goal_tracking, "inspect", inspect)
    assert post(path, method="GET")["decision_page"]["pending_count"] == 3
    assert post("audit", method="GET")["audit_page"]["pending_count"] == 3
