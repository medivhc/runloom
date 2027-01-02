"""Actual review lifecycle, independent scoring, recovery and provider preservation."""
import copy
import json

import pytest

import go_review
import review_scorecard
from test_evolution import board  # noqa: F401
from test_submissions import prepare, claim, submit


def card():
    result = {"version": 1, "dimensions": {}}
    for name in review_scorecard.DIMENSIONS:
        result["dimensions"][name] = dict(score=3, basis="reviewed",
            evidence="verified source fixture", next="", metric=None)
    result["dimensions"]["performance"] = dict(score=1, basis="measured",
        evidence="fixture latency exceeds expected bound", next="measure hot path",
        metric=dict(value=150, unit="ms", source="fixture-test.json"))
    result["dimensions"]["evidence"] = dict(score=None, basis="not_run",
        evidence="no end-to-end result", next="run acceptance fixture", metric=None)
    return result


def review_job(board):
    submit(board, prepare(board), "dev")
    return claim(board, "review")


def test_review_scores_preserved_and_agent_gaps(board):
    job = review_job(board)
    data = card()
    submit(board, job, "peer", "CHANGES_REQUESTED", "TRIAGE: open=0",
           review_scores=data)
    history = board("runs/" + job["run"])["history"]
    assert history[-1]["review_scores"] == data
    assert history[-1]["verdict"] == "CHANGES_REQUESTED"
    gap = board("agent/inbox", "coordinator")["review_gaps"][0]
    assert gap["run"] == job["run"] and gap["n"] == 2
    assert gap["model"] == "peer" and gap["weak"] is False
    assert {x["dimension"] for x in gap["findings"]} == {"performance", "evidence"}
    assert gap["findings"][0]["next"] == "measure hot path"
    assert gap["findings"][0]["metric"]["value"] == 150
    assert gap["findings"][1]["score"] is None
    assert "review_scores" not in board("state", "viewer")["runs"][0]["history"][-1]
    claim(board, "fix")


@pytest.mark.parametrize("mutation", ["missing", "bool", "range", "unknown", "metric", "next"])
def test_invalid_scorecard_does_not_write_review(board, mutation):
    job = review_job(board)
    data = card()
    dim = data["dimensions"]
    if mutation == "missing":
        del dim["goal"]
    elif mutation == "bool":
        dim["goal"]["score"] = True
    elif mutation == "range":
        dim["goal"]["score"] = 5
    elif mutation == "unknown":
        dim["evidence"]["score"] = 0
    elif mutation == "metric":
        dim["performance"]["metric"] = None
    else:
        dim["performance"]["next"] = ""
    submit(board, job, "peer", report="TRIAGE: open=0", code=422, review_scores=data)
    assert len(board("runs/" + job["run"])["history"]) == 1
    submit(board, job, "peer", report="TRIAGE: open=0", review_scores=card())


def test_scorecard_not_a_gate_or_nonreview_input(board):
    job = prepare(board)
    submit(board, job, "dev", code=422, review_scores=card())
    submit(board, job, "dev")
    review = claim(board, "review")
    submit(board, review, "peer", report="TRIAGE: open=0")
    assert "review_scores" not in board("runs/" + review["run"])["history"][-1]
    assert board("agent/inbox", "coordinator")["review_gaps"] == []


def test_opencode_adapter_keeps_scorecard(monkeypatch):
    packet = dict(verdict="PASS", report="TRIAGE: open=0", review_scores=card())
    monkeypatch.setattr(go_review, "run", lambda *a: (json.dumps(packet), "fixture-session"))
    result, session = go_review.review("review", go_review.route, review_scorecard.prompt(), "fake")
    assert result == packet and session == "fixture-session"


def test_pure_schema_unknown_and_metric():
    data = card()
    assert review_scorecard.validate(data) == data
    bad = copy.deepcopy(data)
    bad["dimensions"]["performance"]["metric"]["value"] = float("nan")
    with pytest.raises(ValueError):
        review_scorecard.validate(bad)

def test_invalid_model_score_is_recorded_without_new_verdict_gate(board):
    job = review_job(board)
    submit(board, job, "peer", report="TRIAGE: open=0", review_score_status="invalid")
    h = board("runs/" + job["run"])["history"][-1]
    assert h["review_score_status"] == "invalid" and "review_scores" not in h
    assert board("agent/inbox", "coordinator")["review_gaps"] == []
    claim(board, "evidence")

def test_review_score_ui_escapes_and_distinguishes_unknown():
    from pathlib import Path
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("Node required")
    js = r"""
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const ctx=vm.createContext({$:()=>({addEventListener(){}}),
  esc:s=>String(s??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;")});
vm.runInContext(fs.readFileSync("static/runs.js","utf8"),ctx);
const html=ctx.reviewScorecard({phase:"review",weak:true,review_scores:{version:1,dimensions:{
performance:{score:1,basis:"measured",evidence:"<script>",next:"profile",metric:{value:150,unit:"ms",source:"fixture"}},
evidence:{score:null,basis:"not_run",evidence:"missing",next:"run fixture",metric:null}}}});
assert.match(html,/1\/4/);assert.match(html,/150 ms/);assert.match(html,/未验证/);
assert.match(html,/同模型弱评审/);assert.match(html,/&lt;script&gt;/);assert.doesNotMatch(html,/<script>/);
assert.match(ctx.reviewScorecard({phase:"review"}),/未提交/);
assert.match(ctx.reviewScorecard({phase:"review",review_score_status:"invalid"}),/未计分/);
assert.equal(ctx.reviewScorecard({phase:"develop"}),"");
"""
    subprocess.run(["node", "-e", js], cwd=Path(__file__).parent, check=True)
