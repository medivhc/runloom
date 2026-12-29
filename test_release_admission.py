"""Actual SQLite/API interlock; no production container or credentials."""

import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
import sqlite3

import pytest
from fastapi.testclient import TestClient

import release_admission

DIGEST = "a" * 64
OTHER = "b" * 64


def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    monkeypatch.setenv("RUNLOOM_OPERATOR", "0")
    spec = importlib.util.spec_from_file_location(
        "admission_test_app", Path(__file__).with_name("app.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    client = TestClient(mod.app)

    def post(op, actor="worker", **body):
        r = client.post("/api/" + op, json=body, headers={"Authorization": "Bearer " + mod.team[actor]})
        assert r.status_code == 200, r.text
        return r.json()

    return mod, post


def task(post):
    post("tasks", "owner", title="gate fixture", grade="S", project="demo", eta=1)
    post("heartbeat", projects=["demo"], routes={"default": "demo"})


def claim(post):
    return post("claim", projects=["demo"])


def test_claim_and_close_are_mutually_exclusive(tmp_path, monkeypatch):
    mod, post = api(tmp_path, monkeypatch)
    task(post)
    barrier = Barrier(2)

    def close():
        barrier.wait()
        try:
            release_admission.set_gate(tmp_path, DIGEST, close=True)
            return True
        except ValueError as exc:
            assert "Active lease" in str(exc)
            return False

    def take():
        barrier.wait()
        return claim(post)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(close), pool.submit(take)
        closed, job = a.result(timeout=15), b.result(timeout=15)
    assert closed != bool(job)
    with mod.db() as q:
        assert bool(q("select 1 from runs where lease is not null").fetchone()) == bool(job)
        assert release_admission.view(q)["closed"] == closed
    if closed:
        assert claim(post) is None
        release_admission.set_gate(tmp_path, DIGEST, close=False)
        assert claim(post)
    else:
        assert release_admission.read(tmp_path) is None


def test_gate_persists_across_restart_and_only_holder_reopens(tmp_path, monkeypatch):
    _, post = api(tmp_path, monkeypatch)
    task(post)
    release_admission.set_gate(tmp_path, DIGEST, close=True)
    _, restarted = api(tmp_path, monkeypatch)
    assert restarted("state", "owner")["release_admission"] == {"protocol": 1, "closed": True}
    assert claim(restarted) is None
    with pytest.raises(ValueError, match="holds admission"):
        release_admission.set_gate(tmp_path, OTHER, close=True, resume=True)
    with pytest.raises(ValueError, match="does not hold"):
        release_admission.set_gate(tmp_path, OTHER, close=False)
    release_admission.set_gate(tmp_path, DIGEST, close=True, resume=True)
    release_admission.set_gate(tmp_path, DIGEST, close=False)
    assert claim(restarted)


def test_unsupported_old_database_cannot_fake_support(tmp_path):
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("create table runs(lease)")
    with pytest.raises(ValueError, match="does not support"):
        release_admission.set_gate(tmp_path, DIGEST, close=True)
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert not db.execute("select 1 from sqlite_master where name='release_admission'").fetchone()


def test_claim_rejects_both_regular_and_web_during_freeze(tmp_path, monkeypatch):
    _, post = api(tmp_path, monkeypatch)
    task(post)
    release_admission.set_gate(tmp_path, DIGEST, close=True)
    assert post("claim", projects=["demo"]) is None
    assert post("claim/web", projects=["demo"]) is None
    release_admission.set_gate(tmp_path, DIGEST, close=False)
    assert claim(post)


def test_release_recovery_only_matching_healthy_image(lab, monkeypatch):
    # This imported fixture exercises the real local controller with a mocked
    # Compose switch (no real pilot access).
    import release_pilot as release
    folder, data, digest = lab
    release_admission.set_gate(data, digest, close=True)
    with monkeypatch.context() as other:
        other.setattr(release, "identity", lambda *a, **k: OTHER)
        with pytest.raises(ValueError, match="different release"):
            release.apply(*lab, recover=True)
    assert release_admission.read(data) == digest
    release.apply(*lab, recover=True)
    assert release_admission.read(data) is None


from test_release_pilot import lab  # noqa: E402,F401
