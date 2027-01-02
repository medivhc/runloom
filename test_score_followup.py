"""Score feedback becomes a fenced draft, never a direct task or review gate."""
import json
import sqlite3

import coordinator
from test_evolution import board  # noqa: F401
from test_review_scorecard import card
from test_submissions import prepare, claim, submit, approve


def archive(board):
    submit(board, prepare(board), "dev")
    review = claim(board, "review")
    submit(board, review, "peer", report="TRIAGE: open=0", review_scores=card())
    assert board("agent/inbox", "coordinator")["score_followups"] == []
    submit(board, claim(board, "evidence"), "dev", "PASS",
           "Checked the required input boundary and recorded actual fixture evidence.")
    approve(board, "done")
    return review["run"]


def candidate(board):
    data = board("agent/inbox", "coordinator", proposal_window=True)
    return next(i for i in coordinator.proposal_batch(data) if i.get("automatic_score"))


def test_score_gap_proposal_is_not_direct_execution(board):
    run = archive(board)
    idea = candidate(board)
    assert idea["run"] == run and idea["automatic_score"]["dimension"] == "performance"
    assert board("queue") == []
    key = board("evolution/propose", "coordinator", **idea)
    assert board("evolution/propose", "coordinator", **idea) == key
    after = board("agent/inbox", "coordinator", proposal_window=True)
    assert not any(i.get("automatic_score") for i in coordinator.proposal_batch(after))
    assert board("queue") == []


def test_stale_or_forged_score_proposal_is_rejected(board, tmp_path):
    run = archive(board)
    idea = candidate(board)
    board("evolution/propose", "member", 403, **idea)
    board("evolution/propose", "coordinator", 409,
          **(idea | dict(summary="forged")))
    with sqlite3.connect(tmp_path / "state.db") as db:
        h = json.loads(db.execute("select history from runs where id=?", (run,)).fetchone()[0])
        h[idea["n"]-1]["review_scores"]["dimensions"]["performance"]["score"] = 4
        db.execute("update runs set history=? where id=?", (json.dumps(h), run))
    board("evolution/propose", "coordinator", 409, **idea)
    assert board("agent/inbox", "coordinator")["score_followups"] == []
    assert board("queue") == []
