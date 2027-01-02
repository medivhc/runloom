import importlib.util
from pathlib import Path
import json
from fastapi.testclient import TestClient
import worker


def test_agent_control(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "pilot", Path(__file__).with_name("app.py")
    )
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    client = TestClient(api.app)

    def post(path, role="owner", code=200, **kwargs):
        r = client.post(
            "/api/" + path,
            json=kwargs,
            headers={"Authorization": "Bearer " + api.team[role]},
        )
        assert r.status_code == code, r.text
        return r.json()

    def agent():
        return post("state")["agents"][0]

    info = worker.capabilities(
        {
            "projects": {"demo": "/private/path"},
            "routes": {"default": {"model": "model-1", "command": ["private-command"]}},
        }
    )
    assert "private" not in json.dumps(info)
    assert agent()["age"] is None
    post("heartbeat", "member", 403, **info)
    post("heartbeat", "owner", 403, **info)
    post(
        "heartbeat",
        "worker",
        422,
        projects=["demo"],
        routes={"default": {"command": ["no"]}},
    )
    post("agents/pause", "member", 403, name="worker", paused=True)
    post("agents/pause", name="worker", paused=True)
    post("heartbeat", "worker", **info)
    assert agent()["online"] and agent()["paused"]
    post("tasks", title="test", grade="S", project="demo", eta=1)

    def claim():
        return post("claim", "worker", projects=["demo"])

    assert not claim()
    post("agents/pause", name="worker", paused=False)
    job = claim()
    assert agent()["run"] == job["run"]
    assert job["lease"] not in json.dumps(post("state"))
    with api.db() as q:
        q("update agents set seen=seen-46")
    assert not agent()["online"] and agent()["run"] == job["run"]
    assert not claim()
    post("heartbeat", "worker", **info)
    assert agent()["online"]
    post("agents/pause", name="worker", paused=True)
    post(
        "result",
        "worker",
        run=job["run"],
        lease=job["lease"],
        session="one",
        model="model-1",
        report="test",
        verdict="PASS",
    )
    assert not claim() and not agent()["run"]
    post("agents/pause", name="worker", paused=False)
    assert not post("claim", "worker", projects=["other"])
    assert claim()["phase"] == "review"


def test_retry_delivery_without_reexecution(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        worker,
        "cfg",
        {"projects": {"demo": "."}, "routes": {"default": {"model": "test"}}},
        raising=False,
    )
    monkeypatch.setattr(worker.time, "sleep", lambda _: None)
    executions = []
    deliveries = []

    def fake_execute(job, cfg, base):
        executions.append(job)
        (base / job["run"]).mkdir(parents=True)
        return {"lease": "same", "verdict": "PASS", "report": "example"}

    def fake_call(path, body):
        if path == "claim":
            if deliveries:
                raise StopIteration
            return {"run": "run1", "phase": "review", "lease": "same"}
        if path == "result":
            deliveries.append(body)
            if len(deliveries) == 1:
                raise TimeoutError
            return True

    monkeypatch.setattr(worker, "call", fake_call)
    monkeypatch.setattr(worker, "execute", fake_execute)
    try:
        worker.serve()
    except StopIteration:
        pass
    assert len(executions) == 1 and len(deliveries) == 2
    assert deliveries[0] == deliveries[1]
