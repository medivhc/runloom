"""Run review diagnostics against an isolated in-memory ledger only."""

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

import coordinator
import diagnostics
import evolution


@pytest.fixture
def q():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        create table tasks(id primary key, run, project, grade, title, status, created);
        create table runs(id primary key, task, history, phase, started);
        create table projects(name, paused);
        create table decisions(id, run, created, choice, target);
        create table resolution_times(id, at);
        create table audit(at, actor, event, item);
    """)
    evolution.init(db.execute)
    try:
        yield db.execute
    finally:
        db.close()


def review(verdict="CHANGES_REQUESTED", text="NOT_RUN\nTRIAGE: open=1", **fields):
    return dict(
        phase="review",
        verdict=verdict,
        model="reviewer",
        started="2026-01-01T00:00:00Z",
        at="2026-01-01T00:01:00Z",
        report="private raw detail\n" + text,
        **fields,
    )


def add(q, run, *stages, project="p"):
    task = "task-" + run
    q(
        "insert into tasks values(?, ?, ?, 'S', 'R123 test', 'done', '')",
        (task, run, project),
    )
    q("insert into runs values(?, ?, ?, 'done', '')", (run, task, json.dumps(stages)))
    for n, stage in enumerate(stages, 1):
        evolution.capture(q, run, n, stage)


def inbox(q):
    return evolution.handle(q, "coordinator", "agent/inbox", {}, [])


def escalations(q):
    return evolution.handle(q, "coordinator", "agent/report", {}, [])["escalations"]


@pytest.mark.parametrize(
    "stage,labels,opened",
    [
        (review(), ["CHANGES_REQUESTED", "NOT_RUN"], 1),
        (
            review("APPROVED_WITH_NOTES", "## TRIAGE：\n开放项：2\nNOT_RUN"),
            ["TRIAGE", "NOT_RUN"],
            2,
        ),
        (review("PASS", "TRIAGE: open=0\nNOT_RUN"), ["NOT_RUN"], 0),
        (review("PASS", "TRIAGE: open=3"), ["TRIAGE"], 3),
        (review(text="TRIAGE: open=0"), ["CHANGES_REQUESTED"], 0),
        (review("PASS", "TRIAGE: open=1\nTRIAGE: open=2\nNOT_RUN"), ["NOT_RUN"], None),
    ],
)
def test_projection_keeps_capture_and_history_private(q, stage, labels, opened):
    add(q, "r", stage)
    stored = tuple(q("select * from captures").fetchone())
    q("pragma query_only=on")
    panel = evolution.overview(q)["captures"]
    events = inbox(q)["captures"]
    for stream in (panel, events):
        assert len(stream) == 1
        item = stream[0]
        assert item["signal"] == stored[3] == evolution.signal(stage)
        assert item["signals"] == labels
        assert item["triage_open"] == opened
        assert not {"report", "history", "session", "title", "digest"} & item.keys()
        assert "private raw detail" not in json.dumps(stream)
    assert not {"subject", "grade", "lesson"} & panel[0].keys()
    assert evolution.sample(q, "p") == [
        {"run": "r", "bad": "NOT_RUN" in labels, "dropped": False}
    ]
    assert tuple(q("select * from captures").fetchone()) == stored


def test_repeat_thresholds_count_runs_and_keep_original_trial_rule(q):
    add(q, "one", review(), review())
    add(q, "foreign", review(), project="other")
    assert not any(x["repeated"] for x in diagnostics.report(q))
    assert not escalations(q)
    assert not any(x["kind"] == "experiment" for x in coordinator.suggestions(inbox(q)))
    add(q, "two", review())
    project = next(x for x in diagnostics.report(q) if x["project"] == "p")
    assert (project["runs"], project["stages"], project["not_run"]) == (2, 3, 3)
    assert {x["signal"]: x["runs"] for x in project["repeated"]} == {
        "CHANGES_REQUESTED": ["one", "two"],
        "NOT_RUN": ["one", "two"],
    }
    assert not escalations(q)
    experiments = [
        x for x in coordinator.suggestions(inbox(q)) if x["kind"] == "experiment"
    ]
    assert [e["rule"] for e in experiments] == ["trace"]
    add(q, "three", review())
    assert sorted((x["project"], x["signal"], x["count"]) for x in escalations(q)) == [
        ("p", "CHANGES_REQUESTED", 3),
        ("p", "NOT_RUN", 3),
    ]


@pytest.mark.parametrize("verdict", ["CHANGES_REQUESTED", "APPROVED"])
def test_joint_proposals_use_the_review_and_do_not_replay(q, verdict):
    add(q, "r", review(verdict, "TRIAGE: open=1\nNOT_RUN\nLESSON: private raw detail"))
    data = inbox(q)
    assert "private raw detail" not in json.dumps(data)
    ideas = list(coordinator.suggestions(data))
    assert sorted(i["kind"] for i in ideas) == ["knowledge", "task"]
    for idea in ideas:
        assert (idea["run"], idea["n"]) == ("r", 1)
        assert "评审" in idea["summary"] and "补测" in idea["summary"]
        assert "private raw detail" not in idea["summary"]
        evolution.propose(q, "coordinator", idea)
    assert not list(coordinator.suggestions(inbox(q)))
    assert q("select count(*) from proposals").fetchone()[0] == 2


@pytest.mark.parametrize(
    "history",
    ["not-json", "[]", "[null]", "[{}]", json.dumps([review(text="changed")])],
)
def test_unverifiable_reports_do_not_trigger_proposals(q, history):
    add(q, "r", review())
    q("update runs set history=?", (history,))
    data = inbox(q)
    item = data["captures"][0]
    assert item["invalid_report"] and item["signals"] == ["NOT_RUN"]
    assert not list(coordinator.suggestions(data))
    assert evolution.overview(q)["captures"][0]["invalid_report"]


def test_old_operator_payload_still_works():
    old = dict(project="p", phase="review", run="r", n=1, signal="NOT_RUN")
    ideas = list(coordinator.suggestions(dict(captures=[old], proposals=[])))
    assert sorted(x["kind"] for x in ideas) == ["knowledge", "task"]
    assert all("评审" not in x["summary"] for x in ideas)


def test_open_only_does_not_create_a_new_experiment_rule(q):
    for run in ("a", "b", "c"):
        add(q, run, review("PASS", "TRIAGE: open=2"))
    assert escalations(q) == [
        dict(project="p", phase="review", signal="TRIAGE", count=3)
    ]
    assert not any(x["kind"] == "experiment" for x in coordinator.suggestions(inbox(q)))
    assert not any(s["bad"] for s in evolution.sample(q, "p"))


def test_one_mixed_report_wins_over_retries_and_preserves_old_drafts(q):
    add(
        q,
        "r",
        review("PASS"),
        review(triage_open=1),
        review("PASS", "NOT_RUN\nTRIAGE: open=0"),
    )
    data = inbox(q)
    ideas = list(coordinator.suggestions(data))
    assert len(ideas) == 2 and all(x["n"] == 2 for x in ideas)
    for item in ideas:
        evolution.propose(q, "coordinator", {**item, "summary": "original"})
    assert not list(coordinator.suggestions(inbox(q)))
    assert {r[0] for r in q("select summary from proposals")} == {"original"}


@pytest.mark.skipif(
    not shutil.which("node"), reason="Node required for offline UI rendering"
)
def test_panel_renders_one_row_from_api_and_keeps_legacy_labels(q):
    add(q, "r", review())
    data = evolution.overview(q)
    script = """
    const fs = require("node:fs"), vm = require("node:vm");
    const state = {evolution: JSON.parse(fs.readFileSync(0, "utf8"))};
    const view = {state, page: 8, esc: String, phaseName: String, fmt: String,
                  panel: () => "", group: (_, lines) => lines.join("")};
    vm.runInNewContext(fs.readFileSync("static/evolution.js", "utf8"), view);
    console.log(view.evolutionView());
    console.log(view.captureLabel({signal: "BLOCKED"}));
    """
    out = subprocess.run(
        [shutil.which("node"), "-e", script],
        cwd=Path(__file__).parent,
        input=json.dumps(data),
        capture_output=True,
        check=True,
        text=True,
        timeout=10,
        env={},
    ).stdout
    assert out.count("CHANGES_REQUESTED · NOT_RUN · 开放项 1") == 1
    assert out.rstrip().endswith("BLOCKED")
    assert "private raw detail" not in out


def test_joint_review_takes_precedence_over_another_stages_lesson(q):
    add(
        q,
        "r",
        review(),
        review("PASS", "LESSON: later evidence") | {"phase": "evidence"},
    )
    ideas = list(coordinator.suggestions(inbox(q)))
    assert sorted((idea["kind"], idea["n"]) for idea in ideas) == [
        ("knowledge", 1),
        ("task", 1),
    ]
    assert all("补测" in idea["summary"] for idea in ideas)


def test_invalid_utf8_report_is_flagged_not_encoded(q):
    add(q, "r", review())
    q("update runs set history=?", (json.dumps([review(text="\ud800")]),))
    assert inbox(q)["captures"][0]["invalid_report"]
    assert evolution.overview(q)["captures"][0]["invalid_report"]
    assert not list(coordinator.suggestions(inbox(q)))


@pytest.mark.parametrize(
    "run,show_source",
    [("123456789012", False), ("a12345678901", True), ("12345678901a", True)],
)
def test_numeric_run_id_keeps_structured_proof_and_privacy_checks(q, run, show_source):
    assert evolution.clean(f"来源 {run}）") is show_source
    add(q, run, review())
    ideas = list(coordinator.suggestions(inbox(q)))
    assert sorted(x["kind"] for x in ideas) == ["knowledge", "task"]
    for idea in ideas:
        evolution.propose(q, "coordinator", idea)
        assert (run in idea["summary"]) == (show_source and idea["kind"] == "task")
    digest = q("select digest from captures where run=?", (run,)).fetchone()[0]
    assert [tuple(row) for row in q("select source,proof from proposals")] == [
        (run, f"1:review:{digest}"),
        (run, f"1:review:{digest}"),
    ]
    assert not list(coordinator.suggestions(inbox(q)))
    with pytest.raises(HTTPException) as rejected:
        evolution.propose(
            q, "coordinator", {**ideas[-1], "summary": "个人电话 12345678901"}
        )
    assert rejected.value.status_code == 422
    assert q("select count(*) from proposals").fetchone()[0] == 2
