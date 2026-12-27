"""Kill a real Python sender with an unacknowledged receipt; resume on fresh worker."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import delivery
import worker
from test_evolution import board


@pytest.mark.parametrize("committed", [True, False])
def test_restart_after_lost_reply(board, tmp_path, monkeypatch, committed):
    monkeypatch.chdir(tmp_path)
    board("heartbeat", "worker", projects=["demo"], routes={"default": "fixture"})
    board("tasks", project="demo", title="delivery", grade="S", eta=5)
    job = board("claim", "worker", projects=["demo"])
    root = tmp_path / "runs" / job["run"]
    root.mkdir(parents=True)
    result = dict(
        run=job["run"],
        lease=job["lease"],
        session="one",
        report="report",
        verdict="PASS",
        model="fixture",
    )
    (root / "fixture.json").write_text(json.dumps([job, result]))
    code = """
from pathlib import Path
import delivery,json,time
folder=Path.cwd()
j,r=json.loads((folder/"fixture.json").read_text())
delivery.stage(folder,j,r,"local")
while True:time.sleep(1)
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(Path(worker.__file__).parent)),
    )
    path = root / "pending.json"
    try:
        for _ in range(200):
            if path.exists():
                break
            time.sleep(0.02)
        body = json.loads(path.read_bytes())["body"]
        assert path.stat().st_mode & 0o077 == 0
        if committed:
            board("result", "worker", **body)
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=5)
    assert proc.returncode == -signal.SIGKILL

    def post(op, payload):
        if op == "claim":
            raise StopIteration
        return board(op, "worker", **payload)

    monkeypatch.setattr(
        worker,
        "cfg",
        dict(
            url="local",
            projects={"demo": "."},
            routes={"default": {"model": "fixture"}},
        ),
        raising=False,
    )
    monkeypatch.setattr(worker, "call", post)
    monkeypatch.setattr(
        worker, "execute", lambda *_: pytest.fail("adapter re-executed")
    )
    with pytest.raises(StopIteration):
        worker.serve()
    assert not path.exists()
    assert (root / "develop-report.md").read_text() == "report"
    board("result", "worker", 409, **dict(body, report="tampered"))
    run = board("state")["runs"][0]
    assert run["phase"] == "review" and len(run["history"]) == 1
    assert body["lease"] not in json.dumps(run)


def test_delivery_rejects_changed_target(tmp_path):
    packet = delivery.stage(
        tmp_path, {"phase": "review"}, dict(verdict="PASS", report="ok"), "original"
    )
    with pytest.raises(ValueError):
        delivery.send(
            packet, "different", worker.files, lambda *_: pytest.fail("wrong target")
        )
