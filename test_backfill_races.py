"""Interleave a second actor at the exact boundary between two inbox snapshots."""

from http.client import IncompleteRead
from urllib.error import HTTPError, URLError

import pytest
from fastapi import HTTPException

import coordinator
import evolution
from test_proposal_window import event, routine
from test_review_signals import q
from test_spare_attempts import fresh


def run_cycle(q, between, sent, *, after=None):
    reads = []

    def call(path, body=None):
        body = body or {}
        if path == "agent/inbox":
            reads.append(body)
            if body.get("backfill"):
                between()
        if path == "evolution/propose":
            sent.append(body["run"])
        try:
            result = evolution.handle(q, "coordinator", path, body, [])
        except HTTPException as exc:
            raise HTTPError(path, exc.status_code, "conflict", {}, None) from exc
        if body.get("backfill") and after:
            after()
        return result

    coordinator.cycle(call)
    assert len(reads) == 2 and reads[1]["backfill"]
    assert len(sent) <= 8
    assert not q("select 1 from tasks where status='queued'").fetchone()


def pending(q, summary="占位"):
    return evolution.propose(
        q,
        "member",
        dict(kind="knowledge", run="recent0", n=1, summary=summary, scope="Login"),
    )


@pytest.mark.parametrize("approve", [False, True])
def test_new_scoped_knowledge_frees_an_attempt_for_older_work(q, approve):
    for i in range(8):
        event(q, "quiet", f"older-{i}", i)
    routine(q, 300)
    fresh(q, 0)

    def change():
        entry = pending(q, "复核 fresh-0")
        if approve:
            evolution.resolve(
                q, "owner", dict(action="approve", verified=True, id=entry)
            )

    sent = []
    run_cycle(q, change, sent)
    assert sent == [f"older-{i}" for i in reversed(range(8))]
    row = q("select scope,status,source from proposals where project='busy'").fetchone()
    assert tuple(row) == ("Login", "active" if approve else "pending", "recent0")


@pytest.mark.parametrize("release", [False, True])
def test_refresh_project_slots_before_reserving_first_page(q, monkeypatch, release):
    monkeypatch.setattr(evolution, "LIMIT", 2)
    event(q, "quiet", "older", 0)
    routine(q, 300)
    fresh(q, 0)
    fresh(q, 1)
    entry = pending(q)

    def change():
        if release:
            evolution.resolve(
                q, "owner", dict(action="approve", verified=True, id=entry)
            )
        else:
            pending(q, "另一个占位")

    sent = []
    run_cycle(q, change, sent)
    assert sent == (["fresh-1", "fresh-0", "older"] if release else ["older"])
    assert (
        q(
            "select count(*) from proposals where project='busy' and status='pending'"
        ).fetchone()[0]
        == 2
    )


def test_conflict_after_refresh_still_consumes_one_attempt(q):
    for i in range(8):
        event(q, "quiet", f"older-{i}", i)
    routine(q, 300)
    fresh(q, 0)
    sent = []
    run_cycle(q, lambda: None, sent, after=lambda: pending(q, "复核 fresh-0"))
    assert sent == ["fresh-0"] + [f"older-{i}" for i in range(7, 0, -1)]
    assert (
        q("select count(*) from proposals where author='coordinator'").fetchone()[0]
        == 7
    )


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("private"),
        URLError("private"),
        ConnectionResetError("private"),
        IncompleteRead(b"private", 10),
        HTTPError("inbox", 502, "private", {}, None),
    ],
)
def test_interrupted_backfill_keeps_only_first_page_and_redacts_error(
    q, failure, capsys
):
    event(q, "quiet", "older", 0)
    routine(q, 300)
    fresh(q, 0)
    sent = []

    def fail():
        raise failure

    run_cycle(q, fail, sent)
    assert sent == ["fresh-0"]
    log = capsys.readouterr().err
    assert "backfill unavailable" in log and "private" not in log


@pytest.mark.parametrize(
    "code, first", [(401, True), (403, True), (422, True), (503, False)]
)
def test_rejected_or_required_read_does_not_write(q, code, first):
    event(q, "quiet", "older", 0)
    routine(q, 300)
    if first:
        fresh(q, 0)

    def fail():
        raise HTTPError("inbox", code, "private", {}, None)

    sent = []
    with pytest.raises(HTTPError) as error:
        run_cycle(q, fail, sent)
    assert error.value.code == code and not sent


@pytest.mark.parametrize(
    "refs", [["run"], [["x", True]], [["x", 0]], [["x", 1]] * 301, None]
)
def test_seen_references_are_validated_and_coordinator_only(q, refs):
    body = dict(proposal_window=True, backfill=True, seen_captures=refs)
    for actor, status in [("member", 403), ("coordinator", 422)]:
        with pytest.raises(HTTPException) as error:
            evolution.handle(q, actor, "agent/inbox", body, [])
        assert error.value.status_code == status


def test_mixed_review_appended_between_reads_suppresses_first_lesson(q):
    import json
    from test_review_signals import review

    event(q, "quiet", "older", 0)
    routine(q, 300)
    fresh(q, 0)
    sent = []

    def append_review():
        stage = review() | {"at": "2026-01-04T00:00:00Z"}
        history = json.loads(
            q("select history from runs where id='fresh-0'").fetchone()[0]
        )
        q(
            "update runs set history=? where id='fresh-0'",
            (json.dumps([*history, stage]),),
        )
        evolution.capture(q, "fresh-0", 2, stage)

    run_cycle(q, append_review, sent)
    assert "older" in sent
    assert not q(
        "select 1 from proposals where source='fresh-0' and summary='复核 fresh-0'"
    ).fetchone()
    assert q(
        "select 1 from proposals where source='fresh-0' and proof like '2:review:%'"
    ).fetchone()
