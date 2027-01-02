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

    def call(op, as_="owner", code=200, method="POST", **body):
        response = client.request(
            method, "/api/" + op,
            headers={"Authorization": "Bearer " + module.team[as_]},
            json=body if method == "POST" else None,
        )
        assert response.status_code == code, response.text[:200]
        return response.json()

    return call, client, module.team


def doc(post, project):
    return post("product/revise", project=project, base=None, document="# 产品\n" + project)


def save(post, **body):
    return post("program/save", **body)


def project(post, pid, name, **extra):
    return post(
        "program/project", id=pid, project=name,
        requirement="提供可集成接口", capability="尚未实现",
        expected_value=extra.pop("expected_value", 50),
        estimated_cost=extra.pop("estimated_cost", 10),
        priority=extra.pop("priority", 3), **extra,
    )


def test_program_dependencies_resources_bottlenecks_and_roi(api):
    post, _, _ = api
    for name in ("alpha", "beta", "gamma"):
        doc(post, name)
    pid = save(post, name="共同愿景", objective="让三个子项目交付统一体验", constraints="先安全后发布")
    for name, value, cost, priority in (
        ("alpha", 90, 10, 4), ("beta", 70, 8, 3), ("gamma", 40, 6, 2),
    ):
        project(post, pid, name, expected_value=value, estimated_cost=cost, priority=priority)
    assert post("program/project", "member", 403, id=pid, project="alpha", requirement="x",
                capability="", expected_value=1, estimated_cost=1, priority=1)
    # gamma is the shared base; beta depends on gamma; alpha depends on beta.
    post("program/dependency", id=pid, from_project="alpha", to_project="beta",
         requirement="需要 beta 的接口契约")
    post("program/dependency", id=pid, from_project="beta", to_project="gamma",
         requirement="需要 gamma 的认证模块")
    post("program/dependency", id=pid, from_project="gamma", to_project="alpha",
         requirement="环", status="open", code=422)
    ev_gamma = post("program/evidence", id=pid, project="gamma", kind="integration",
                    ref="commit:gamma-v1", summary="gamma 认证集成测试通过")
    # Still open: beta blocks alpha; gamma blocks beta.
    view = post("program/view", "coordinator", id=pid)
    projects = {p["project"]: p for p in view["projects"]}
    assert projects["alpha"]["blocked"] and len(projects["alpha"]["blocked_by"]) == 2
    assert projects["beta"]["blocked"] and not projects["gamma"]["blocked"]
    assert view["ranking"][0]["project"] == "gamma"
    assert view["recommended"]["kind"] == "project" and view["recommended"]["project"] == "gamma"
    top = view["bottlenecks"][0]
    assert top["kind"] == "dependency" and top["to_project"] == "gamma" and top["blocks"] == 2
    post("program/resource", id=pid, name="迭代预算", unit="人日", capacity=10,
         allocations=[{"project": "alpha", "amount": 6}, {"project": "gamma", "amount": 6}])
    view = post("program/view", id=pid)
    resource = view["resources"][0]
    assert resource["overcommitted"] and resource["used"] == 12
    assert any(b["kind"] == "resource" and b["excess"] == 2 for b in view["bottlenecks"])

    # A dependency is met only with a registered evidence row from this program.
    post("program/dependency", id=pid, from_project="beta", to_project="gamma",
         requirement="需要 gamma 的认证模块", status="met", code=422)
    post("program/dependency", id=pid, from_project="beta", to_project="gamma",
         requirement="需要 gamma 的认证模块", status="met", evidence_id="missing", code=422)
    post("program/dependency", id=pid, from_project="beta", to_project="gamma",
         requirement="需要 gamma 的认证模块", status="met", evidence_id=ev_gamma)
    ev_beta = post("program/evidence", id=pid, project="beta", kind="test",
                   ref="test:beta-contract", summary="beta 接口契约测试通过")
    post("program/dependency", id=pid, from_project="alpha", to_project="beta",
         requirement="需要 beta 的接口契约", status="met", evidence_id=ev_beta)
    view = post("program/view", id=pid)
    projects = {p["project"]: p for p in view["projects"]}
    assert not any(p["blocked"] for p in projects.values())
    assert view["ranking"][0]["project"] == "alpha"  # highest editable value/cost and priority
    assert view["estimate_note"].startswith("ROI")
    assert len(view["dependencies"]) == 2 and all(d["evidence"] for d in view["dependencies"])

    # Safe defaults and read permissions.
    post("program/view", "member", id=pid)
    post("program/view", "viewer", id=pid)
    post("program/view", "worker", 403, id=pid)
    post("program/save", "coordinator", 403, name="x", objective="y")
    post("program/view", id="missing", code=404)
    listed = post("program/list", "coordinator")
    assert listed["programs"][0]["id"] == pid and listed["programs"][0]["projects"] == 3
    import coordinator
    assert coordinator.TOOLS["program_view"][0] == "program/view"
    assert coordinator.TOOLS["program_list"][0] == "program/list"
    assert coordinator.TOOLS["loop_view"][0] == "loop/view"


