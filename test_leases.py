"""Test fencing with virtual elapsed time; no production clock changes."""

import importlib.util
import json
import urllib.error
from types import SimpleNamespace
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import delivery
import worker

INFO = dict(projects=["core"], routes={"default": "dev", "review": "review"})


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    monkeypatch.setenv("RUNLOOM_OPERATOR", "0")
    monkeypatch.setenv("RUNLOOM_HEARTBEAT_INTERVAL", "10")
    monkeypatch.delenv("RUNLOOM_LEASE_TTL", raising=False)
    monkeypatch.delenv("RUNLOOM_MAX_ATTEMPTS", raising=False)
    spec = importlib.util.spec_from_file_location(
        "expiry", Path(__file__).with_name("app.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.team["worker:backup"] = "another-example"
    client = TestClient(module.app)

    def post(op, actor="worker", code=200, **data):
        response = client.post(
            "/api/" + op,
            json=data,
            headers={"Authorization": "Bearer " + module.team[actor]},
        )
        assert response.status_code == code, response.text
        return response.json()

    post("tasks", "owner", project="core", title="lease test", grade="S", eta=1)
    post.client = client
    return post


def elapse(tmp_path, seconds=31):
    with sqlite3.connect(tmp_path / "state.db") as conn:
        conn.execute("update lease_clock set renewed=renewed-?", (seconds,))


def claim(api, actor="worker"):
    return api("claim", actor, projects=["core"])


def proof(job):
    return dict(run=job["run"], lease=job["lease"])


def deliver(api, job, code=200):
    api(
        "result",
        code=code,
        **proof(job),
        model="dev",
        session="dev-1",
        verdict="PASS",
        report="fixture",
    )


def test_lease_renewal_and_takeover(api, tmp_path):
    api("heartbeat", **INFO)
    job = claim(api)
    assert job["attempt"] == 0
    elapse(tmp_path, 19)
    api("heartbeat", **INFO, **proof(job))
    elapse(tmp_path, 18)
    assert not api("queue", "owner")
    api("heartbeat", **INFO)  # Plain liveness cannot renew a lease.
    elapse(tmp_path, 13)
    deliver(api, job, 409)
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert db.execute("select pos from queue_order").fetchone()[0] >= 1
    assert api("queue", "owner")[0]["run"] == job["run"]
    api("heartbeat", "worker:backup", **INFO)
    retry = claim(api, "worker:backup")
    assert retry["attempt"] == 1 and retry["run"] == job["run"]
    assert retry["lease"] != job["lease"]
    api("heartbeat", code=409, **INFO, **proof(job))
    api("heartbeat", code=409, **INFO, **proof(retry))
    deliver(api, job, 409)
    api("heartbeat", "worker:backup", **INFO, **proof(retry))


def test_attempt_cap_and_owner_retry(api, tmp_path):
    api("heartbeat", **INFO)
    for n in range(3):
        job = claim(api)
        assert job["attempt"] == n
        elapse(tmp_path)
        api("heartbeat", code=409, **INFO, **proof(job))
    assert not claim(api)
    state = api("state", "owner")
    assert len(state["decisions"]) == 1
    assert state["tasks"][0]["status"] == "awaiting_decision"
    assert len([e for e in state["events"] if "租约超时" in e["event"]]) == 3
    decision = state["decisions"][0]
    assert decision["target"] == "develop"
    api("decisions/" + decision["id"] + "/resolve", "owner", choice="approve")
    retry = claim(api)
    assert retry["attempt"] == 0 and retry["lease"] != job["lease"]
    deliver(api, job, 409)
    deliver(api, retry)


def test_requeue_preserves_history_and_local_workspace(api, tmp_path):
    api("heartbeat", **INFO)
    deliver(api, claim(api))
    job = claim(api)
    assert job["phase"] == "review"
    elapse(tmp_path)
    api("heartbeat", "worker:backup", **INFO)
    assert not claim(api, "worker:backup")
    retry = claim(api)
    assert retry["history"] == job["history"]
    assert retry["phase"] == "review"
    assert retry["attempt"] == 1
    api("progress", code=409, step="deliver", **proof(job))


def test_phase_and_grade_limits(api):
    assert not claim(api)
    for params in [{"phases": []}, {"phases": ["unknown"]}, {"max_grade": "XL"}]:
        api("heartbeat", code=422, **INFO, **params)
    api("heartbeat", **INFO, phases=["review"])
    assert not claim(api)
    api("heartbeat", **dict(INFO, projects=["other"]))
    assert not claim(api)
    api("heartbeat", **INFO, phases=["develop"], max_grade="S")
    deliver(api, claim(api))
    assert not claim(api)
    api("tasks", "owner", project="core", title="larger", grade="L", eta=4)
    api("heartbeat", **INFO, phases=["grill"], max_grade="M")
    assert not claim(api)
    api("heartbeat", **INFO, phases=["grill"], max_grade="L")
    assert claim(api)["phase"] == "grill"


def test_worker_renews_current_token(monkeypatch):
    payload = worker.capabilities(
        {
            "projects": {"core": "."},
            "routes": {"default": {"model": "dev"}},
            "phases": ["develop"],
            "max_grade": "S",
        }
    )
    assert payload["max_grade"] == "S" and payload["phases"] == ["develop"]
    sent = []
    monkeypatch.setattr(worker, "call", lambda op, data: sent.append((op, data)))

    class End:
        def wait(self, interval):
            return bool(sent)

    worker.monitor(End(), payload, [dict(run="run", lease="token")])
    assert sent[0][0] == "heartbeat" and sent[0][1]["lease"] == "token"


def test_idle_service_sweeps_without_traffic(api, monkeypatch, tmp_path):
    monkeypatch.setenv("RUNLOOM_LEASE_TTL", "2")
    monkeypatch.setenv("RUNLOOM_MAX_ATTEMPTS", "1")
    with api.client:
        api("heartbeat", **INFO)
        claim(api)
        elapse(tmp_path, 3)
        deadline = time.monotonic() + 5
        with sqlite3.connect(tmp_path / "state.db") as db:
            while time.monotonic() < deadline:
                if db.execute("select count(*) from decisions").fetchone()[0]:
                    return
                time.sleep(0.05)
        pytest.fail("background lease sweep did not create a decision")


@pytest.mark.parametrize("status", [409, 413, 422])
def test_rejected_delivery_preserved_once(status, tmp_path, capsys):
    import delivery
    import urllib.error

    body = dict(verdict="PASS", report="x" * (256 * 1024 + 1), lease="private")
    pending = delivery.stage(tmp_path, {"phase": "develop"}, body, "local")
    contents = pending.read_bytes()
    calls = []

    def reject(op, data):
        calls.append(op)
        raise urllib.error.HTTPError("local", status, "rejected", {}, None)

    delivery.send(pending, "local", worker.files, reject)
    assert calls == ["result"] and not pending.exists()
    (isolated,) = tmp_path.glob("unconfirmed-*.json")
    assert isolated.read_bytes() == contents
    assert isolated.stat().st_mode & 0o077 == 0
    assert not (tmp_path / worker.files["develop"]).exists()
    log = capsys.readouterr().out
    assert f"HTTP {status}" in log and "private" not in log


def test_pilot_interval_forwarding(tmp_path, monkeypatch):
    import json
    import pilot

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pilot, "ROOT", tmp_path)
    monkeypatch.setattr(pilot, "credential", lambda: "fixture")
    monkeypatch.setattr(pilot.os, "umask", lambda _: None)
    monkeypatch.setattr(pilot.signal, "signal", lambda *_: None)
    monkeypatch.setenv("RUNLOOM_DATA", str(tmp_path))
    monkeypatch.setenv("NEXUS_REPO", str(tmp_path))
    monkeypatch.setenv("RUNLOOM_HEARTBEAT_INTERVAL", "7")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / (pilot.policy["module"] + ".mjs")).touch()
    (tmp_path / "team.json").write_text(
        json.dumps({"coordinator": "fixture", "worker": "fixture"})
    )

    class Child:
        pid = 1

        def poll(self):
            return 0

        def wait(self, timeout):
            pass

    envs = []

    def launch(cmd, env, **kw):
        envs.append(env)
        return Child()

    def finish(seconds):
        raise StopIteration

    monkeypatch.setattr(pilot.subprocess, "Popen", launch)
    monkeypatch.setattr(pilot.time, "sleep", finish)
    with pytest.raises(StopIteration):
        pilot.main()
    assert len(envs) == 2 and envs[1]["RUNLOOM_HEARTBEAT_INTERVAL"] == "7"


