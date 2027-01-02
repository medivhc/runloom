import importlib.util
from pathlib import Path
from fastapi.testclient import TestClient
import pytest


@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "vision_lab", Path(__file__).with_name("app.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)

    def call(op, actor="owner", code=200, method="POST", **body):
        response = client.request(
            method, "/api/" + op,
            headers={"Authorization": "Bearer " + module.team[actor]},
            json=body if method == "POST" else None,
        )
        assert response.status_code == code, response.text[:200]
        return response.json()

    return call, client, module.team


PROJECT = "core"
DOC = "# 产品\n保留离线保存能力"


def worker_result(post, job, report="evidence"):
    learn = job["learning"]
    return post(
        "result", "worker", run=job["run"], lease=job["lease"],
        session=str(len(job["history"])), model=job["phase"],
        verdict="PASS",
        report=report + ("\nTRIAGE: open=0" if job["phase"] == "review" else ""),
        context_ack=dict(version=learn["version"], rules=[r["id"] for r in learn["rules"]]),
    )


def build_accepted_goal(post, *, independent=False):
    base = post("product/revise", project=PROJECT, base=None, document=DOC)
    proposal = post(
        "product/propose", "coordinator", project=PROJECT, base=base, kind="goal",
        target="保留离线保存能力", replacement="通过断网保存测试",
        rationale="现状缺少可复验证据", evidence="产品文档要求",
    )
    goal = post("product/resolve", project=PROJECT, id=proposal, action="approve")["result"]
    inbox = post("agent/inbox", "coordinator")
    tracked = next(g for g in inbox["goals"] if g["id"] == goal)
    post("agent/plan", "coordinator", id=goal, revision=tracked["revision"],
         steps=[dict(title="断网保存测试", grade="S", eta=1)])
    post("goals/resolve", id=goal, action="approve")
    if independent:
        post("reviews/policy", project=PROJECT, required=True)
    post("heartbeat", "worker", projects=[PROJECT],
         routes={"default": "develop", "review": "review", "evidence": "evidence"})
    job = post("claim", "worker", projects=[PROJECT])
    final_run = None
    for phase in ("develop", "review", "evidence"):
        assert job["phase"] == phase
        if independent and phase == "evidence":
            post("reviews/submit", "reviewer", run=job["run"], phase="evidence",
                 verdict="PASS", report="独立评审通过", model="external-reviewer")
        worker_result(post, job)
        final_run = job["run"]
        if phase != "evidence":
            job = post("claim", "worker", projects=[PROJECT])
    state = post("state")
    decision = next(d for d in state["decisions"] if d["target"] == "done")
    post(f"decisions/{decision['id']}/resolve", choice="approve")
    inbox = post("agent/inbox", "coordinator")
    progress = next(g for g in inbox["tracking"] if g["id"] == goal)
    post("goals/accept", id=goal, revision=progress["revision"])
    return dict(proposal=proposal, goal=goal, run=final_run, revision=base)


def test_loop_delivered_requires_and_records_verified_evidence(api):
    post, _, _ = api
    evidence = build_accepted_goal(post, independent=True)
    opened = post("loop/open", project=PROJECT, name="第一轮自研", objective="补齐可复验能力")
    loop = opened["id"]
    assert opened["product_revision"] == evidence["revision"]
    for kind, ref in (
        ("gap", evidence["proposal"]),
        ("proposal", evidence["proposal"]),
        ("goal", evidence["goal"]),
    ):
        post("loop/link", "coordinator", loop=loop, kind=kind, ref=ref, note="模拟角色")
    pending = post("product/propose", "coordinator", project=PROJECT,
                   base=evidence["revision"], kind="add", target="", replacement="新增能力",
                   rationale="尚未批准", evidence="待验证")
    post("loop/link", "coordinator", loop=loop, kind="decision", ref=pending, code=409)
    post("loop/link", loop=loop, kind="proposal", ref=evidence["proposal"], note="证据链")
    post("loop/link", loop=loop, kind="decision", ref=evidence["proposal"], note="负责人批准")
    before = post("loop/view", loop=loop)["loops"][0]
    assert before["ready_to_close"] and before["missing"] == []
    assert before["metrics"]["accepted"] and before["metrics"]["evidence"][0]["run"] == evidence["run"]
    assert before["metrics"]["independent_reviews"] == 1
    assert before["metrics"]["elapsed_seconds"] is not None
    post("loop/close", "member", 403, loop=loop, outcome="delivered")
    post("loop/close", loop=loop, outcome="delivered", next_action="进入下一轮自研")
    closed = post("loop/view", loop=loop)["loops"][0]
    assert closed["status"] == "closed" and closed["outcome"] == "delivered"
    assert closed["next_action"] == "进入下一轮自研"
    post("loop/close", loop=loop, outcome="delivered", code=409)
    post("loop/link", loop=loop, kind="next", ref="x", code=409)


def test_loop_fails_closed_without_independent_review_when_required(api):
    post, _, _ = api
    evidence = build_accepted_goal(post, independent=False)
    post("reviews/policy", project=PROJECT, required=True)
    loop = post("loop/open", project=PROJECT, name="缺评审", objective="不应通过")["id"]
    for kind, ref in (
        ("gap", evidence["proposal"]),
        ("proposal", evidence["proposal"]),
        ("decision", evidence["proposal"]),
        ("goal", evidence["goal"]),
    ):
        post("loop/link", loop=loop, kind=kind, ref=ref)
    view = post("loop/view", loop=loop)["loops"][0]
    assert not view["ready_to_close"] and view["missing"]
    post("loop/close", loop=loop, outcome="delivered", code=409)
    post("loop/close", loop=loop, outcome="rejected", next_action="补独立评审")
    assert post("loop/view", loop=loop)["loops"][0]["outcome"] == "rejected"


def test_loop_open_requires_intent_and_scope(api):
    post, _, _ = api
    post("loop/open", project="empty", name="x", objective="y", code=409)
    post("loop/open", "viewer", 403, project=PROJECT, name="x", objective="y")
    post("loop/view", loop="missing", code=404)
    post("loop/view", "worker", 403, loop="missing")


def test_loop_rejects_unrelated_approved_goal_and_revision(api):
    post, _, _ = api
    evidence = build_accepted_goal(post, independent=True)
    other = post(
        "product/propose", "coordinator", project=PROJECT,
        base=evidence["revision"], kind="goal",
        target="保留离线保存能力", replacement="不同验收目标",
        rationale="独立提案", evidence="不同目标证据",
    )
    other_goal = post("product/resolve", project=PROJECT, id=other,
                      action="approve")["result"]
    loop = post("loop/open", project=PROJECT, name="错误链",
                objective="不能把旧目标算作新提案的成果")["id"]
    for kind, ref in (
        ("gap", other), ("proposal", other), ("decision", other),
        ("goal", evidence["goal"]),
    ):
        post("loop/link", loop=loop, kind=kind, ref=ref)
    post("loop/close", loop=loop, outcome="delivered", code=409)
    post("loop/link", loop=loop, kind="goal", ref=other_goal)
    assert not post("loop/view", loop=loop)["loops"][0]["ready_to_close"]
    post("loop/close", loop=loop, outcome="delivered", code=409)

    post("product/revise", project=PROJECT, base=evidence["revision"],
         document=DOC + "\n新增要求")
    new = post("loop/open", project=PROJECT, name="新版本",
               objective="旧产品版本不能证明新版本交付")["id"]
    for kind, ref in (
        ("gap", evidence["proposal"]), ("proposal", evidence["proposal"]),
        ("decision", evidence["proposal"]), ("goal", evidence["goal"]),
    ):
        post("loop/link", loop=new, kind=kind, ref=ref)
    post("loop/close", loop=new, outcome="delivered", code=409)
