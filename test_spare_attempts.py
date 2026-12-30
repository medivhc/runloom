"""Keep recent proposals first when the coordinator has a partial batch."""

from urllib.error import HTTPError

import pytest
import coordinator
import evolution
from test_proposal_window import event, routine, tick
from test_review_signals import add, q, review


def fresh(q, i):
    event(q, "busy", f"fresh-{i}", i)
    q(
        "update captures set at=? where run=?",
        (f"2026-01-03T00:00:{i:02d}Z", f"fresh-{i}"),
    )


@pytest.mark.parametrize("count", [1, 7, 8])
def test_only_use_spare_attempts_for_older_evidence(q, count):
    for i in range(10):
        event(q, "quiet", f"old-{i}", i)
    routine(q, 300)
    for i in range(count):
        fresh(q, i)
    pages, sent = tick(q)
    assert len(pages) == (1 if count == 8 else 2)
    assert [p["run"] for p in sent] == [
        f"fresh-{i}" for i in reversed(range(count))
    ] + [f"old-{9 - i}" for i in range(8 - count)]
    assert all(len(p) <= 300 for p in pages)
    assert not q("select 1 from tasks where status='queued'").fetchone()


def test_backfill_respects_first_page_summary_run_and_project_limit(q, monkeypatch):
    monkeypatch.setattr(evolution, "LIMIT", 2)
    event(q, "quiet", "useful", 1)
    event(q, "busy", "available", 3)
    event(q, "busy", "no-room", 2)
    add(q, "repeat", review("PASS", "LESSON: 复核 fresh-0"), project="busy")
    routine(q, 300)
    fresh(q, 0)
    pages, sent = tick(q)
    assert len(pages) == 2
    assert [p["run"] for p in sent] == ["fresh-0", "useful", "available"]
    assert tick(q)[1] == []


def test_first_page_conflicts_count_and_backfill_never_replans(q, monkeypatch):
    for i in range(10):
        event(q, "quiet", f"old-{i}", i)
    routine(q, 300)
    fresh(q, 0)
    calls = []
    monkeypatch.setattr(coordinator, "plan", lambda call, g: calls.append("plan"))

    def call(path, body=None):
        calls.append(path)
        if path == "evolution/propose":
            raise HTTPError(path, 409, "concurrent change", {}, None)
        data = evolution.handle(q, "coordinator", path, body or {}, [])
        if path == "agent/inbox":
            data["goals"] = [{}]
        return data

    coordinator.cycle(call)
    assert calls.count("plan") == 1
    assert calls.count("agent/inbox") == 2
    assert calls.count("evolution/propose") == 8
    assert calls[-1] == "agent/report"


@pytest.mark.parametrize("status, expected", [(503, True), (403, False)])
def test_temporary_backfill_outage_preserves_first_batch_but_not_auth_failure(
    q, status, expected
):
    event(q, "quiet", "earlier", 1)
    routine(q, 300)
    fresh(q, 0)
    sent = []

    def call(path, body=None):
        if path == "agent/inbox" and body.get("backfill"):
            raise HTTPError(path, status, "supplement unavailable", {}, None)
        if path == "evolution/propose":
            sent.append(body["run"])
        return evolution.handle(q, "coordinator", path, body or {}, [])

    if expected:
        assert coordinator.cycle(call)["suggested"] == 1
        assert sent == ["fresh-0"]
        assert [p["run"] for p in tick(q)[1]] == ["earlier"]
    else:
        with pytest.raises(HTTPError) as error:
            coordinator.cycle(call)
        assert error.value.code == status and not sent
