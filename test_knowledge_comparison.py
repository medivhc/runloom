"""An owner can compare earlier approvals without leaving or resolving a review."""

import json
import sqlite3

import pytest

from test_access import api
from test_evolution import complete
from test_knowledge_impact import approve, propose, read

TEXT = "核对非零起始时间"


@pytest.fixture
def renewal(api, tmp_path):
    post, client, team = api
    original = complete(post, bad=True)["run"]
    old = propose(post, original, TEXT, "Login")
    approve(post, old)
    current = complete(post)["run"]
    ledger = tmp_path / "state.db"
    with sqlite3.connect(ledger) as db:
        db.execute("update proposals set updated='2000-01-01' where id=?", (old,))
    new = propose(post, current, TEXT, "*")
    assert new != old
    path = f"runs/{current}/proposals/{new}?review=1"
    return post, client, team, ledger, old, new, original, current, path


def test_compare_only_on_request_and_keep_current_decision_independent(renewal):
    post, client, team, ledger, old, new, original, current, path = renewal
    with sqlite3.connect(ledger) as db:
        before = list(db.iterdump())
        doc = post(path, method="GET")
        assert doc["report"] == "evidence" and "NOT_RUN" not in json.dumps(doc)
        (earlier,) = doc["previous"]
        assert (earlier["id"], earlier["source"], earlier["scope"]) == (
            old,
            original,
            "Login",
        )
        assert earlier["review_due"] and earlier["reviewed"]
        assert "previous" not in post(path.split("?")[0], method="GET")
        response = client.get(
            "/api/" + path + "&compare=" + old,
            headers={"Authorization": "Bearer " + team["owner"]},
        )
        assert (
            response.status_code == 200
            and "no-store" in response.headers["cache-control"]
        )
        result = response.json()
        assert result["review"] == doc["review"]
        assert result["previous"] == earlier
        proof = result["evidence"]
        assert proof["entry"] == old and proof["source"] == original
        assert proof["report"] == "NOT_RUN" and proof["n"] == 3
        assert before == list(db.iterdump())
    approve(post, new, status=409, review=doc["review"])
    approve(post, new, review=doc["review"], reviewed_corrections={old: 0})
    post(path + "&compare=" + old, status=409, method="GET")
    assert not post("queue")


def test_comparison_never_bypasses_owner_and_read_only_guards(renewal):
    post, _, _, _, old, _, _, _, path = renewal
    post("viewer-access", allow=True)
    url = path + "&compare=" + old
    for role in ("member", "viewer", "worker", "coordinator"):
        post(url, role, 403, method="GET")
    post(url, status=405)
    post(path.split("?")[0] + "?compare=" + old, status=422, method="GET")


@pytest.mark.parametrize("change", ["project", "summary", "status", "kind", "approval"])
def test_comparison_rechecks_eligibility_on_every_read(renewal, change):
    post, _, _, ledger, old, _, _, _, path = renewal
    assert post(path, method="GET")["previous"][0]["id"] == old
    with sqlite3.connect(ledger) as db:
        if change == "approval":
            db.execute("delete from knowledge_reviews where entry=?", (old,))
        else:
            value = dict(
                project="other", summary=TEXT + "补充", status="rejected", kind="task"
            )[change]
            db.execute(f"update proposals set {change}=? where id=?", (value, old))
    assert not post(path, method="GET").get("previous")
    error = post(path + "&compare=" + old, status=404, method="GET")
    assert set(error) == {"detail"} and "NOT_RUN" not in error["detail"]


@pytest.mark.parametrize("target", ["previous", "current"])
def test_changed_report_never_falls_back_to_another_attempt(renewal, target):
    post, _, _, ledger, old, _, original, current, path = renewal
    with sqlite3.connect(ledger) as db:
        db.execute(
            "update runs set history=json_set(history,'$[2].report','unaudited') where id=?",
            (original if target == "previous" else current,),
        )
    error = post(path + "&compare=" + old, status=409, method="GET")
    assert set(error) == {"detail"} and "unaudited" not in error["detail"]
    doc = post(path, method="GET")
    if target == "previous":
        assert doc["report"] == "evidence"
    else:
        assert set(doc) == {"review", "unavailable"}