def test_unsupported_next_stage_requests_capability_change(api):
    api("heartbeat", **INFO, phases=["develop"])
    job = claim(api)
    deliver(api, job)
    pending = api("state", "owner")["decisions"][0]
    assert pending["target"] == "review" and "能力" in pending["reason"]
    resolve = f"decisions/{pending['id']}/resolve"
    api(resolve, "owner", 409, choice="approve")
    api("heartbeat", **INFO)
    api(resolve, "owner", choice="approve")
    assert claim(api)["phase"] == "review"


@pytest.mark.parametrize("stale", [False, True])
def test_restart_recovery_renews_only_original_live_lease(api, tmp_path, monkeypatch, stale):
    monkeypatch.chdir(tmp_path)
    api("heartbeat", **INFO)
    job = claim(api)
    root = tmp_path / "runs" / job["run"]
    root.mkdir(parents=True)
    result = dict(
        **proof(job), model="dev", session="dev-1", verdict="PASS", report="fixture"
    )
    pending = delivery.stage(root, job, result, "local")
    original = json.loads(pending.read_bytes())["body"]
    if stale:
        elapse(tmp_path, 31)
        api("heartbeat", "worker:backup", **INFO)
        backup = claim(api, "worker:backup")
        assert backup["run"] == job["run"] and backup["lease"] != job["lease"]
    else:
        elapse(tmp_path, 25)

    monkeypatch.setattr(worker, "cfg", dict(
        url="local", projects={"core": "."}, routes={"default": {"model": "dev"}}
    ), raising=False)
    monkeypatch.setattr(worker, "execute", lambda *_: pytest.fail("re-executed phase"))
    monkeypatch.setattr(delivery.time, "sleep", lambda _: None)
    seen, active = [], []

    class Monitor:
        def __init__(self, *, target, args, daemon):
            active.append(args[2])

        def start(self):
            pass  # The immediate renewal and monitored identity are deterministic.

    monkeypatch.setattr(worker, "threading", SimpleNamespace(
        Thread=Monitor, Event=worker.threading.Event
    ))

    def post(op, body):
        if op == "claim":
            assert active[0][0] == {}
            raise StopIteration
        if op == "heartbeat" and "lease" in body:
            assert {k: body[k] for k in ("run", "lease")} == proof(job)
            assert active[0][0] == proof(job)
            response = api(op, code=409 if stale else 200, **body)
            if stale:
                raise urllib.error.HTTPError("local", 409, "stale", {}, None)
            return response
        if op == "result":
            assert active[0][0] == proof(job) and original == body
            seen.append(body)
            if stale:
                api(op, code=409, **body)
                raise urllib.error.HTTPError("local", 409, "stale", {}, None)
            if len(seen) == 1:
                elapse(tmp_path, 10)  # Without renewal the original lease has expired.
                return None  # Uncertain response; same packet is retried.
        return api(op, **body)

    monkeypatch.setattr(worker, "call", post)
    with pytest.raises(StopIteration):
        worker.serve()
    assert not pending.exists() and active[0][0] == {}
    state = api("state", "owner")
    if stale:
        assert len(seen) == 1
        (receipt,) = root.glob("unconfirmed-*.json")
        assert json.loads(receipt.read_bytes())["body"] == original
        assert state["runs"][0]["history"] == []
        api("result", "worker:backup", **proof(backup), model="dev",
            session="backup", verdict="PASS", report="backup fixture")
    else:
        assert len(seen) == 2 and seen[0] == seen[1]
        assert len(state["runs"][0]["history"]) == 1
        assert state["runs"][0]["phase"] == "review"


def test_pending_recovery_scope_validated_before_callback(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    pending = delivery.stage(root, {"phase": "develop"}, {
        "run": "other", "lease": "token", "verdict": "PASS", "report": "fixture"
    }, "local")
    original = pending.read_bytes()
    with pytest.raises(ValueError, match="scope mismatch"):
        delivery.send(pending, "local", worker.files,
                      lambda *_: pytest.fail("sent result"),
                      on_pending=lambda *_: pytest.fail("renewed foreign lease"))
    assert pending.read_bytes() == original
