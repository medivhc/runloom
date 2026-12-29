"""No pilot credentials, live writes, external HTTP calls or real clock waits."""

from contextlib import closing
from datetime import datetime, timezone
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from urllib.error import HTTPError

from fastapi.testclient import TestClient
import pytest

import go_review
from self_scope import PROJECT, WORKER
import verify_endurance as monitor
import verify_pilot_health as pilot
from web_policy import policy

REQUIRED = {WORKER: PROJECT}
SCOPE = dict(revision="a" * 40, stamp="b" * 64, files=["ledger.py"])
ROUTES = {
    "default": go_review.route,
    "review": go_review.alternate,
    "re-verify": go_review.alternate,
    "contract-review": go_review.alternate,
}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    monkeypatch.setenv("RUNLOOM_DATA", str(tmp_path))
    monkeypatch.setenv("RUNLOOM_WEB_ONLY", "1")
    monkeypatch.setenv("RUNLOOM_LEASE_TTL", "30")
    monkeypatch.setenv("RUNLOOM_OPERATOR", "0")
    monkeypatch.setattr(monitor, "http_probe", lambda port: None)
    spec = importlib.util.spec_from_file_location(
        "dual_lab", Path(__file__).with_name("app.py")
    )
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    app.team[WORKER] = "fixture-only"
    app.team["worker:quality"] = "test-quality"
    with TestClient(app.app) as client:

        def post(actor, endpoint, **body):
            r = client.post(
                "/api/" + endpoint,
                json=body,
                headers={"Authorization": "Bearer " + app.team[actor]},
            )
            r.raise_for_status()
            return r.json()

        post(
            "worker",
            "heartbeat",
            projects=[policy["project"]],
            routes={"default": go_review.route},
        )
        post("coordinator", "agent/report", go_project=policy["project"])
        post(WORKER, "heartbeat", projects=[PROJECT], routes=ROUTES, self_scope=SCOPE)
        post(
            "owner",
            "projects/save",
            name=PROJECT,
            worker=WORKER,
            version=0,
            paused=False,
        )
        post(
            "worker:quality",
            "heartbeat",
            projects=["Demo"],
            routes={"default": "local"},
        )
        post(
            "owner",
            "projects/save",
            name="Demo",
            worker="worker:quality",
            version=0,
            paused=False,
        )
        calls = []

        def local(req, timeout):
            calls.append(req.selector)
            if req.selector == "/api/claim":
                assert json.loads(req.data) == {"projects": []}
            else:
                assert req.selector == "/api/state"
            r = client.post(
                req.selector, content=req.data, headers=dict(req.header_items())
            )
            if r.status_code != 200:
                raise HTTPError(req.full_url, r.status_code, "test response", {}, None)
            return io.BytesIO(r.content)

        monkeypatch.setattr(
            pilot, "build_opener", lambda *_: SimpleNamespace(open=local)
        )
        db = tmp_path / "state.db"
        yield db, calls
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("select count(*) from runs").fetchone()[0] == 0


def test_extra_worker_uses_the_configured_pilot_api(lab, capsys):
    db, calls = lab
    pilot.check(workers=REQUIRED)
    data = json.loads(capsys.readouterr().out)
    assert calls == ["/api/claim", "/api/state"]
    assert data["legacy_claim"] == "denied"
    assert data["required_workers"] == REQUIRED
    assert data["worker_checks"][WORKER]["status"] == "ok"
    assert monitor.probe(db, 8080, workers=REQUIRED)["ok"]
    assert "fixture-only" not in json.dumps(data)


@pytest.mark.parametrize(
    "change,status",
    [
        ("update agents set seen=seen-200 where name='worker:runloom'", "offline"),
        ("update agents set seen=null where name='worker:runloom'", "no_heartbeat"),
        ("update agents set paused=1 where name='worker:runloom'", "worker_paused"),
        ("update projects set paused=1", "project_paused"),
        ("update projects set worker='worker'", "not_bound"),
        ("delete from projects", "not_bound"),
        (
            "update agents set projects='[]' where name='worker:runloom'",
            "project_mismatch",
        ),
        ("update agents set routes='{}' where name='worker:runloom'", "route_mismatch"),
        ("delete from self_scope", "invalid_self_scope"),
    ],
)
def test_secondary_failure_cannot_be_hidden_by_default_worker(
    lab, change, status, capsys
):
    db, _ = lab
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(change)
    assert monitor.probe(db, 8080)["ok"]
    pilot.check()
    assert "worker_checks" not in json.loads(capsys.readouterr().out)
    sample = monitor.probe(db, 8080, workers=REQUIRED)
    assert not sample["ok"]
    assert sample["worker_checks"][WORKER]["status"] == status
    with pytest.raises(SystemExit, match=status):
        pilot.check(workers=REQUIRED)


