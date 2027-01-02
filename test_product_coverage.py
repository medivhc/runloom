import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

import coordinator
import evolution
import uuid


@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "coverage_lab", Path(__file__).with_name("app.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)

    def call(op, actor="owner", code=200, **body):
        response = client.post(
            "/api/" + op, json=body,
            headers={"Authorization": "Bearer " + module.team[actor]},
        )
        assert response.status_code == code, response.text[:250]
        return response.json()

    return call


def test_requirement_coverage_links_goals_and_flags_stale_tasks(api):
    post = api
    doc = "# 产品意图\n- 保留离线保存能力\n- 支持导出报告"
    base = post("product/revise", project="core", base=None, document=doc)
    view = post("product/coverage", "coordinator", project="core")
    assert view["summary"]["total"] == 2
    assert view["summary"]["uncovered"] == 2
    assert [r["active"] for r in view["requirements"]] == [True, True]
    post("product/coverage", "viewer", 403, project="core")
    post("product/coverage", "worker", 403, project="core")

    proposal = post(
        "product/propose", "coordinator", project="core", base=base, kind="goal",
        target="保留离线保存能力", replacement="通过断网保存测试",
        rationale="现状缺少可复验证据", evidence="产品文档要求",
    )
    goal = post("product/resolve", project="core", id=proposal, action="approve")["result"]
    linked = post("product/coverage", "member", project="core")
    saved = next(r for r in linked["requirements"] if r["text"] == "保留离线保存能力")
    assert saved["state"] == "in_progress"
    assert saved["links"][0]["kind"] == "goal"
    assert saved["links"][0]["ref"] == goal
    assert saved["links"][0]["goal"]["tasks"] == []
    assert linked["summary"]["uncovered"] == 1

    tracked = next(
        g for g in post("agent/inbox", "coordinator")["goals"] if g["id"] == goal
    )
    post(
        "agent/plan", "coordinator", id=goal, revision=tracked["revision"],
        steps=[dict(title="断网保存测试", grade="S", eta=1)],
    )
    post("goals/resolve", id=goal, action="approve")
    queued = post("product/coverage", "coordinator", project="core")
    saved = next(r for r in queued["requirements"] if r["text"] == "保留离线保存能力")
    assert saved["links"][0]["goal"]["total"] == 1
    assert saved["links"][0]["goal"]["tasks"][0]["status"] == "queued"

    # Revising intent does not auto-cancel work; stale goals/tasks stay visible
    # for the owner to review with the existing decision flow.
    post("product/revise", project="core", base=base,
         document="# 产品意图\n- 支持导出报告")
    stale = post("product/coverage", "coordinator", project="core")
    assert stale["summary"]["stale"] == 1
    assert stale["summary"]["active"] == 1
    assert stale["summary"]["uncovered"] == 1
    assert stale["stale_goals"][0]["id"] == goal
    assert stale["stale_tasks"][0]["status"] == "queued"
    assert stale["requirements"][0]["state"] == "stale"

    post("product/link", "viewer", 403, project="core", requirement=saved["key"], goal=goal)
    post("product/link", "member", 422, project="core", requirement="bad", goal=goal)
    assert post(
        "product/link", "member", project="core",
        requirement=saved["key"], goal=goal,
    ) is True
    assert coordinator.TOOLS["product_coverage"][0] == "product/coverage"


def test_manual_unrelated_goal_does_not_certify_coverage_and_retired_count(api):
    from test_self_loop import build_accepted_goal, DOC

    post = api
    accepted = build_accepted_goal(post, independent=True)
    current = post("product/revise", project="core", base=accepted["revision"],
                   document=DOC + "\n- 支持导出报告\n- 旧预览")
    before = post("product/coverage", "coordinator", project="core")
    unrelated = next(r for r in before["requirements"] if r["text"] == "支持导出报告")
    post("product/link", "member", project="core",
         requirement=unrelated["key"], goal=accepted["goal"])
    after = post("product/coverage", "coordinator", project="core")
    unrelated = next(r for r in after["requirements"] if r["text"] == "支持导出报告")
    assert unrelated["links"][0]["binding"] == "manual_reference"
    assert unrelated["state"] == "uncovered"
    assert after["summary"]["accepted"] == 1
    post("product/revise", project="core", base=current, document=DOC + "\n- 支持导出报告")
    final = post("product/coverage", "coordinator", project="core")
    assert final["summary"]["retired"] == 1
    assert final["summary"]["stale"] == 0
    assert final["summary"]["total"] == final["summary"]["active"] + final["summary"]["retired"]


def test_uid_skips_all_numeric_phone_like_ids(monkeypatch):
    values = iter([
        uuid.UUID("12345678901212345678901212345678"),
        uuid.UUID("abcdefabcdefabcdefabcdefabcdefab"),
    ])
    monkeypatch.setattr(evolution.uuid, "uuid4", lambda: next(values))
    assert evolution.uid() == "abcdefabcdef"


def test_fenced_examples_are_not_active_requirements(api):
    post = api
    doc = (
        "# Product intent\n```inline example```\n- Offline save\n"
        "````python\n- Example, not a requirement\n```\n"
        "still in example\n````\n"
        "~~~json\n- Another example\n~~~\n"
        "- Export report\n```\nUnclosed example"
    )
    base = post("product/revise", project="core", base=None, document=doc)
    view = post("product/coverage", "coordinator", project="core")
    assert [r["text"] for r in view["requirements"] if r["active"]] == [
        "Offline save", "Export report"
    ]
    before = {r["text"]: r["key"] for r in view["requirements"]}
    post("product/revise", project="core", base=base,
         document="# Product intent\n- Export report\n```\n- Offline save\n```")
    after = post("product/coverage", "coordinator", project="core")
    assert after["summary"]["active"] == 1
    assert after["summary"]["retired"] == 1
    saved = next(r for r in after["requirements"] if r["text"] == "Offline save")
    assert saved["key"] == before["Offline save"] and not saved["active"]
