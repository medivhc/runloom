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