def test_only_three_most_recent_approved_sources_can_be_expanded(api):
    post, _, _ = api
    old = []
    for _ in range(4):
        run = complete(post)["run"]
        key = propose(post, run, TEXT, "*")
        approve(post, key, review=read(post, run, key)["review"],
                reviewed_corrections={entry: 0 for entry in old[-3:]})
        post("evolution/resolve", id=key, action="revert")
        old.append(key)
    current = complete(post)["run"]
    new = propose(post, current, TEXT, "*")
    refs = read(post, current, new)["previous"]
    assert [r["id"] for r in refs] == old[1:][::-1]
    for key in (old[0], new, "missing"):
        post(
            f"runs/{current}/proposals/{new}?review=1&compare={key}",
            status=404,
            method="GET",
        )


def test_review_distinguishes_missing_feedback_from_no_assignment(renewal):
    post, _, _, ledger, old, _, _, current, path = renewal
    empty = dict(assigned=0, archived=0, used=0, unused=0, wrong=0, unrated=0)
    with sqlite3.connect(ledger) as db:
        assert post(path, method="GET")["previous_usage"] == {old: empty}
        db.execute("insert into injections values(?,?,null)", (current, old))
        db.commit()
        before = list(db.iterdump())
        report = post(path, method="GET")
        assert report["previous_usage"][old] == dict(empty, assigned=1, archived=1, unrated=1)
        assert before == list(db.iterdump())
    assert "previous_usage" not in post(path.split("?")[0], method="GET")


def test_reapproval_feedback_is_per_entry_and_refreshes_on_expansion(api, tmp_path):
    post, _, _ = api
    original = complete(post)["run"]
    old = propose(post, original, TEXT, "*")
    approve(post, old)
    used, unused, wrong, late = [complete(post)["run"] for _ in range(4)]
    for run, vote in ((used, "used"), (unused, "unused"), (wrong, "wrong")):
        post("evolution/feedback", "member", entry=old, run=run, feedback=vote)
    source = complete(post)["run"]
    second = propose(post, source, TEXT, "*")
    approve(post, second, review=read(post, source, second)["review"],
            reviewed_corrections={old: 1})
    current = complete(post)["run"]
    post("evolution/resolve", id=second, action="revert")
    new = propose(post, current, TEXT, "*")
    path = f"runs/{current}/proposals/{new}?review=1"
    doc = post(path, method="GET")
    counts = dict(assigned=4, archived=4, used=1, unused=1, wrong=1, unrated=1)
    assert doc["previous_usage"] == {
        old: counts,
        second: dict(assigned=1, archived=1, used=0, unused=0, wrong=0, unrated=1),
    }
    assert all(run not in json.dumps(doc) for run in (used, unused, wrong, late))
    post("evolution/feedback", "member", entry=old, run=late, feedback="wrong")
    with sqlite3.connect(tmp_path / "state.db") as db:
        before = list(db.iterdump())
        result = post(path + "&compare=" + old, method="GET")
        assert result["usage"] == dict(counts, wrong=2, unrated=0)
        assert result["previous"] == next(item for item in doc["previous"] if item["id"] == old)
        assert result["review"] == doc["review"]
        assert before == list(db.iterdump())


def test_history_ignores_injections_from_another_project(renewal):
    post, _, _, ledger, old, _, _, _, path = renewal
    with sqlite3.connect(ledger) as db:
        db.execute("insert into injections values('unrelated',?,'wrong')", (old,))
        db.execute("insert into tasks values('elsewhere','other','other','S',5,null,'done','2025','unrelated')")
    assert post(path, method="GET")["previous_usage"][old]["assigned"] == 0