def test_program_recommendation_respects_global_resource_and_program_state(api):
    post, _, _ = api
    pid = save(post, name="共同目标", objective="两个项目协调")
    project(post, pid, "frontend", expected_value=90, estimated_cost=1)
    project(post, pid, "backend", expected_value=20, estimated_cost=2)
    assert post("program/view", "coordinator", id=pid)["recommended"]["project"] == "frontend"
    post("program/resource", id=pid, name="shared-runner", unit="slots", capacity=1,
         allocations=[{"project": "frontend", "amount": 1}, {"project": "backend", "amount": 1}])
    view = post("program/view", "coordinator", id=pid)
    assert view["ranking"][0]["project"] == "frontend"  # estimate, not authorization
    assert view["recommended"]["kind"] == "resource"
    assert view["recommended"]["resource"] == "shared-runner"
    assert view["recommendation_status"] == "resource_conflict"
    post("program/resource", id=pid, name="shared-runner", unit="slots", capacity=2,
         allocations=[{"project": "frontend", "amount": 1}, {"project": "backend", "amount": 1}])
    view = post("program/view", "coordinator", id=pid)
    assert view["recommended"]["project"] == "frontend"
    assert view["recommendation_status"] == "available"
    for status in ("paused", "archived"):
        save(post, id=pid, name="共同目标", objective="两个项目协调", status=status)
        view = post("program/view", "coordinator", id=pid)
        assert view["recommended"] is None
        assert view["recommendation_status"] == "program_inactive"


def test_scoped_program_view_cannot_recommend_hidden_dependency_or_discover_unrelated_program(api):
    post, _, _ = api
    for name in ("visible", "private-backend", "unrelated"):
        doc(post, name)
    pid = save(post, name="项目群", objective="一个目标")
    project(post, pid, "visible", expected_value=100, estimated_cost=1)
    project(post, pid, "private-backend")
    post("program/dependency", id=pid, from_project="visible", to_project="private-backend",
         requirement="internal contract")
    other = save(post, name="Unrelated private program", objective="private goal")
    project(post, other, "unrelated")
    post("access/save", actor="viewer", project="visible", role="viewer")
    global_view = post("program/view", "coordinator", id=pid)
    assert global_view["recommended"]["project"] == "private-backend"
    partial = post("program/view", "viewer", id=pid)
    assert partial["partial"] is True
    assert partial["recommended"] is None and partial["ranking"] == []
    assert partial["recommendation_status"] == "partial_view"
    assert partial["dependencies"] == [] and "private-backend" not in str(partial)
    listed = post("program/list", "viewer")["programs"]
    assert [(p["id"], p["projects"]) for p in listed] == [(pid, 1)]
    post("program/view", "viewer", id=other, code=404)
