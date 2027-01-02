"""Rehearse a two-worker lease fault and SQLite/evidence backup restore in private temp space.

Uses the real FastAPI app with an isolated data directory. No network or model call.
Outputs a JSON receipt; exit status is non-zero when any drill assertion fails.
"""

import importlib.util
import json
import os
from pathlib import Path
import secrets
import tempfile
import time

from fastapi.testclient import TestClient
from verify_restore import rehearse


def drill():
    with tempfile.TemporaryDirectory() as data:
        root = Path(data)
        identities = [
            "owner", "member", "viewer", "coordinator", "reviewer",
            "worker:a", "worker:b",
        ]
        team = {name: secrets.token_urlsafe(24) for name in identities}
        (root / "team.json").write_text(json.dumps(team))
        previous = {
            key: os.environ.get(key)
            for key in (
                "DATA", "RUNLOOM_LEASE_TTL", "RUNLOOM_HEARTBEAT_INTERVAL",
                "RUNLOOM_MAX_ATTEMPTS", "RUNLOOM_OPERATOR", "RUNLOOM_WEB_ONLY",
            )
        }
        os.environ.update(
            DATA=str(root),
            RUNLOOM_LEASE_TTL="1",
            RUNLOOM_HEARTBEAT_INTERVAL="1",
            RUNLOOM_MAX_ATTEMPTS="2",
            RUNLOOM_OPERATOR="0",
            RUNLOOM_WEB_ONLY="0",
        )
        try:
            spec = importlib.util.spec_from_file_location(
                "fault_recovery_app", Path(__file__).with_name("app.py")
            )
            app = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(app)
            client = TestClient(app.app)

            def post(path, actor="owner", code=200, **body):
                response = client.post(
                    "/api/" + path,
                    json=body,
                    headers={"Authorization": "Bearer " + app.team[actor]},
                )
                assert response.status_code == code, (path, response.text)
                return response.json()

            routes = {
                "default": "develop",
                "review": "review",
                "evidence": "evidence",
            }
            for name in ("worker:a", "worker:b"):
                post("heartbeat", name, projects=["alpha"], routes=routes)
            post(
                "tasks", "owner", title="fault recovery drill",
                project="alpha", grade="S", eta=10,
            )
            first = post("claim", "worker:a", projects=["alpha"])
            assert first and first["phase"] == "develop", first

            # Host A stops renewing: its lease expires and is fenced.
            time.sleep(1.3)
            app.sweep_leases()
            post(
                "heartbeat", "worker:a", code=409,
                projects=["alpha"], routes=routes,
                run=first["run"], lease=first["lease"],
            )
            post("heartbeat", "worker:b", projects=["alpha"], routes=routes)
            second = post("claim", "worker:b", projects=["alpha"])
            assert second and second["run"] == first["run"], second
            assert second["lease"] != first["lease"], "old lease token must be fenced"
            assert second["phase"] == "develop", second

            # Host B also disappears: the second expiry escalates to the owner.
            time.sleep(1.3)
            app.sweep_leases()
            state = post("state", "owner")
            pending = [d for d in state["decisions"] if d["run"] == first["run"]]
            assert len(pending) == 1, pending
            assert pending[0]["target"] == "develop", pending[0]
            task = next(t for t in state["tasks"] if t["run"] == first["run"])
            assert task["status"] == "awaiting_decision", task

            # Evidence fixture for the archived failure and backup restore drill.
            evidence = root / "runs" / second["run"]
            evidence.mkdir(parents=True, exist_ok=False)
            (evidence / "TASK.md").write_text("fault recovery drill task\n")
            restored = rehearse(root / "state.db", root / "runs")
            assert restored["ok"] and restored["runs"] == 1, restored

            return dict(
                ok=True,
                run=second["run"],
                lease_fenced=True,
                escalated_target=pending[0]["target"],
                task_status=task["status"],
                restore=restored,
            )
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    print(json.dumps(drill(), ensure_ascii=False, indent=2))
