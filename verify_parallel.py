"""Run real local suites under separate project leases; never submit synthetic verdicts."""

import os
import tempfile
from pathlib import Path
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient
from worker import git
import web_cases


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        os.environ.update(
            DATA=tmp,
            RUNLOOM_OPERATOR="0",
            RUNLOOM_WEB_ONLY="0",
            RUNLOOM_LEASE_TTL="240",
        )
        import app

        app.team["worker:b"] = "temporary-fixture"
        projects = {
            "Runloom": ("worker", Path.cwd()),
            "nexus-next": (
                "worker:b",
                Path(os.getenv("NEXUS_REPO", "../nexus-next")).resolve(),
            ),
        }
        with TestClient(app.app) as client:

            def post(path, role="owner", **body):
                reply = client.post(
                    "/api/" + path,
                    json=body,
                    headers={"Authorization": "Bearer " + app.team[role]},
                )
                reply.raise_for_status()
                return reply.json()

            for name, (role, source) in projects.items():
                post("projects/save", name=name, worker=role, version=0, paused=False)
                post(
                    "tasks", project=name, title="parallel local test", grade="S", eta=5
                )
                git(root, "clone", "-q", "--no-local", str(source), name)
            sync = Barrier(2, timeout=30)

            def run(name):
                role, _ = projects[name]
                post(
                    "heartbeat",
                    role,
                    projects=list(projects),
                    routes={"default": "local-suite"},
                )
                job = post("claim", role, projects=list(projects))
                assert job["task"]["project"] == name
                directory = root / name
                log = root / (name + ".log")
                sync.wait()
                start = time.monotonic()
                if name == "Runloom":
                    env = {
                        k: v
                        for k, v in os.environ.items()
                        if k in ("HOME", "PATH", "LANG")
                    }
                    with log.open("w") as f:
                        subprocess.run(
                            [sys.executable, "-m", "pytest", "-q"],
                            cwd=directory,
                            env=env,
                            stdout=f,
                            stderr=subprocess.STDOUT,
                            check=True,
                            timeout=180,
                        )
                    summary = log.read_text().strip().splitlines()[-1]
                else:
                    summary = str(web_cases.gate(directory, log)) + " Node tests passed"
                end = time.monotonic()
                return dict(
                    project=name,
                    worker=role,
                    commit=git(directory, "rev-parse", "HEAD").strip(),
                    run=job["run"],
                    start=start,
                    end=end,
                    summary=summary,
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                reports = list(pool.map(run, projects))
            overlap = min(x["end"] for x in reports) - max(x["start"] for x in reports)
            assert overlap > 0 and len(set(x["run"] for x in reports)) == 2
            assert sum(bool(a["run"]) for a in post("state")["agents"]) == 2
            print(
                json.dumps(
                    dict(
                        isolated=True, overlap_seconds=round(overlap, 2), checks=reports
                    ),
                    indent=2,
                )
            )


if __name__ == "__main__":
    main()