def test_ttl_and_future_worker_clock(lab, monkeypatch):
    db, _ = lab
    monkeypatch.setenv("RUNLOOM_LEASE_TTL", "45")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "update operators set seen=?",
            (datetime.fromtimestamp(2000, timezone.utc).isoformat(),),
        )
        conn.execute("update agents set seen=2000")
    for now, ok in ((2044, True), (2045, False), (1999, False)):
        with monkeypatch.context() as m:
            m.setattr(monitor.time, "time", lambda: now)
            row = monitor.probe(db, 8080, workers=REQUIRED)
        assert row["ok"] is ok
        assert (row["worker_checks"][WORKER]["status"] == "ok") is ok


def test_separate_log_and_recovery(lab, tmp_path, monkeypatch):
    db, _ = lab
    path = tmp_path / "availability.jsonl"

    def observe(workers):
        return monitor.observe(path, db, 8080, 0, 60, workers=workers)

    with monkeypatch.context() as m:

        def offline(_):
            raise OSError("never put this sensitive body in a log")

        m.setattr(monitor, "http_probe", offline)
        assert not observe(REQUIRED)["current_ok"]
        row = json.loads(path.read_text())
        assert (
            row["required_workers"] == REQUIRED and "sensitive" not in path.read_text()
        )
    resumed = observe(REQUIRED)
    assert (
        resumed["current_ok"]
        and resumed["failures"] == 1
        and resumed["current_seconds"] == 0
    )
    saved = path.read_bytes()
    for workers in ({}, {"worker:other": "Demo"}):
        with pytest.raises(ValueError, match="scope"):
            observe(workers)
        assert path.read_bytes() == saved


def test_mixed_profiles_never_qualify_one_another(tmp_path):
    path = tmp_path / "availability.jsonl"

    def emit(at, **kw):
        return (
            json.dumps(dict(target="fixture", at=at, interval=300, ok=True) | kw) + "\n"
        )

    dual = dict(
        required_workers=REQUIRED,
        worker_checks={WORKER: dict(status="ok", age=5)},
        worker_age=2,
        planner_age=4,
        integrity=True,
        worker_ttl=30,
    )
    end = 72 * 3600
    path.write_text(
        "".join(emit(t) for t in range(0, end + 1, 300)) + emit(end + 300, **dual)
    )
    first = monitor.summary(path, now=end + 301, workers=REQUIRED)
    assert first["current_ok"] and first["samples"] == 1
    assert not first["historical_passed_24h"] and first["current_seconds"] == 0
    legacy = monitor.summary(path, now=end + 301)
    assert legacy["historical_passed_72h"] and not legacy["current_ok"]
    path.write_text(emit(0, **dual) + emit(300) + emit(600, **dual))
    split = monitor.summary(path, now=605, workers=REQUIRED)
    assert split["longest_seconds"] == 0 and split["excluded"] == 1
    path.write_text("".join(emit(t, **dual) for t in range(0, end + 1, 300)))
    scoped = monitor.summary(path, now=end + 1, workers=REQUIRED)
    assert scoped["current_passed_72h"] and scoped["current_passed_24h"]
    assert not monitor.summary(path, now=end + 1)["historical_passed_24h"]
    cli = subprocess.run(
        [
            sys.executable,
            monitor.__file__,
            "--require-worker",
            "worker:runloom=Runloom",
            "--output",
            path,
            "--summary",
        ],
        check=True,
        text=True,
        capture_output=True,
    )
    assert json.loads(cli.stdout)["historical_passed_72h"]
    for invalid in (
        None,
        {},
        {WORKER: dict(age=30, status="ok")},
        {WORKER: dict(age=1, status="missing")},
    ):
        path.write_text(emit(1, **(dual | dict(worker_checks=invalid))))
        report = monitor.summary(path, now=2, workers=REQUIRED)
        assert report["failures"] == 1 and not report["current_ok"]


