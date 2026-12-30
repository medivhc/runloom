"""Proposal selection must not change the evidence used for incident reporting."""

import json

import pytest
from fastapi import HTTPException

import coordinator
import evolution
from test_review_signals import add, escalations, inbox, q, review


def event(q, project, run, second, *, failed=False):
    stage = (
        review("FAIL", "检查失败") if failed else review("PASS", f"LESSON: 复核 {run}")
    )
    stage.update(phase="develop", at=f"2026-01-01T00:00:{second:02d}Z")
    add(q, run, stage, project=project)


def fill(q, project="busy"):
    source = project + "-seed"
    event(q, project, source, 0)
    return [
        evolution.propose(
            q, "member", dict(kind="task", run=source, n=1, summary=f"待核查 {i}")
        )
        for i in range(evolution.LIMIT)
    ]


def window(q):
    return evolution.handle(
        q, "coordinator", "agent/inbox", {"proposal_window": True}, []
    )


def routine(q, count):
    for i in range(count):
        stage = review("PASS", "ok") | dict(phase="evidence", at="2026-01-02T00:00:00Z")
        add(q, f"recent{i}", stage, project="busy")


def tick(q):
    views, written = [], []

    def call(path, body=None):
        data = evolution.handle(q, "coordinator", path, body or {}, [])
        if path == "agent/inbox":
            views.append(data["captures"])
        if path == "evolution/propose":
            written.append(body)
        return data

    coordinator.cycle(call)
    return views, written


def test_cycle_reaches_an_older_lesson_and_returns_to_reopened_project(q):
    entries = fill(q)
    event(q, "quiet", "useful", 1)
    for i in range(300):
        event(q, "busy", f"busy-{i}", 2)
    assert len(inbox(q)["captures"]) == 300
    assert {e["project"] for e in inbox(q)["captures"]} == {"busy"}
    assert [(x["run"], x["n"]) for x in tick(q)[1]] == [("useful", 1)]
    assert tick(q)[1] == []
    assert (
        q(
            "select count(*) from proposals where project='quiet' and status='pending'"
        ).fetchone()[0]
        == 1
    )
    assert not q("select 1 from tasks where status='queued'").fetchone()
    evolution.resolve(q, "owner", {"id": entries[0], "action": "reject"})
    assert [e["run"] for e in window(q)["captures"]] == [
        e["run"] for e in inbox(q)["captures"]
    ]


def test_historical_failures_cannot_create_a_trial_or_displace_alerts(q):
    fill(q)
    for i in range(3):
        event(q, "quiet", f"old-{i}", 1, failed=True)
    for i in range(300):
        event(q, "busy", f"recent-{i}", 2, failed=True)
    event(q, "quiet", "recent-quiet", 3, failed=True)
    baseline = inbox(q)["captures"]
    panel = evolution.signals(q, panel=True)
    alerts = escalations(q)
    assert [(a["project"], a["count"]) for a in alerts] == [("busy", 299)]
    data = window(q)
    assert [e["project"] for e in data["captures"]] == ["quiet"] * 4
    assert not [i for i in coordinator.suggestions(data) if i["kind"] == "experiment"]
    assert inbox(q)["captures"] == baseline
    assert len(panel) == 80 and evolution.signals(q, panel=True) == panel
    assert escalations(q) == alerts
    event(q, "quiet", "second-quiet", 4, failed=True)
    (trial,) = [
        i for i in coordinator.suggestions(window(q)) if i["kind"] == "experiment"
    ]
    assert trial["summary"].startswith("2 个运行") and trial["run"] == "second-quiet"


def test_bounded_read_keeps_citation_order_and_filters_invalid_history(q):
    fill(q)
    for i in range(310):
        event(q, "quiet", f"lesson-{i}", 1)
    for i in range(300):
        event(q, "busy", f"busy-{i}", 2)
    event(q, "quiet", "broken", 3)
    q("update runs set history='[]' where id='broken'")
    q("pragma query_only=on")
    data = window(q)
    events = data["captures"]
    assert len(events) == 300
    assert events == window(q)["captures"]
    assert {e["project"] for e in events} == {"quiet"}
    assert events[0]["invalid_report"] and "lesson" not in events[0]
    assert "private raw detail" not in json.dumps(events)
    assert all(
        not {"report", "history", "digest", "title", "rowid"} & e.keys() for e in events
    )
    ideas = list(coordinator.suggestions(data))
    assert all(i["run"] != "broken" for i in ideas)
    assert [i["run"] for i in ideas] == [e["run"] for e in events[1:]]


