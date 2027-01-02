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


def test_legacy_coverage_history_migration_preserves_causal_evidence(api, tmp_path):
    import sqlite3
    import product_model
    from test_self_loop import build_accepted_goal, DOC

    post = api
    accepted = build_accepted_goal(post, independent=True)
    old = post("product/revise", project="core", base=accepted["revision"],
               document=DOC + "\n- Export report\n- Retired preview")
    post("product/revise", project="core", base=old, document=DOC + "\n- Export report")
    report_key = product_model.requirement_key("Export report")
    post("product/link", "member", project="core", requirement=report_key, goal=accepted["goal"])
    other = post("product/revise", project="other", base=None, document=DOC)
    foreign = post("product/propose", "coordinator", project="other", base=other,
                   kind="goal", target=DOC.splitlines()[1], replacement="Other goal",
                   rationale="Old proposal", evidence="Old project")
    post("product/resolve", project="other", id=foreign, action="approve")
    bad = post("product/revise", project="bad", base=None, document="Bad history")
    # Simulate a pre-coverage DB plus one manually added reference from a
    # partially upgraded DB. Only this test's temporary sqlite file is edited.
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.row_factory = sqlite3.Row
        q = db.execute
        q("delete from product_requirements where project!='core' or key!=?", (report_key,))
        q("delete from product_requirement_links where project!='core' or requirement!=?", (report_key,))
        if q("select 1 from sqlite_master where name='product_requirement_history_migrations'").fetchone():
            q("delete from product_requirement_history_migrations")
        q("update product_proposals set result=? where id=?", (accepted["goal"], foreign))
        q("update product_revisions set digest='invalid' where id=?", (bad,))
        product_model.init(q)
        count = q("select count(*) from product_requirement_links").fetchone()[0]
        product_model.init(q)
        assert q("select count(*) from product_requirement_links").fetchone()[0] == count
    view = post("product/coverage", "coordinator", project="core")
    assert view["summary"]["accepted"] == 1
    assert view["summary"]["retired"] == 1
    assert view["summary"]["uncovered"] == 1
    assert view["history_status"] == "complete"
    report = next(r for r in view["requirements"] if r["key"] == report_key)
    assert report["links"][0]["binding"] == "manual_reference"
    assert report["state"] == "uncovered"
    assert next(r for r in view["requirements"] if r["state"] == "accepted")["links"][0]["ref"] == accepted["goal"]
    foreign_view = post("product/coverage", "coordinator", project="other")
    assert foreign_view["summary"]["accepted"] == 0 and foreign_view["summary"]["uncovered"] == 1
    bad_view = post("product/coverage", "coordinator", project="bad")
    assert bad_view["history_status"] == "invalid_history"
    assert bad_view["summary"]["accepted"] == 0
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert db.execute("select count(*) from product_requirements where project='bad'").fetchone()[0] == 0


def test_duplicate_approved_goal_cannot_certify_two_requirements(api, tmp_path):
    import sqlite3
    import product_model
    from test_self_loop import build_accepted_goal, DOC

    accepted = build_accepted_goal(api, independent=True)
    current = api("product/revise", project="core", base=accepted["revision"],
                  document=DOC + "\n- Export report")
    other = api("product/propose", "coordinator", project="core", base=current,
                kind="goal", target="Export report", replacement="Export verified",
                rationale="Another requirement", evidence="Document")
    api("product/resolve", project="core", id=other, action="approve")
    # Corrupted duplicate causal binding must not elevate a manual reference.
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update product_proposals set result=? where id=?", (accepted["goal"], other))
    api("product/link", "member", project="core",
        requirement=product_model.requirement_key("Export report"), goal=accepted["goal"])
    view = api("product/coverage", "coordinator", project="core")
    assert view["summary"]["accepted"] == 0
    report = next(r for r in view["requirements"] if r["text"] == "Export report")
    assert all(link["binding"] == "manual_reference" for link in report["links"])


def test_history_migration_limit_never_inserts_partial_history(api, tmp_path, monkeypatch):
    import sqlite3
    import product_model

    base = api("product/revise", project="limited", base=None, document="- First")
    api("product/revise", project="limited", base=base, document="- Second")
    monkeypatch.setattr(product_model, "HISTORY_REVISION_LIMIT", 1)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.row_factory = sqlite3.Row
        db.execute("delete from product_requirements where project='limited'")
        db.execute("delete from product_requirement_history_migrations where project='limited'")
        product_model.init(db.execute)
        assert db.execute("select count(*) from product_requirements where project='limited'").fetchone()[0] == 0
    view = api("product/coverage", "coordinator", project="limited")
    assert view["history_status"] == "history_limit"
    assert view["summary"]["accepted"] == 0
