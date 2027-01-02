"""Runloom starts from a document even when no project repository exists."""

from test_access import api  # noqa: F401


PROJECT = "new-product"
DOC = "# 产品\n离线保存文件\n暂时显示旧界面"


def call(post, op, actor="owner", status=200, **b):
    return post("product/" + op, actor, status, project=PROJECT, **b)


def proposal(post, base, kind, target="", replacement=""):
    return call(post, "propose", "coordinator", base=base, kind=kind,
                target=target, replacement=replacement,
                rationale="完善产品结果", evidence="待验证实验记录")


def test_initial_document_and_user_revision(api):
    post, _, _ = api
    assert call(post, "view")["current"] is None
    call(post, "revise", "coordinator", 403, base=None, document=DOC)
    first = call(post, "revise", base=None, document=DOC)
    call(post, "revise", status=409, base=None, document="不应覆盖")
    second = call(post, "revise", base=first, document=DOC + "\n新增浏览")
    assert second != first
    assert call(post, "view", "coordinator")["revision"]["parent"] == first
    assert call(post, "view", revision=first)["revision"]["document"] == DOC
    assert call(post, "revise", base=second, document=DOC+"\n新增浏览") == second
    call(post, "view", "viewer", 403)
    assert post("queue") == []


def test_agent_add_change_remove_and_stale_proposal(api):
    post, _, _ = api
    first = call(post, "revise", base=None, document=DOC)
    add = proposal(post, first, "add", replacement="新增目录同步")
    assert proposal(post, first, "add", replacement="新增目录同步") == add
    stale = proposal(post, first, "remove", target="暂时显示旧界面")
    call(post, "resolve", "coordinator", 403, id=add, action="approve")
    assert call(post, "view")["revision"]["document"] == DOC
    second = call(post, "resolve", id=add, action="approve")["result"]
    call(post, "resolve", status=409, id=stale, action="approve")
    call(post, "resolve", id=stale, action="reject")
    change = proposal(post, second, "change", "离线保存文件", "离线保存目录")
    third = call(post, "resolve", id=change, action="approve")["result"]
    remove = proposal(post, third, "remove", target="暂时显示旧界面")
    fourth = call(post, "resolve", id=remove, action="approve")["result"]
    state = call(post, "view")
    assert state["current"] == fourth
    assert "离线保存目录" in state["revision"]["document"]
    assert "新增目录同步" in state["revision"]["document"]
    assert "暂时显示旧界面" not in state["revision"]["document"]
    assert call(post, "view", revision=first)["revision"]["document"] == DOC
    assert post("queue") == []


def test_link_product_criterion_to_existing_goal_not_dispatch(api):
    post, _, _ = api
    base = call(post, "revise", base=None, document=DOC)
    key = proposal(post, base, "goal", "离线保存文件", "通过断网保存测试")
    assert post("agent/inbox", "coordinator")["goals"] == []
    goal = call(post, "resolve", id=key, action="approve")["result"]
    data = call(post, "view")
    assert data["current"] == base
    assert data["proposals"][0]["result"] == goal
    assert data["proposals"][0]["goal_status"] == "open"
    assert post("queue") == []
    goals = post("agent/inbox", "coordinator")["goals"]
    assert goals[0]["id"] == goal and base in goals[0]["goal"]
    assert "离线保存文件" in goals[0]["goal"] and "通过断网保存测试" in goals[0]["goal"]
    post("agent/plan", "coordinator", id=goal, revision=goals[0]["revision"],
         steps=[dict(title="断网保存测试", grade="S", eta=1)])
    assert post("queue") == []
    post("goals/resolve", id=goal, action="approve")
    assert len(post("queue")) == 1


def test_invalid_source_or_document_fails_closed(api):
    post, _, _ = api
    call(post, "revise", status=422, base=None, document=" ")
    base = call(post, "revise", base=None, document=DOC)
    call(post, "propose", "coordinator", 409, base=base, kind="change",
         target="不存在", replacement="新需求", rationale="原因", evidence="设想")
    call(post, "propose", "coordinator", 422, base=base, kind="add",
         replacement="password: secret", rationale="原因", evidence="设想")
    assert call(post, "view")["proposals"] == []


def test_revision_type_and_project_boundary(api):
    post, _, _ = api
    base = call(post, "revise", base=None, document=DOC)
    call(post, "view", status=422, revision=[])
    call(post, "view", status=422, revision=None)
    post("product/view", "owner", 404, project="other-project", revision=base)
    call(post, "propose", "worker", 403, base=base, kind="add", replacement="测试", rationale="理由", evidence="证据")
