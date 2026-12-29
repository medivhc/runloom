"""Owner gates and live progress with synthetic stage reports only."""

import json
import sqlite3
from test_evolution import board, cycle, submit, complete, approve


def plan(post, goal="仅测试输入；修正文案"):
    key = post("goals", goal=goal, project="core")
    cycle(post)
    post("goals/resolve", id=key, action="approve")
    post(
        "heartbeat",
        "worker",
        projects=["core"],
        routes={"default": "develop", "review": "review", "evidence": "evidence"},
    )
    return key


def progress(post):
    return post("state")["evolution"]["goals"][0]["progress"]


def claim(post):
    return post("claim", "worker", projects=["core"])


def resolve(post, choice="approve"):
    pending = next(d for d in post("state")["decisions"] if d["choice"] is None)
    post("decisions/" + pending["id"] + "/resolve", choice=choice)


def archive(post):
    for phase in ("develop", "review", "evidence"):
        job = claim(post)
        assert job["phase"] == phase
        submit(post, job)
    resolve(post)


def test_manager_tracks_goal_until_owner_accepts(board, tmp_path):
    key = plan(board)
    initial = progress(board)
    assert initial["total"] == 2 and initial["state"] == "queued"
    board("goals/accept", "owner", 409, id=key, revision=initial["revision"])
    archive(board)
    interim = progress(board)
    assert (
        interim["percent"] == 50 and interim["next_task"] == interim["steps"][1]["task"]
    )
    assert board("agent/inbox", "coordinator")["tracking"][0]["done"] == 1
    archive(board)
    final = progress(board)
    assert final["can_accept"] and final["percent"] == 100
    assert cycle(board)["goal_actions"][0]["state"] == "approval"
    board("goals/accept", "owner", 409, id=key, revision=initial["revision"])
    for actor in ("worker", "coordinator", "member", "viewer"):
        board("goals/accept", actor, 403, id=key, revision=final["revision"])
    board("goals/accept", id=key, revision=final["revision"])
    board("goals/accept", "owner", 409, id=key, revision=final["revision"])
    assert not cycle(board)["goal_actions"]
    assert progress(board)["state"] == "accepted"
    with sqlite3.connect(tmp_path / "state.db") as db:
        evidence = db.execute(
            "select evidence from goal_acceptance where goal=?", (key,)
        ).fetchone()[0]
        assert all(t["digest"] in evidence for t in final["steps"])


def test_replacement_preserves_old_run_and_relinks_only_the_goal(board):
    key = plan(board)
    job = claim(board)
    old = job["task"]["id"]
    unrelated = board(
        "tasks", title="external", project="other", eta=2, dep=old, grade="S"
    )
    assert progress(board)["state"] == "running"
    submit(board, job, verdict="BLOCKED")
    pending = progress(board)
    assert pending["state"] == "waiting" and not pending["can_replan"]
    replacement = dict(
        id=key, revision=pending["revision"], title="补充复现和验证", eta=30, grade="S"
    )
    board("goals/replan", "owner", 409, **replacement)
    resolve(board, "drop")
    blocked = progress(board)
    assert cycle(board)["goal_actions"][0]["state"] == "blocked"
    assert blocked["can_replan"]
    assert "前置条件" in blocked["suggestion"]["title"]
    board("goals/replan", "owner", 409, **replacement)
    replacement.update(revision=blocked["revision"])
    board("goals/replan", "coordinator", 403, **replacement)
    for patch in [dict(eta=True), dict(title="password=secret"), dict(grade="X")]:
        board("goals/replan", "owner", 422, **(replacement | patch))
    new = board("goals/replan", **replacement)
    board("goals/replan", "owner", 409, **replacement)
    after = progress(board)
    assert after["repairs"][0]["old_task"] == old
    assert after["steps"][1]["dep"] == new and after["next_task"] == new
    tasks = {t["id"]: t for t in board("state")["tasks"]}
    assert tasks[unrelated]["dep"] == old and tasks[old]["status"] == "dropped"
    assert tasks[old]["run"] == job["run"]
    assert claim(board)["task"]["id"] == new


