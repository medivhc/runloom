import importlib.util
import json
from pathlib import Path
from fastapi.testclient import TestClient


def test_project_dispatch_and_live_events(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "flow", Path(__file__).with_name("app.py")
    )
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    app.team["worker:b"] = "second"
    c = TestClient(app.app)

    def post(op, actor="owner", code=200, **data):
        r = c.post(
            "/api/" + op,
            json=data,
            headers={"Authorization": "Bearer " + app.team[actor]},
        )
        assert r.status_code == code, r.text
        return r.json()

    def policy(version, paused, worker="worker", actor="owner", code=200):
        return post(
            "projects/save",
            actor,
            code,
            name="a",
            paused=paused,
            worker=worker,
            version=version,
        )

    for actor in ("worker", "worker:b"):
        post("heartbeat", actor, projects=["a", "b"], routes={"default": "m"})
    policy(0, True, actor="member", code=403)
    policy(0, False, worker="unknown", code=422)
    policy(0, False)
    policy(0, True, code=409)
    for p in ["a", "b"]:
        post("tasks", title=p, project=p, grade="S", eta=5)
    assert post("claim", "worker:b", projects=["a", "b"])["task"]["project"] == "b"
    policy(1, True)
    assert not post("claim", "worker", projects=["a"])
    policy(2, False)
    job = post("claim", "worker", projects=["a"])
    assert job["task"]["project"] == "a"
    policy(3, False, worker="worker:b", code=409)
    policy(3, True)
    lease = dict(run=job["run"], lease=job["lease"])
    op = "runs/" + job["run"]
    post(op, "worker", 403)
    post("progress", "worker:b", 409, **lease, step="execute")
    post("progress", "worker", 422, **lease, step="untrusted output")
    post("progress", "worker", **lease, step="execute", extra="hidden information")
    post(op, "viewer", 403)
    live = post(op, "member")
    assert live["paused"] and live["events"][0]["event"].endswith("执行阶段任务")
    assert job["lease"] not in json.dumps(
        live
    ) and "hidden information" not in json.dumps(live)
    post(
        "result", "worker", **lease, report="ok", session="s", verdict="PASS", model="m"
    )
    post("progress", "worker", 409, **lease, step="deliver")
    assert not post("claim", "worker", projects=["a"])
    assert post(op)["phase"] == "review"
    policy(4, False)
    assert post("claim", "worker", projects=["a"])["phase"] == "review"
