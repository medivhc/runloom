"""Project-scoped visibility and operation permissions."""

import importlib.util
from pathlib import Path
from fastapi.testclient import TestClient
import pytest

import coordinator


@pytest.fixture()
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "access_lab_v2", Path(__file__).with_name("app.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.team["member:02"] = "member-02-token"
    client = TestClient(module.app)

    def post(path, as_="owner", code=200, verb="POST", **body):
        kwargs = {"json": body} if verb == "POST" else {}
        r = client.request(
            verb,
            "/api/" + path,
            headers={"Authorization": "Bearer " + module.team[as_]},
            **kwargs,
        )
        assert r.status_code == code, (path, r.text)
        return r.json()

    for name in ("alpha", "beta"):
        post("projects/save", name=name, worker=None, paused=False, version=0)
    return post, module


def test_project_scope_filters_reads_and_writes(board):
    post, _ = board
    post("tasks", title="alpha task", project="alpha", grade="S", eta=1)
    post("tasks", title="beta task", project="beta", grade="S", eta=1)
    post("access/save", actor="member:02", project="alpha", role="member")
    post("access/save", actor="viewer", project="alpha", role="viewer")
    post("access/save", "member:02", 403, actor="viewer", project="beta", role="viewer")
    post("access/save", actor="worker", project="alpha", role="member", code=422)

    state = post("state", "member:02", verb="GET")
    assert {t["project"] for t in state["tasks"]} == {"alpha"}
    assert [p["name"] for p in state["projects"]] == ["alpha"]
    assert [t["project"] for t in post("queue", "member:02")] == ["alpha"]
    post("tasks", "member:02", title="ok", project="alpha", grade="S", eta=1)
    post("tasks", "member:02", 403, title="no", project="beta", grade="S", eta=1)
    post("goals", "member:02", 403, project="beta", goal="beta goal")
    post("audit", "member:02", verb="GET")
    owner_view = post("state", "owner", verb="GET")
    assert {x["project"] for x in owner_view["project_access"]} == {"alpha"}
    viewer = post("state", "viewer", verb="GET")
    assert {t["project"] for t in viewer["tasks"]} == {"alpha"}
    post("tasks", "viewer", 403, title="viewer write", project="alpha", grade="S", eta=1)


def test_project_owner_can_approve_only_its_project(board):
    post, _ = board
    post("access/save", actor="member:02", project="alpha", role="owner")
    post("access/save", actor="member:02", project="beta", role="viewer")
    for actor, project in (("member:02", "alpha"), ("owner", "beta")):
        post("goals", actor, project=project, goal="完成目标 " + project)
    coordinator.cycle(lambda op, b=None: post(op, "coordinator", **(b or {})))
    state = post("state", "owner", verb="GET")
    by_project = {g["project"]: g for g in state["evolution"]["goals"]}
    alpha_goal = by_project["alpha"]
    beta_goal = by_project["beta"]
    assert alpha_goal["status"] == beta_goal["status"] == "pending"
    post(
        "goals/resolve",
        "member:02",
        403,
        id=beta_goal["id"],
        action="approve",
    )
    post("goals/resolve", "member:02", id=alpha_goal["id"], action="approve")
    assert post("state", "member:02", verb="GET")["evolution"]["goals"]
    visible_goals = {
        g["id"] for g in post("state", "member:02", verb="GET")["evolution"]["goals"]
    }
    assert visible_goals == {alpha_goal["id"], beta_goal["id"]}
    # Scoped viewer can read but not mutate the project.
    post("access/save", actor="viewer", project="alpha", role="viewer")
    assert [
        t["project"]
        for t in post("state", "viewer", verb="GET")["tasks"]
    ] == ["alpha"]
    post("goals/resolve", "viewer", 403, id=alpha_goal["id"], action="approve")
