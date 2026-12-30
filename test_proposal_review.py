"""Owner review stays bound to the pending proposal and its original report."""

import sqlite3

import pytest

from test_access import api
from test_evolution import complete


@pytest.fixture
def pending(api):
    post, _, _ = api
    run = complete(post, bad=True)["run"]
    entry = post(
        "evolution/propose",
        "member",
        kind="task",
        run=run,
        n=3,
        summary="核对未执行项并安排补测",
    )
    return post, run, entry, f"runs/{run}/proposals/{entry}?review=1"


def test_review_is_owner_only_and_still_requires_confirmation(pending):
    post, run, entry, path = pending
    post("viewer-access", allow=True)
    for role in ("member", "coordinator", "worker", "viewer"):
        post(path, role, 403, method="GET")
    doc = post(path, method="GET")
    assert doc["report"] == "NOT_RUN" and doc["n"] == 3
    assert doc["review"]["source"] == run
    body = dict(id=entry, action="approve", review=doc["review"])
    post("evolution/resolve", status=422, verified=False, **body)
    post("evolution/resolve", "member", 403, verified=True, **body)
    assert not post("queue")
    post("evolution/resolve", verified=True, **body)
    post(path, status=409, method="GET")
    post("evolution/resolve", status=409, verified=True, **body)
    assert len(post("queue")) == 1


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("change", ["citation", "summary"])
def test_a_valid_replacement_does_not_inherit_an_old_decision(
    pending, tmp_path, action, change
):
    post, run, entry, path = pending
    old = post(path, method="GET")["review"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        if change == "citation":
            db.execute(
                """update proposals set proof=(select n||':'||phase||':'||digest
                   from captures where run=? and n=4) where id=?""",
                (run, entry),
            )
        else:
            db.execute(
                "update proposals set summary='更新后的任务范围' where id=?", (entry,)
            )
    new = post(path, method="GET")
    assert old != new["review"]
    if change == "citation":
        assert new["n"] == 4 and new["phase"] == "evidence"
    body = dict(id=entry, action=action, verified=action == "approve")
    post("evolution/resolve", status=409, review=old, **body)
    assert not post("queue")
    assert post(path, method="GET")["review"] == new["review"]
    post("evolution/resolve", review=new["review"], **body)
    assert len(post("queue")) == int(action == "approve")


@pytest.mark.parametrize(
    "damage",
    [
        "update runs set history=json_set(history,'$[2].report','altered') where id=?",
        "update runs set history='[]' where id=?",
        "delete from captures where run=? and n=3",
        "update proposals set proof=null where source=?",
    ],
)
def test_damage_before_read_or_after_check_never_enqueues(pending, tmp_path, damage):
    post, run, entry, path = pending
    old = post(path, method="GET")["review"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(damage, (run,))
    expected = 404 if "captures" in damage or "proof" in damage else 409
    assert set(post(path.split("?")[0], status=expected, method="GET")) == {"detail"}
    unavailable = post(path, method="GET")
    assert set(unavailable) == {"review", "unavailable"}
    assert unavailable["review"]["id"] == entry
    post(
        "evolution/resolve",
        status=409,
        id=entry,
        action="approve",
        verified=True,
        review=old,
    )
    assert not post("queue")
    assert post("state")["evolution"]["proposals"][0]["status"] == "pending"

    fresh = unavailable["review"]
    post(
        "evolution/resolve",
        status=409,
        id=entry,
        action="approve",
        verified=True,
        review=fresh,
    )
    post(
        "evolution/resolve",
        "member",
        403,
        id=entry,
        action="reject",
        review=fresh,
        reject_unavailable=True,
    )
    post(
        "evolution/resolve",
        id=entry,
        action="reject",
        review=fresh,
        reject_unavailable=True,
    )
    row = post("state")["evolution"]["proposals"][0]
    assert row["status"] == "rejected" and "无法核实" in row["reason"]
    assert not post("queue")


def test_evidence_repaired_after_read_requires_fresh_decision(pending, tmp_path):
    post, run, entry, path = pending
    with sqlite3.connect(tmp_path / "state.db") as db:
        history = db.execute("select history from runs where id=?", (run,)).fetchone()[
            0
        ]
        db.execute("update runs set history='[]' where id=?", (run,))
    doc = post(path, method="GET")
    assert "unavailable" in doc
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update runs set history=? where id=?", (history, run))
    post(
        "evolution/resolve",
        status=409,
        action="reject",
        id=entry,
        review=doc["review"],
        reject_unavailable=True,
    )
    assert post(path, method="GET")["report"] == "NOT_RUN"
    assert not post("queue")


def test_owner_rejection_of_missing_evidence_releases_exactly_one_slot(pending, tmp_path):
    from evolution import LIMIT

    post, run, entry, path = pending

    def add(number, status=200):
        return post(
            "evolution/propose", "coordinator", status, kind="task", run=run,
            n=4, summary=f"核查后续独立测试记录 {number}",
        )

    for number in range(1, LIMIT):
        add(number)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("delete from captures where run=? and n=3", (run,))
    doc = post(path, method="GET")
    assert "unavailable" in doc
    assert "达到上限" in add(LIMIT, 409)["detail"]
    post(
        "evolution/resolve", id=entry, action="reject",
        review=doc["review"], reject_unavailable=True,
    )
    assert add(LIMIT) != entry
    assert "达到上限" in add(LIMIT + 1, 409)["detail"]
    assert not post("queue")