def test_all_projects_full_and_access_control(q):
    fill(q)
    fill(q, "other")
    assert not window(q)["captures"]
    assert len(inbox(q)["captures"]) == 2
    with pytest.raises(HTTPException) as exc:
        evolution.handle(q, "member", "agent/inbox", {"proposal_window": True}, [])
    assert exc.value.status_code == 403


def test_fallback_only_once_with_original_proof_and_no_new_trials(q):
    for i in range(3):
        event(q, "quiet", f"failure-{i}", i, failed=True)
    routine(q, 300)
    views, written = tick(q)
    assert [len(view) for view in views] == [300, 3]
    assert all(x["backfilled"] and x["project"] == "quiet" for x in views[1])
    assert {item["kind"] for item in written} == {"knowledge", "task"}
    assert all(item["run"] == "failure-2" and item["n"] == 1 for item in written)
    assert tick(q)[1] == []


def test_fallback_is_bounded_and_does_not_replay_first_page(q):
    for i in range(310):
        event(q, "other", f"quiet-{i}", 1)
    routine(q, 301)
    views, written = tick(q)
    assert [len(view) for view in views] == [300, 300]
    assert all(e["project"] == "other" for e in views[1])
    assert len(written) == 8
    assert not q("select 1 from tasks where status='queued'").fetchone()


@pytest.mark.parametrize("count, actionable", [(299, False), (300, True)])
def test_partial_or_actionable_first_page_needs_no_second_read(q, count, actionable):
    routine(q, count)
    if actionable:
        event(q, "busy", "available", 2)
        q("update captures set at='2026-01-03T00:00:00Z' where run='available'")
    views, written = tick(q)
    assert len(views) == 1 and len(written) == int(actionable)


@pytest.mark.parametrize("project", ["busy", "quiet"])
def test_known_lesson_cannot_hide_older_evidence_even_in_same_project(q, project):
    event(q, project, "original", 0)
    proposal = evolution.propose(
        q,
        "member",
        dict(kind="knowledge", run="original", n=1, summary="已知步骤", scope="Login"),
    )
    add(
        q,
        "useful",
        review("PASS", "ok"),
        review("PASS", "LESSON: 新步骤"),
        project="quiet",
    )
    routine(q, 299)
    add(
        q,
        "duplicate",
        review("PASS", "LESSON: 已知步骤") | dict(at="2026-01-03T00:00:00Z"),
        project=project,
    )
    views, sent = tick(q)
    assert [len(page) for page in views] == [300, 2]
    assert [(p["run"], p["n"]) for p in sent] == [("useful", 2)]
    proof = q("select proof from proposals where source='useful'").fetchone()[0]
    assert (
        proof
        == "2:review:"
        + q("select digest from captures where run='useful' and n=2").fetchone()[0]
    )
    assert (
        q("select scope from proposals where id=?", (proposal,)).fetchone()[0]
        == "Login"
    )
    assert not tick(q)[1]


@pytest.mark.parametrize("duplicate", [False, True])
def test_quiet_project_shares_second_page_of_known_lessons(q, duplicate):
    event(q, "busy", "seed", 0)
    evolution.propose(
        q, "member", dict(run="seed", n=1, kind="knowledge", summary="已知步骤")
    )
    event(q, "quiet", "useful", 1)
    for i in range(605):
        add(
            q,
            f"duplicate-{i}",
            review("PASS", "LESSON: 已知步骤") | dict(at="2026-01-02T00:00:00Z"),
            project="busy",
        )
    if duplicate:
        event(q, "quiet", "quiet-seed", 0)
        evolution.propose(
            q,
            "member",
            dict(run="quiet-seed", n=1, kind="knowledge", summary="已知步骤"),
        )
        latest = review("PASS", "LESSON: 已知步骤")
    else:
        latest = review("PASS", "ok") | dict(phase="evidence")
    add(q, "quiet-recent", latest | dict(at="2026-01-03T00:00:00Z"), project="quiet")
    views, sent = tick(q)
    assert [len(page) for page in views] == [300, 300]
    assert not {e["run"] for e in views[0]} & {e["run"] for e in views[1]}
    assert [p["run"] for p in sent] == ["useful"]
    assert not tick(q)[1]


