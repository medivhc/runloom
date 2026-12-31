"""Owner decision attribution is distinct from the current proposal status."""

import sqlite3

import pytest

from test_access import api
from test_evolution import complete


def propose(post, run, kind):
    return post(
        "evolution/propose",
        "member",
        kind=kind,
        run=run,
        n=3,
        summary="核实原始批准记录",
        **({"rule": "trace"} if kind == "experiment" else {}),
    )


@pytest.mark.parametrize("kind", ["knowledge", "task", "experiment"])
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_original_decision_after_audit_rollover(api, tmp_path, kind, action):
    post, client, team = api
    team["owner:first"] = "first-test-owner"
    first = complete(post)["run"]
    second = complete(post)["run"]
    entry = propose(post, first, kind)
    path = f"runs/{first}/proposal-status/{entry}"
    assert "decision" not in post(path, method="GET")
    post("evolution/resolve", "owner:first", id=entry, action=action, verified=True)
    initial = post(path, method="GET")["decision"]
    assert initial == {"actor": "owner:first", "action": action, "at": initial["at"]}
    if action == "approve" and kind != "task":
        post("evolution/resolve", id=entry, action="revert")
    other = propose(post, second, kind)
    post("evolution/resolve", id=other, action="reject")
    post("viewer-access", allow=True)
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert db.execute(
            "select at from audit where actor='owner:first' and detail=?", (entry,)
        ).fetchone() == (initial["at"],)
        db.executemany(
            "insert into audit values(?,?,?,?)",
            [(initial["at"], "member", "example", str(i)) for i in range(100)],
        )
        db.commit()
        assert all(e["detail"] != entry for e in post("audit", method="GET")["events"])
        before = list(db.iterdump())
        result = client.get(
            "/api/" + path, headers={"Authorization": "Bearer " + team["owner"]}
        )
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["decision"] == initial
        assert result.json()["status"] == (
            "rejected"
            if action == "reject"
            else {"knowledge": "retired", "experiment": "reverted", "task": "queued"}[
                kind
            ]
        )
        assert (
            post(f"runs/{second}/proposal-status/{other}", method="GET")["decision"][
                "actor"
            ]
            == "owner"
        )
        post(f"runs/{second}/proposal-status/{entry}", method="GET", status=404)
        for role in ("viewer", "member", "coordinator", "worker"):
            post(path, role, 403, method="GET")
        assert before == list(db.iterdump())


@pytest.mark.parametrize(
    "damage",
    [
        "delete from audit where detail=?",
        "update audit set actor='system' where detail=?",
        "update audit set at='invalid' where detail=?",
        "update audit set event='改进提案 · queued' where detail=?",
        "insert into audit select at,actor,'改进提案 · rejected',detail from audit where detail=? limit 1",
    ],
)
def test_missing_or_inconsistent_decisions_are_not_inferred_from_reviewer(
    api, tmp_path, damage
):
    post, _, _ = api
    run = complete(post)["run"]
    entry = propose(post, run, "knowledge")
    post("evolution/resolve", id=entry, action="approve", verified=True)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(damage, (entry,))
        db.commit()
        before = list(db.iterdump())
        result = post(f"runs/{run}/proposal-status/{entry}", method="GET")
        assert result["status"] == "active" and result["decision"] is None
        assert before == list(db.iterdump())


def test_expiry_does_not_turn_system_into_the_approver(api, tmp_path):
    post, _, _ = api
    source = complete(post)["run"]
    entry = propose(post, source, "knowledge")
    post("evolution/resolve", id=entry, action="approve", verified=True)
    path = f"runs/{source}/proposal-status/{entry}"
    original = post(path, method="GET")["decision"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update proposals set updated='2000-01-01' where id=?", (entry,))
    due = post(path, method="GET")
    assert due["review_due"] and due["decision"] == original
    complete(post)
    expired = post(path, method="GET")
    assert expired["status"] == "stale"
    assert expired["decision"] == original and original["actor"] == "owner"
