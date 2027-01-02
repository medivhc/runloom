"""Disposable API and two independent identities. No real model requests."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
import secrets
from threading import Barrier

from fastapi.testclient import TestClient
import pytest
import self_worker
from self_scope import WORKER, PROJECT
from web_policy import policy
import worker
import verify_project


def service(data):
    spec = importlib.util.spec_from_file_location(
        "self_lab", Path(__file__).with_name("app.py")
    )
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    app.team.setdefault(WORKER, secrets.token_urlsafe())
    (data / "team.json").write_text(json.dumps(app.team))
    client = TestClient(app.app)

    def post(op, actor="owner", code=200, **kw):
        r = client.post(
            "/api/" + op,
            json=kw,
            headers={"Authorization": "Bearer " + app.team[actor]},
        )
        assert r.status_code == code, (op, r.status_code, r.text[:90])
        return r.json()

    return post


def setup(root, image):
    config = verify_project.setup(root, image)
    (root / "demo").rename(root / "repo")
    (root / "policy.json").write_text(json.dumps(config["project_edits"]["demo"]))
    return self_worker.configuration(root, "test-only")


def test_dual_worker(tmp_path, monkeypatch):
    data = tmp_path / "api"
    monkeypatch.setenv("DATA", str(data))
    monkeypatch.setenv("RUNLOOM_WEB_ONLY", "1")
    monkeypatch.setenv("RUNLOOM_OPERATOR", "0")
    cfg = setup(tmp_path, "sha256:" + "a" * 64)
    payload = worker.capabilities(cfg)
    scope = payload["self_scope"]
    assert "test-only" not in json.dumps(payload) and str(tmp_path) not in json.dumps(
        payload
    )
    post = service(data)
    post("heartbeat", WORKER, **payload)
    post("heartbeat", "worker", 403, **payload)
    post(
        "heartbeat",
        "worker",
        projects=[PROJECT, "nexus-next"],
        routes={"default": "demo"},
    )
    post(
        "projects/save",
        "owner",
        422,
        name=PROJECT,
        worker="worker",
        paused=False,
        version=0,
    )
    post("projects/save", name=PROJECT, worker=WORKER, paused=False, version=0)

    def add(project):
        return post(
            "tasks",
            "member",
            project=project,
            grade="S",
            title="secondsLeft 测试",
            eta=5,
        )

    first = add(PROJECT)
    second = add(PROJECT)
    web = add("nexus-next")
    post("web/grant", id=web, allow=True, policy=policy["key"])

    def claim():
        return post("claim", WORKER, projects=[PROJECT], self_scope=scope)

    def details():
        return next(t for t in post("state")["tasks"] if t["id"] == second)

    assert not claim()
    post("claim", WORKER, 403, projects=["nexus-next"], self_scope=scope)
    post("claim/web", WORKER, 403, projects=[PROJECT], policy=policy["key"])
    post("claim", "worker", 403, projects=[PROJECT])
    post("claim", WORKER, 403, projects=[PROJECT], self_scope={})
    grant = dict(id=second, binding=details()["self_confirmation"], allow=True)
    post("self/grant", "member", 403, **grant)
    post("self/grant", **grant)
    post(
        "heartbeat", WORKER, **(payload | dict(self_scope=scope | dict(stamp="0" * 64)))
    )
    post("self/grant", "owner", 409, **grant)
    post("heartbeat", WORKER, **payload)
    assert not claim()
    post("self/grant", "owner", 409, **grant)
    grant["binding"] = details()["self_confirmation"]
    post("self/grant", **grant)
    barrier = Barrier(2)

    def take(fn):
        barrier.wait(timeout=5)
        return fn()

    with ThreadPoolExecutor(2) as pool:
        jobs = list(
            pool.map(
                take,
                [
                    claim,
                    lambda: post(
                        "claim/web",
                        "worker",
                        projects=["nexus-next", PROJECT],
                        policy=policy["key"],
                    ),
                ],
            )
        )
    job = jobs[0]
    assert [j["task"]["id"] for j in jobs] == [second, web]
    assert job["task"]["id"] != first
    post = service(data)
    post("heartbeat", WORKER, **payload)
    assert not claim()
    post(
        "self/grant",
        **(grant | dict(allow=False, binding=details()["self_confirmation"])),
    )
    post(
        "result",
        WORKER,
        run=job["run"],
        lease=job["lease"],
        verdict="PASS",
        session="test",
        model=payload["routes"]["default"],
        report="mock",
    )
    assert not claim()
    post("self/grant", "owner", 409, **grant)
    grant["binding"] = details()["self_confirmation"]
    post("self/grant", **grant)
    resumed = claim()
    assert resumed["run"] == job["run"] and resumed["phase"] == "review"


def test_change_after_registration(tmp_path, monkeypatch):
    cfg = setup(tmp_path, "sha256:" + "a" * 64)
    from self_scope import binding

    task = dict(id="x", title="mock", project=PROJECT, grade="S", self_granted=True)
    task["self_binding"] = binding(task, cfg["self_scope"])
    job = dict(run="test", lease="mock", phase="develop", task=task, history=[],
               model=cfg["routes"]["default"]["model"], route_authority="worker-reported")
    (tmp_path / "acceptance.py").write_text("print('changed')")
    result = worker.execute(job, cfg, tmp_path / "runs")
    assert result["verdict"] == "BLOCKED" and "scope changed" in result["report"]
    task["title"] = "changed"
    assert "授权不匹配" in worker.execute(job, cfg, tmp_path / "runs")["report"]
    with pytest.raises(ValueError):
        self_worker.configuration(tmp_path, "")


def test_isolated_outbox(tmp_path):
    url = "http://127.0.0.1:8080"
    other = tmp_path / "other"
    (other / "runs" / "existing").mkdir(parents=True)
    with pytest.raises(ValueError, match="unbound"):
        self_worker.bind_runs(other, url)
    self_worker.bind_runs(tmp_path, url)
    self_worker.bind_runs(tmp_path, url)
    with pytest.raises(ValueError, match="binding"):
        self_worker.bind_runs(tmp_path, url + "1")
    (tmp_path / "runs" / "foreign").symlink_to(other)
    with pytest.raises(ValueError, match="Unexpected"):
        self_worker.bind_runs(tmp_path, url)


def test_revocation_survives_timeout_and_stale_confirmation(tmp_path, monkeypatch):
    import sqlite3

    data = tmp_path / "api"
    monkeypatch.setenv("DATA", str(data))
    monkeypatch.setenv("RUNLOOM_WEB_ONLY", "1")
    monkeypatch.setenv("RUNLOOM_OPERATOR", "0")
    post = service(data)
    payload = worker.capabilities(setup(tmp_path, "sha256:" + "a" * 64))
    scope = payload["self_scope"]
    post("heartbeat", WORKER, **payload)
    post("projects/save", name=PROJECT, worker=WORKER, paused=False, version=0)
    task = post("tasks", project=PROJECT, title="fixture", grade="S", eta=5)

    def action(allow):
        current = post("state")["tasks"][0]
        return dict(id=task, binding=current["self_confirmation"], allow=allow)

    def claim():
        return post("claim", WORKER, projects=[PROJECT], self_scope=scope)

    original = action(True)
    post("self/grant", **original)
    job = claim()
    post("self/grant", **action(False))
    with sqlite3.connect(data / "state.db") as conn:
        conn.execute("update lease_clock set renewed=0 where run=?", (job["run"],))
    assert not claim()
    assert post("state")["tasks"][0]["status"] == "queued"
    post("self/grant", "owner", 409, **original)
    assert not claim()
    post("self/grant", **action(True))
    retry = claim()
    assert (
        retry["attempt"] == 1
        and retry["run"] == job["run"]
        and retry["lease"] != job["lease"]
    )
    post("progress", WORKER, 409, run=job["run"], lease=job["lease"], step="execute")


def test_self_worker_subscription_config_uses_distinct_existing_routes(tmp_path):
    setup(tmp_path, "sha256:" + "a" * 64)
    cli = tmp_path / "opencode"
    cli.write_text("fixture")
    dev, peer = "opencode-go/deepseek-v4.1-flash", "opencode-go/iceman-contributor-free"
    subscription = dict(cli=str(cli), version="v2.5.1", developer=dev, reviewer=peer)
    cfg = self_worker.configuration(tmp_path, "test-only", subscription=subscription)
    assert cfg["project_subscriptions"][PROJECT] == subscription
    assert cfg["routes"]["default"]["model"] == dev
    for phase in ("review", "re-verify", "contract-review", "evidence", "product-review"):
        assert cfg["routes"][phase] == dict(adapter="opencode-project-subscription", model=peer)
    assert "test-only" not in json.dumps(worker.capabilities(cfg))
    assert str(cli) not in json.dumps(worker.capabilities(cfg))
