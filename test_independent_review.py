"""Server-held independent review evidence gates project approvals."""

import importlib.util
import json
from pathlib import Path
import sqlite3
from fastapi.testclient import TestClient
import pytest


@pytest.fixture()
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "review_lab", Path(__file__).with_name("app.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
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

    post("projects/save", name="alpha", worker=None, paused=False, version=0)
    post("projects/save", name="beta", worker=None, paused=False, version=0)
    post("tasks", title="alpha task", project="alpha", grade="S", eta=1)
    post("heartbeat", "worker", projects=["alpha"], routes={"default": "m"})
    job = post("claim", "worker", projects=["alpha"])
    run = job["run"]
    now = "2027-01-02T00:00:00+00:00"
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(
            "insert into decisions values('d1',?, 'check','done',null,?)", (run, now)
        )
        db.execute("update tasks set status='awaiting_decision' where run=?", (run,))
        db.commit()
    return post, run, module


def test_independent_review_gate_and_cross_project_checks(board):
    post, run, _ = board
    post("reviews/policy", project="alpha", required=True)
    post("reviews/policy", "member", 403, project="alpha", required=True)
    # Without external evidence, the decision cannot be approved.
    post("decisions/d1/resolve", choice="approve", code=409)
    # Reviewer role is separate from worker/owner.
    post("reviews/submit", "owner", 403, run=run, phase="develop",
         verdict="PASS", report="ok", model="external")
    post("reviews/submit", "worker", 403, run=run, phase="develop",
         verdict="PASS", report="ok", model="external")
    created = post("reviews/submit", "reviewer", run=run, phase="develop",
                   verdict="PASS", report="独立复核通过 token=abc", model="external/x")
    assert created["id"] and len(created["digest"]) == 64
    # Scope and version rejections do not consume the decision.
    post("decisions/d1/resolve", choice="approve", project="beta", code=409)
    post("decisions/d1/resolve", choice="approve", run="other", code=409)
    state = post("runs/" + run, verb="GET")
    assert state["reviews"][0]["verdict"] == "PASS"
    assert "token=abc" not in state["reviews"][0]["report"]
    post("decisions/d1/resolve", choice="approve", project="alpha")
    post("decisions/d1/resolve", choice="approve", code=409)


def test_stale_open_decision_rejected(board):
    post, run, module = board
    now = "2027-01-02T00:00:00+00:00"
    with sqlite3.connect(module.root / "state.db") as db:
        db.execute(
            "insert into decisions values('d2',?, 'second','done',null,?)",
            (run, now),
        )
        db.commit()
    post("reviews/policy", project="alpha", required=True)
    post("reviews/submit", "reviewer", run=run, phase="develop",
         verdict="PASS", report="ok", model="external")
    post("decisions/d1/resolve", choice="approve", code=409)
    post("decisions/d2/resolve", choice="approve")


def test_review_report_and_phase_validation(board):
    post, run, _ = board
    post("reviews/submit", "reviewer", 409, run=run, phase="review",
         verdict="PASS", report="ok", model="external")
    post("reviews/submit", "reviewer", 422, run=run, phase="develop",
         verdict="UNKNOWN", report="ok", model="external")
    post("reviews/submit", "reviewer", 404, run="missing", phase="develop",
         verdict="PASS", report="ok", model="external")
    post("reviews/submit", "reviewer", 422, run=run, phase="develop",
         verdict="PASS", report="", model="external")
    ok = post("reviews/submit", "reviewer", run=run, phase="develop",
              verdict="PARTIAL", report="need more", model="external")
    again = post("reviews/submit", "reviewer", run=run, phase="develop",
                 verdict="PARTIAL", report="need more", model="external")
    assert ok == again