def test_tracking_rejects_missing_evidence(board, tmp_path):
    key = plan(board, "仅测试回归")
    archive(board)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("delete from captures where phase='evidence'")
    state = progress(board)
    assert state["state"] == "blocked"
    board("goals/accept", "owner", 409, id=key, revision=state["revision"])


def test_entry_impact_and_experiment_cohorts(board):
    complete(board, True)
    complete(board, True)
    cycle(board)

    def proposal(kind):
        return next(
            p for p in board("state")["evolution"]["proposals"] if p["kind"] == kind
        )

    knowledge = proposal("knowledge")["id"]
    approve(board, knowledge)
    approve(board, proposal("experiment")["id"])
    sample = complete(board)
    assert proposal("knowledge")["impact"]["unrated"] == 1
    board(
        "evolution/feedback",
        "member",
        entry=knowledge,
        run=sample["run"],
        feedback="used",
    )
    assert proposal("knowledge")["impact"] == dict(
        assigned=1, used=1, archived=1, unused=0, wrong=0, unrated=0
    )
    baseline = proposal("experiment")["impact"]["baseline"]
    assert baseline["runs"] == 2 and baseline["rate"] == 1 and baseline["stages"] == 8
    obs = proposal("experiment")["impact"]["observed"]
    assert (
        obs["runs"] == 1
        and obs["rate"] == 0
        and obs["usd"] is None
        and obs["missing_cost"] == 3
    )


def test_owner_cannot_accept_changed_report(board, tmp_path):
    key = plan(board, "仅测试回归")
    archive(board)
    final = progress(board)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(
            "update runs set history=json_set(history,'$[#-1].report','changed')"
        )
    board("goals/accept", "owner", 409, id=key, revision=final["revision"])
    assert board("state")["evolution"]["goals"][0]["status"] == "queued"


def test_out_of_order_archives_do_not_select_a_replacement_by_count(board, tmp_path):
    key = plan(board)
    archive(board)
    with sqlite3.connect(tmp_path / "state.db") as db:
        plan_rows = json.loads(
            db.execute("select plan from goals where id=?", (key,)).fetchone()[0]
        )
        db.execute(
            "update goals set plan=? where id=?", (json.dumps(plan_rows[::-1]), key)
        )
    state = progress(board)
    assert state["state"] == "blocked" and "归档顺序" in state["reason"]
    assert (
        not state["can_accept"] and not state["can_replan"] and not state["suggestion"]
    )
    board(
        "goals/replan",
        "owner",
        409,
        id=key,
        revision=state["revision"],
        title="replacement",
        grade="S",
        eta=1,
    )
    assert len(board("state")["tasks"]) == 2


def test_duplicate_archived_step_blocks_goal_acceptance(board, tmp_path):
    key = plan(board)
    archive(board)
    with sqlite3.connect(tmp_path / "state.db") as db:
        steps = json.loads(
            db.execute("select plan from goals where id=?", (key,)).fetchone()[0]
        )
        db.execute(
            "update goals set plan=? where id=?",
            (json.dumps([steps[0], steps[0]]), key),
        )
    state = progress(board)
    assert state["state"] == "blocked" and not state["can_accept"]
    board("goals/accept", "owner", 409, id=key, revision=state["revision"])


def test_reordered_completed_steps_do_not_accept_goal(board, tmp_path):
    key = plan(board)
    archive(board)
    archive(board)
    assert progress(board)["can_accept"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        steps = json.loads(db.execute("select plan from goals where id=?", (key,)).fetchone()[0])
        db.execute("update goals set plan=? where id=?", (json.dumps(steps[::-1]), key))
    state = progress(board)
    assert state["state"] == "blocked" and not state["can_accept"]
    board("goals/accept", "owner", 409, id=key, revision=state["revision"])
