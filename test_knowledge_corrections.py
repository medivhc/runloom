"""Late corrections invalidate only the affected dashboard review."""

import sqlite3

import pytest

from test_access import api
from test_evolution import complete
from test_knowledge_impact import approve, propose, read


@pytest.fixture
def late_vote(api, tmp_path):
    post, _, _ = api
    text = "核对非零起点"
    old = propose(post, complete(post)["run"], text, "*")
    approve(post, old)
    first, late = [complete(post)["run"] for _ in range(2)]
    post("evolution/feedback", "member", entry=old, run=first, feedback="wrong")
    current = complete(post)["run"]
    new = propose(post, current, text, "*")
    doc = read(post, current, new)
    assert doc["previous_usage"][old]["wrong"] == 1
    return post, tmp_path / "state.db", old, late, current, new, doc


def test_new_correction_after_comparison_requires_fresh_confirmation(late_vote):
    post, ledger, old, late, current, new, doc = late_vote
    result = post(f"runs/{current}/proposals/{new}?review=1&compare={old}", method="GET")
    assert result["usage"]["wrong"] == 1
    post("evolution/feedback", "member", entry=old, run=late, feedback="wrong")
    with sqlite3.connect(ledger) as db:
        before = list(db.iterdump())
        conflict = approve(
            post, new, status=409, review=doc["review"], reviewed_corrections={old: 1}
        )
        assert "纠错" in conflict["detail"] and late not in conflict["detail"]
        assert before == list(db.iterdump())
    fresh = read(post, current, new)
    assert fresh["previous_usage"][old]["wrong"] == 2
    approve(post, new, review=fresh["review"], reviewed_corrections={old: 2})
    assert not post("queue")


@pytest.mark.parametrize("vote", ["used", "unused"])
def test_non_corrections_do_not_interrupt_the_decision(late_vote, vote):
    post, _, old, late, _, new, doc = late_vote
    post("evolution/feedback", "member", entry=old, run=late, feedback=vote)
    approve(post, new, review=doc["review"], reviewed_corrections={old: 1})


@pytest.mark.parametrize("snapshot", [{}, {"other": 1}, None])
def test_missing_or_unrelated_history_cannot_confirm(late_vote, snapshot):
    post, _, _, _, _, new, doc = late_vote
    approve(post, new, status=409, review=doc["review"], reviewed_corrections=snapshot)


def test_legacy_clients_and_rejection_do_not_require_feedback_snapshot(late_vote):
    post, _, old, late, current, new, doc = late_vote
    post("evolution/feedback", "member", entry=old, run=late, feedback="wrong")
    post("evolution/resolve", id=new, action="reject", review=doc["review"],
         reviewed_corrections={old: 1})
    other = propose(post, current, "复查时间窗口", "*")
    approve(post, other)


@pytest.mark.parametrize("value", [True, 1.0, "1"])
def test_correction_counts_must_be_integers(late_vote, value):
    post, _, old, _, _, new, doc = late_vote
    approve(post, new, status=409, review=doc["review"], reviewed_corrections={old: value})


def test_correction_from_unrelated_knowledge_does_not_block(late_vote):
    post, _, old, _, current, new, doc = late_vote
    unrelated = propose(post, current, "核对重试记录", "*")
    approve(post, unrelated)
    run = complete(post)["run"]
    post("evolution/feedback", "member", entry=unrelated, run=run, feedback="wrong")
    approve(post, new, review=doc["review"], reviewed_corrections={old: 1})