@pytest.mark.parametrize(
    "specs",
    [
        ["worker=Runloom"],
        ["worker:runloom=unrelated"],
        ["worker:other=Runloom"],
        ["worker:foo"],
        ["worker:a=Demo", "worker:b=Demo"],
        ["worker:b=A", "worker:b=B"],
    ],
)
def test_invalid_scope_before_touching_any_paths(tmp_path, specs, monkeypatch):
    import argparse

    args = [part for spec in specs for part in ("--require-worker", spec)]
    monkeypatch.setattr(sys, "argv", ["verify", *args])
    with pytest.raises(SystemExit):
        monitor.parse_args(argparse.ArgumentParser())
    assert not list(tmp_path.iterdir())


def test_several_workers_are_all_required(lab, capsys):
    db, _ = lab
    many = REQUIRED | {"worker:quality": "Demo"}
    pilot.check(workers=many)
    details = json.loads(capsys.readouterr().out)["worker_checks"]
    assert details.keys() == many.keys()
    assert monitor.probe(db, 8080, workers=many)["ok"]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("update agents set seen=seen-200 where name='worker:quality'")
    assert monitor.probe(db, 8080, workers=REQUIRED)["ok"]
    row = monitor.probe(db, 8080, workers=many)
    assert (
        not row["ok"] and row["worker_checks"]["worker:quality"]["status"] == "offline"
    )
    with pytest.raises(SystemExit, match="worker:quality .*offline"):
        pilot.check(workers=many)
    missing = {"worker:absent": "Missing"}
    assert (
        monitor.probe(db, 8080, workers=missing)["worker_checks"]["worker:absent"][
            "status"
        ]
        == "missing"
    )
    with pytest.raises(SystemExit, match="missing"):
        pilot.check(workers=missing)


def test_malformed_tail_and_restart_do_not_extend_a_streak(lab, tmp_path):
    db, _ = lab
    path = tmp_path / "dual.jsonl"

    def collect():
        return monitor.observe(path, db, 8080, 0, 60, workers=REQUIRED)

    assert collect()["current_ok"]
    good = json.loads(path.read_text())
    malformed = good.copy()
    del malformed["worker_ttl"]
    with path.open("a") as f:
        f.write(json.dumps(malformed) + "\n")
        f.write(json.dumps(good | {"required_workers": None}) + "\n")
        f.write('{"at":')
    before = monitor.summary(path, workers=REQUIRED)
    assert not before["current_ok"] and before["failures"] == 3
    after = collect()
    assert after["current_ok"] and after["current_seconds"] == 0
    assert after["failures"] == 3 and after["samples"] == 5
    assert len(path.read_bytes().splitlines()) == 5


def test_legacy_log_refuses_dual_append(lab, tmp_path):
    db, _ = lab
    path = tmp_path / "single.jsonl"
    monitor.observe(path, db, 8080, 0, 60)
    saved = path.read_bytes()
    with pytest.raises(ValueError, match="scope"):
        monitor.observe(path, db, 8080, 0, 60, workers=REQUIRED)
    assert path.read_bytes() == saved


@pytest.mark.parametrize(
    "phase",
    [
        "grill",
        "contract-review",
        "develop",
        "review",
        "fix",
        "re-verify",
        "product-review",
        "evidence",
    ],
)
def test_self_phase_route_overrides_match_actual_submission(lab, phase, capsys):
    import submissions

    db, _ = lab
    expected = ROUTES.get(phase, ROUTES["default"])
    wrong = go_review.alternate if expected == go_review.route else go_review.route
    for override in (expected, wrong):
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute(
                "update agents set routes=? where name=?",
                (json.dumps(ROUTES | {phase: override}), WORKER),
            )
            assert submissions.route(conn.execute, WORKER, phase) == override
        sample = monitor.probe(db, 8080, workers=REQUIRED)
        if override == expected:
            assert sample["ok"]
            pilot.check(workers=REQUIRED)
            assert (
                json.loads(capsys.readouterr().out)["worker_checks"][WORKER]["status"]
                == "ok"
            )
        else:
            assert (
                not sample["ok"]
                and sample["worker_checks"][WORKER]["status"] == "route_mismatch"
            )
            with pytest.raises(SystemExit, match="route_mismatch"):
                pilot.check(workers=REQUIRED)
