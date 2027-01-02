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


def test_product_discovery_is_bounded_and_only_metadata(api):
    post, client, team = api
    assert post("product/list", "coordinator") == {"items": [], "next": None}
    for i in range(51):
        post("product/revise", project=f"p{i:02d}", base=None, document=DOC)
    head = post("product/revise", project="p00", base=post(
        "product/view", project="p00")["current"], document=DOC + "\n新增")
    post("product/propose", "coordinator", project="p00", base=head, kind="add",
         target="", replacement="完善", rationale="依据", evidence="尚待验证")
    first = post("product/list", "coordinator")
    assert len(first["items"]) == 50 and first["next"] == "p49"
    assert first["items"][0]["revision"] == head and first["items"][0]["pending"] == 1
    assert set(first["items"][0]) == {"project", "revision", "digest", "created", "pending"}
    second = post("product/list", "member", after=first["next"])
    assert [item["project"] for item in second["items"]] == ["p50"]
    assert second["next"] is None
    post("product/list", "viewer", 403)
    post("product/list", "worker", 403)
    post("product/list", "coordinator", 422, after=[])
    post("product/list", "coordinator", 422, limit=10000)
    response = client.post("/api/product/list", json={},
                           headers={"Authorization": "Bearer " + team["owner"]})
    assert response.headers["cache-control"] == "no-store"


def test_coordinator_mcp_discovers_and_proposes_through_actual_api(api):
    import json
    from coordinator import rpc

    post, _, _ = api
    base = call(post, "revise", base=None, document=DOC)

    def bridge(path, body):
        return post(path, "coordinator", **body)

    def tool(name, **arguments):
        result = rpc(dict(id=1, method="tools/call",
                          params=dict(name=name, arguments=arguments)), bridge)["result"]
        assert not result.get("isError"), result
        return json.loads(result["content"][0]["text"])

    tools = rpc(dict(id=1, method="tools/list"))["result"]["tools"]
    schemas = {x["name"]: x["inputSchema"] for x in tools}
    assert schemas["product_list"]["required"] == []
    assert schemas["product_view"]["required"] == ["project"]
    assert "revision" in schemas["plan"]["required"]
    assert "product_resolve" not in schemas
    assert tool("product_list")["items"][0]["revision"] == base
    assert tool("product_view", project=PROJECT)["revision"]["document"] == DOC
    key = tool("product_propose", project=PROJECT, base=base, kind="goal",
               target="离线保存文件", replacement="通过断网保存测试",
               rationale="依据当前产品意图", evidence="尚未执行断网测试")
    assert call(post, "view")["proposals"][0]["id"] == key
    assert post("agent/inbox", "coordinator")["goals"] == []
    assert post("queue") == []
    call(post, "resolve", id=key, action="approve")
    assert len(post("agent/inbox", "coordinator")["goals"]) == 1
    assert post("queue") == []


def test_product_permissions_follow_project_roles_and_revocation(api):
    post, client, team = api

    def grant(actor, project, role):
        response = client.post('/api/access/save', json=dict(actor=actor, project=project, role=role),
                               headers={'Authorization': 'Bearer ' + team['owner']})
        assert response.status_code == 200, response.text
    alpha = post("product/revise", project="alpha", base=None, document="Alpha only")
    beta = post("product/revise", project="beta", base=None, document="Beta only")
    grant("member", "alpha", "member")
    assert [x["project"] for x in post("product/list", "member")["items"]] == ["alpha"]
    post("product/view", "member", 403, project="beta", revision=beta)
    post("product/propose", "member", 403, project="beta", base=beta,
         kind="add", target="", replacement="bad", rationale="r", evidence="e")
    post("product/revise", "member", 403, project="alpha", base=alpha, document="no")
    grant("member", "alpha", "owner")
    new = post("product/revise", "member", project="alpha", base=alpha, document="Updated")
    key = post("product/propose", "coordinator", project="alpha", base=new, kind="goal",
               target="Updated", replacement="Pass acceptance", rationale="r", evidence="e")
    post("product/resolve", "member", project="alpha", id=key, action="approve")
    grant("member", "alpha", None)
    assert post("product/list", "member")["items"] == []
    post("product/view", "member", 403, project="alpha")
    grant("viewer", "beta", "viewer")
    assert post("product/list", "viewer")["items"] == []
    post("product/view", "viewer", 403, project="beta")


def test_product_goal_does_not_inherit_external_planner_authority(api):
    post, _, _ = api
    post("projects/save", name=PROJECT, worker=None, paused=False, go_plan=True, version=0)
    base = call(post, "revise", base=None, document=DOC)
    key = proposal(post, base, "goal", "离线保存文件", "通过断网保存测试")
    goal = call(post, "resolve", id=key, action="approve")["result"]
    item = next(g for g in post("agent/inbox", "coordinator")["goals"] if g["id"] == goal)
    assert not item["external"]
    assert post("queue") == []
