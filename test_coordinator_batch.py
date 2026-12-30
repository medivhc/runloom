"""The eight suggestions per cycle should not be spent replaying the same lesson."""

import json
from urllib.error import HTTPError

import pytest

import coordinator
import evolution
from test_access import api
from test_evolution import complete
from test_review_signals import add, inbox, q, review


def lesson(q, run, text, index, project="core"):
    stage = review("PASS", "LESSON: " + text)
    stage.update(phase="develop", at=f"2026-01-01T00:01:{index:02d}Z")
    add(q, run, stage, project=project)


def propose(q, run, summary, scope):
    return evolution.propose(
        q,
        "member",
        dict(
            kind="knowledge",
            run=run,
            n=1,
            summary=summary,
            scope=scope,
        ),
    )


def cycle(q):
    sent = []

    def call(op, body=None):
        if op == "agent/inbox":
            return evolution.handle(q, "coordinator", op, body or {}, [])
        if op == "agent/report":
            return
        assert op == "evolution/propose"
        sent.append(body)
        return evolution.propose(q, "coordinator", body)

    coordinator.cycle(call)
    return sent


@pytest.mark.parametrize("status", ["pending", "active"])
@pytest.mark.parametrize("scope", ["*", "login"])
def test_ninth_lesson_survives_eight_replays(api, status, scope):
    post, _, _ = api
    original = complete(post)["run"]
    entry = post(
        "evolution/propose",
        "member",
        kind="knowledge",
        run=original,
        n=1,
        summary="已记录",
        scope=scope,
    )
    if status == "active":
        post("evolution/resolve", id=entry, action="approve", verified=True)

    def record(text):
        def submit(path, actor="owner", **body):
            if path == "result" and body["model"] == "develop":
                body["report"] = "LESSON: " + text
            return post(path, actor, **body)

        return complete(submit)["run"]

    unique = record("第九条经验")
    for _ in range(8):
        record(" 已记录 ")
    sent = []

    def call(op, body=None):
        if op == "evolution/propose":
            sent.append(body["run"])
        return post(op, "coordinator", **(body or {}))

    coordinator.cycle(call)
    assert sent == [unique]
    coordinator.cycle(call)
    assert sent == [unique]
    proposals = post("state")["evolution"]["proposals"]
    assert len(proposals) == 2
    old = next(p for p in proposals if p["id"] == entry)
    assert (old["scope"], old["status"]) == (scope, status)
    assert not post("queue")


def test_batch_dedup_keeps_latest_source_per_project_and_eight_write_limit(q):
    for i in range(9):
        lesson(q, f"older{i}", f"其他经验 {i}", i)
    lesson(q, "other", "重复", 9, "other")
    for i in range(10):
        lesson(q, f"same{i}", "重复", 10 + i)
    assert [item["run"] for item in cycle(q)] == [
        "same9",
        "other",
        "older8",
        "older7",
        "older6",
        "older5",
        "older4",
        "older3",
    ]
    assert [item["run"] for item in cycle(q)] == ["older2", "older1", "older0"]
    assert cycle(q) == []


def test_repeated_lesson_does_not_hide_another_lesson_from_the_same_run(q):
    add(
        q,
        "multi",
        review("PASS", "LESSON: 新的记录"),
        review("PASS", "LESSON: 重复") | dict(at="2026-01-01T00:02:00Z"),
        project="core",
    )
    lesson(q, "original", "重复", 0)
    propose(q, "original", "重复", "*")
    sent = cycle(q)
    assert [(item["run"], item["n"]) for item in sent] == [("multi", 1)]


def test_generated_knowledge_does_not_block_followup_or_trial(q):
    add(q, "older", review("FAIL", "复现失败"))
    add(q, "recent", review("FAIL", "复现失败") | dict(at="2026-01-01T00:02:00Z"))
    original = next(
        x for x in coordinator.suggestions(inbox(q)) if x["kind"] == "knowledge"
    )
    propose(q, "older", original["summary"], "*")
    assert [item["kind"] for item in cycle(q)] == ["task", "experiment"]


def test_inbox_hides_summary_and_released_scope_can_be_proposed_again(q):
    lesson(q, "source", "来自执行记录", 0)
    entry = propose(q, "source", "人工整理的摘要", "login")
    data = evolution.handle(
        q, "coordinator", "agent/inbox", {"proposal_window": True}, []
    )
    assert "人工整理的摘要" not in json.dumps(data, ensure_ascii=False)
    assert "summary_sha256" not in inbox(q)["proposals"][0]
    evolution.resolve(q, "owner", dict(id=entry, action="reject"))
    lesson(q, "later", "人工整理的摘要", 1)
    assert [it["run"] for it in cycle(q)] == ["later"]


def test_older_inbox_without_new_fields_still_deduplicates_within_batch():
    events = [
        dict(
            run=r,
            n=1,
            signal="LESSON",
            phase="review",
            lesson="检查边界",
            project="core",
        )
        for r in ("newest", "oldest")
    ]
    refs = [
        dict(
            source="other", kind="knowledge", project="core", status="active", rule=None
        )
    ]
    ideas = coordinator.suggestions(dict(captures=events, proposals=refs))
    assert [item["run"] for item in ideas] == ["newest"]


def reserve(q, n, kind="knowledge"):
    return evolution.propose(
        q,
        "member",
        dict(
            run="core-0",
            n=1,
            kind=kind,
            summary=f"已有提案 {n}",
            **({"rule": "trace"} if kind == "experiment" else {}),
        ),
    )


def tick(q, *, reject=False, legacy=False):
    sent = []

    def call(op, body=None):
        if op == "agent/inbox":
            data = evolution.handle(q, "coordinator", op, body or {}, [])
            if legacy:
                data.pop("pending_proposal_limit", None)
            return data
        if op == "agent/report":
            return "reported"
        assert op == "evolution/propose" and "project" not in body
        sent.append(body["run"])
        if reject:
            raise HTTPError(op, 409, "concurrent change", {}, None)
        return evolution.propose(q, "coordinator", body)

    assert coordinator.cycle(call) == "reported"
    return sent


def test_last_slot_is_shared_by_all_kinds_and_counted_once(q, monkeypatch):
    monkeypatch.setattr(evolution, "LIMIT", 4)
    lesson(q, "core-0", "seed", 0)
    for i, kind in enumerate(("knowledge", "task", "experiment")):
        reserve(q, i, kind)

    lesson(q, "other-1", "other", 1, "other")
    for i in range(2, 6):
        lesson(q, f"core-{i}", f"new {i}", i)
    assert tick(q) == ["core-5", "other-1"]
    assert tick(q) == []


@pytest.mark.parametrize("legacy", [True, False])
def test_rejected_attempts_still_count_toward_global_bound(q, legacy):
    for n in range(12):
        lesson(q, f"core-{n}", f"new {n}", n)
    assert tick(q, reject=True, legacy=legacy) == [
        f"core-{n}" for n in range(11, 3, -1)
    ]


def test_concurrent_change_does_not_spend_the_rest_of_the_batch(q, monkeypatch):
    monkeypatch.setattr(evolution, "LIMIT", 1)
    lesson(q, "other-1", "other", 1, "other")
    for n in range(2, 11):
        lesson(q, f"core-{n}", f"new {n}", n)
    assert tick(q, reject=True) == ["core-10", "other-1"]
    assert not q("select 1 from proposals").fetchone()