def test_mixed_report_suppresses_older_lesson_on_backfill(q):
    add(
        q,
        "mixed",
        review("PASS", "LESSON: raw older lesson")
        | {"at": "2026-01-01T00:00:01Z"},
        review() | {"at": "2026-01-03T00:00:00Z"},
        project="busy",
    )
    add(
        q,
        "seed",
        review("PASS", "ok")
        | {"phase": "evidence", "at": "2025-12-31T00:00:00Z"},
        project="busy",
    )
    generated = list(coordinator.suggestions(inbox(q)))
    knowledge = next(x for x in generated if x["kind"] == "knowledge")
    task = next(x for x in generated if x["kind"] == "task")
    assert knowledge["run"] == "mixed" and knowledge["n"] == 2
    original = evolution.propose(q, "member", dict(knowledge, run="seed", n=1))
    evolution.propose(q, "member", task)
    event(q, "quiet", "useful", 1)
    routine(q, 299)
    first = window(q)
    assert len(first["captures"]) == 300 and first["can_backfill"]
    assert not list(coordinator.proposal_batch(first))

    views, written = tick(q)
    assert len(views) == 2
    (mixed,) = [e for e in views[1] if e["run"] == "mixed" and e["n"] == 1]
    assert "lesson" not in mixed
    assert [(i["run"], i["n"], i["kind"]) for i in written] == [
        ("useful", 1, "knowledge")
    ]
    assert q("select proof from proposals where id=?", (original,)).fetchone()[0] == (
        "1:evidence:" + q("select digest from captures where run='seed'").fetchone()[0]
    )
    assert not tick(q)[1]


@pytest.mark.parametrize(
    "damage", [None, "missing", "wrong-digest", "wrong-phase", "wrong-number", "foreign-run"]
)
def test_automatic_lesson_checks_mixed_evidence_outside_both_pages(q, damage):
    add(
        q,
        "mixed",
        review() | {"at": "2025-12-31T00:00:00Z"},
        review("PASS", "LESSON: candidate lesson")
        | {"at": "2026-01-03T00:00:00Z"},
        project="busy",
    )
    routine(q, 299)
    for i in range(301):
        event(q, "other", f"older-{i}", 1)
    if damage == "missing":
        q("delete from captures where run='mixed' and n=1")
    elif damage == "wrong-digest":
        q("update captures set digest='wrong' where run='mixed' and n=1")
    elif damage == "wrong-phase":
        q("update captures set phase='develop' where run='mixed' and n=1")
    elif damage == "wrong-number":
        q("update captures set n=999 where run='mixed' and n=1")
    elif damage == "foreign-run":
        q("delete from captures where run='mixed' and n=1")
        add(
            q, "foreign", review() | {"at": "2025-12-31T00:00:00Z"},
            project="busy",
        )
    q("pragma query_only=on")
    ordinary = inbox(q)
    automatic = window(q)
    backfill = evolution.handle(
        q, "coordinator", "agent/inbox",
        {"proposal_window": True, "backfill": True}, [],
    )
    assert len(automatic["captures"]) == len(backfill["captures"]) == 300
    assert not any(e["run"] == "mixed" and e["n"] == 1 for e in backfill["captures"])
    raw = ordinary["captures"][0]
    assert raw["run"] == "mixed" and "lesson" in raw  # old wire contract
    first = automatic["captures"][0]
    assert first["run"] == "mixed" and first["n"] == 2
    assert ("lesson" in first) == (damage is not None)
    assert not {"history", "digest", "report"} & first.keys()
    assert inbox(q) == ordinary
    ideas = list(coordinator.proposal_batch(automatic))
    assert bool(ideas) == (damage is not None)
    if ideas:
        assert [(i["run"], i["n"], i["kind"]) for i in ideas] == [
            ("mixed", 2, "knowledge")
        ]


def test_backfill_rotates_projects_and_keeps_each_projects_newest_first(q):
    fill(q, "full")
    for i in range(3):
        for project, offset in (("busy", 10), ("quiet", 0), ("full", 20)):
            event(q, project, f"{project}-{i}", offset + i)
    routine(q, 300)
    pages, sent = tick(q)
    expected = ["busy-2", "quiet-2", "busy-1", "quiet-1", "busy-0", "quiet-0"]
    assert [e["run"] for e in pages[1]] == expected
    assert [idea["run"] for idea in sent] == expected
    assert all(e["backfilled"] for e in pages[1])
    assert not tick(q)[1]
