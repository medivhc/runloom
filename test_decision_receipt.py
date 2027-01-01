"""After a lost response, query only the original decision with no side effects."""

import sqlite3

import pytest

from test_access import api
from test_proposal_followup import followup, pending_followup


@pytest.mark.parametrize("choice", ["approve", "drop"])
def test_receipt_is_scoped_read_only_and_does_not_follow_a_later_decision(
    api, pending_followup, tmp_path, choice
):
    post, _, key, run = pending_followup
    _, client, team = api
    path = f"runs/{run}/decision-status/{key}"
    for actor in ("viewer", "member", "worker"):
        post(path, actor, status=403, method="GET")
    post(path, status=405)
    post(f"runs/another/decision-status/{key}", status=404, method="GET")
    expected = dict(id=key, run=run, actor="owner", choice=None, resolved_by=None)
    assert post(path, method="GET") == expected
    post(f"decisions/{key}/resolve", choice=choice)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("insert into decisions values('next',?,'other','done',null,null)", (run,))
        db.commit()
        before = list(db.iterdump())
        response = client.get("/api/" + path, headers={"Authorization": "Bearer " + team["owner"]})
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == dict(expected, choice=choice, resolved_by="owner")
        assert before == list(db.iterdump())


@pytest.mark.parametrize("damage", ["missing", "duplicate", "mismatch", "not_owner"])
def test_receipt_never_guesses_who_resolved(pending_followup, tmp_path, damage):
    post, _, key, run = pending_followup
    op = f"decisions/{key}/resolve"
    post(op, choice="approve")
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute({
            "missing": "delete from audit where event=?",
            "duplicate": "insert into audit select * from audit where event=?",
            "mismatch": "update audit set detail='drop' where event=?",
            "not_owner": "update audit set actor='member' where event=?",
        }[damage], (op,))
    receipt = post(f"runs/{run}/decision-status/{key}", method="GET")
    assert receipt["choice"] == "approve" and receipt["resolved_by"] is None


def test_only_explicit_pre_write_rejection_marks_decision_as_rejected(
    api, pending_followup
):
    post, _, key, run = pending_followup
    _, client, team = api
    url = f"/api/decisions/{key}/resolve"

    def send(choice, actor="owner"):
        return client.post(
            url, json={"choice": choice},
            headers={"Authorization": "Bearer " + team[actor]},
        )

    marker = "X-Runloom-Decision"
    assert marker not in send("drop", "viewer").headers
    for choice in ("invalid", "request_fix"):
        denied = send(choice)
        assert denied.status_code == 409 and denied.headers.get(marker) == "rejected"
    assert post(f"runs/{run}/decision-status/{key}", method="GET")["choice"] is None
    accepted = send("approve")
    assert accepted.json() is True and marker not in accepted.headers
    conflict = send("drop")
    assert conflict.status_code == 409 and conflict.headers.get(marker) == "rejected"
    assert post(f"runs/{run}/decision-status/{key}", method="GET")["choice"] == "approve"
