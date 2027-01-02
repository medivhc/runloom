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

def test_corrupt_score_history_is_not_used(board, tmp_path):
    import sqlite3
    review = review_job(board)
    submit(board, review, "peer", report="TRIAGE: open=0", review_scores=card())
    with sqlite3.connect(tmp_path / "state.db") as db:
        history = json.loads(db.execute("select history from runs where id=?", (review["run"],)).fetchone()[0])
        history[-1]["review_scores"]["dimensions"]["goal"]["score"] = 0
        history[-1]["review_scores"]["dimensions"]["goal"]["next"] = "fake"
        db.execute("update runs set history=? where id=?", (json.dumps(history), review["run"]))
    assert board("agent/inbox", "coordinator")["review_gaps"] == []
    assert "review_scores" not in board("runs/" + review["run"])["history"][-1]

def test_subscription_route_uses_exact_model_and_no_direct_key(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from pathlib import Path
    cli = tmp_path / "opencode"
    cli.touch()
    calls = []
    packet = dict(verdict="CHANGES_REQUESTED", report="TRIAGE: open=1", review_scores=card())
    events = [dict(type="text", sessionID="real-shape", part=dict(text=json.dumps(packet)))]
    def run(args, **kw):
        calls.append((list(map(str,args)),kw))
        if "--version" in args:
            return SimpleNamespace(returncode=0,stdout="opencode v2.5.1")
        return SimpleNamespace(returncode=0,stdout="\n".join(json.dumps(x) for x in events))
    monkeypatch.setattr(go_review.adapter_io, "run", run)
    result, sid = go_review.subscription_review("review", "opencode-go/deepseek-v4.1-flash",
        review_scorecard.prompt(), str(cli.resolve()), "v2.5.1")
    assert result == packet and sid == "real-shape"
    args, kw = calls[-1]
    assert "--standalone" in args and "--archived" in args and "--auto" not in args
    assert args[args.index("--model")+1] == "opencode-go/deepseek-v4.1-flash"
    config=json.loads(kw["env"]["OPENCODE_CONFIG_CONTENT"])
    assert config["permission"] == "deny" and "provider" not in config
    assert "RUNLOOM_GO_KEY" not in kw["env"] and "OPENCODE_GO" not in kw["env"]
    assert not Path(kw["cwd"]).exists()
    for phase, model in (("develop","opencode-go/deepseek-v4.1-flash"),("review","another/model")):
        with pytest.raises(ValueError):
            go_review.subscription_review(phase, model, "fixture", str(cli.resolve()), "v2.5.1")
    events.append(dict(type="tool_use",sessionID="real-shape"))
    with pytest.raises(ValueError):
        go_review.subscription_review("review","opencode-go/deepseek-v4.1-flash","fixture",str(cli.resolve()),"v2.5.1")

# Actual 2027-01-02 OpenCode Go subscription DeepSeek Flash 4.1 response,
# synthetic clamp fixture only. Original response SHA256 observed:
# bccc408f2956e44136aadf08a33388187344104e340d1372c99763abde740572.
# This JSON reserializes the returned fields; CI never calls a paid model.
REAL_SUBSCRIPTION_RECEIPT = json.loads(r'''{
  "verdict": "CHANGES_REQUESTED",
  "report": "TRIAGE: open=1\n缺陷：clamp 仅使用 min(x,10) 限制上限，未将负数下限钳制到 0；夹具中 clamp(2)==2 为 PASS，但 clamp(-1)==0 为 FAIL。性能与安全未测量，且除所给夹具外未声称其他测试。",
  "review_scores": {
    "version": 1,
    "dimensions": {
      "goal": {
        "score": 1,
        "basis": "reviewed",
        "evidence": "夹具显示 clamp(2)==2 PASS，但 clamp(-1)==0 FAIL；实现仅执行 min(x,10)，未将负数提升至 0，因此目标仅部分满足。",
        "next": "将实现改为同时钳制上下界后重跑夹具。",
        "metric": null
      },
      "correctness": {
        "score": 1,
        "basis": "reviewed",
        "evidence": "负输入返回 -1，违反 0..10 下界要求，clamp(-1)==0 FAIL；非负输入有 clamp(2)==2 PASS。",
        "next": "修复下界钳制，并补充 -1、0、2、10、11 等边界验证。",
        "metric": null
      },
      "maintainability": {
        "score": null,
        "basis": "not_run",
        "evidence": "未提供项目结构、依赖或维护约束，仅有 clamp 片段，无法评估架构维护性。",
        "next": "提供代码上下文及维护性检查后再评估。",
        "metric": null
      },
      "safety": {
        "score": null,
        "basis": "not_run",
        "evidence": "本轮未测量安全可靠性，包括异常输入与边界安全。",
        "next": "补充异常输入、边界值及安全可靠性验证。",
        "metric": null
      },
      "performance": {
        "score": null,
        "basis": "not_run",
        "evidence": "本轮未测量性能资源。",
        "next": "补充性能测量后再评估。",
        "metric": null
      },
      "evidence": {
        "score": 2,
        "basis": "reviewed",
        "evidence": "夹具提供两项结果：clamp(2)==2 PASS、clamp(-1)==0 FAIL，可支持缺陷定位；但没有修复后复验、独立验证或超出夹具的测试证据。",
        "next": "修复后重跑夹具，并补充独立复验及边界测试证据。",
        "metric": null
      }
    }
  }
}''')


def test_actual_subscription_receipt_replays_through_real_api(board):
    model = "opencode-go/deepseek-v4.1-flash"
    submit(board, prepare(board, review=model), "dev")
    job = claim(board, "review")
    receipt = REAL_SUBSCRIPTION_RECEIPT
    submit(board, job, model, **receipt)
    saved = board("runs/" + job["run"])["history"][-1]
    assert saved["review_scores"] == receipt["review_scores"]
    assert saved["verdict"] == "CHANGES_REQUESTED" and saved["triage_open"] == 1
    gap = board("agent/inbox", "coordinator")["review_gaps"][0]
    assert gap["model"] == model and len(gap["findings"]) == 6
