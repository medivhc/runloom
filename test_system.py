import tempfile
import os
import sys
import json
import subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from worker import execute, git


def test_system(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path / "state"))
    import app

    client = TestClient(app.app)

    def post(path, role="owner", code=200, **kw):
        res = client.post(
            "/api/" + path,
            json=kw,
            headers={"Authorization": "Bearer " + app.team[role]},
        )
        assert res.status_code == code, res.text
        return res.json()

    def add(title, dep=None, grade="S", role="member", code=200):
        return post(
            "tasks",
            role,
            code,
            title=title,
            project="core",
            grade=grade,
            eta=10,
            dep=dep,
        )

    add("denied", role="viewer", code=403)
    i = add("first")
    j = add("second", grade="L")
    k = add("third", dep=i)
    post("queue/order", "member", 403, task_ids=[k, j, i])
    post("queue/order", before=[i, j, k], task_ids=[k, j, i])
    post("ingest/demo", queue_order=[])
    assert [x["id"] for x in post("queue")] == [k, j, i]
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.email", "test@example.org")
    git(repo, "config", "user.name", "Test")
    git(repo, "commit", "--allow-empty", "-m", "init")
    adapter = tmp_path / "adapter.py"
    adapter.write_text("""import sys,json
s=sys.stdin.read()
if '阶段 develop ' in s:open('result.txt','w').write('test')
print(json.dumps({'verdict':'CHANGES_REQUESTED' if '阶段 review ' in s else 'PASS','report':'fixture\\nTRIAGE: open=0'}))
""")
    cfg = {
        "projects": {"core": repo},
        "routes": {
            p: {"model": p, "command": [sys.executable, str(adapter)]}
            for p in ("default", "contract-review", "review", "re-verify")
        },
    }

    post("heartbeat", "worker", projects=["core"], routes={p: p for p in cfg["routes"]})

    def claim(_=None):
        return post("claim", "worker", projects=["core"])

    for phase in app.chain("L"):
        with ThreadPoolExecutor(2) as pool:
            jobs = list(filter(bool, pool.map(claim, range(2))))
        assert len(jobs) == 1
        job = jobs[0]
        assert job["task"]["id"] == j and job["phase"] == phase
        result = execute(job, cfg, tmp_path / "runs")
        assert result["verdict"] != "BLOCKED", result
        if phase == "contract-review":
            post("result", "worker", 409, **dict(result, model="default"))
        post("result", "worker", **result)
        post("result", "worker", 409, **result)
        if phase in ("contract-review", "evidence"):
            d = post("state")["decisions"][0]
            path = "decisions/" + d["id"] + "/resolve"
            post(path, "member", 403, choice="approve")
            post(path, choice="approve")
            post(path, "owner", 409, choice="approve")
    assert not (repo / "result.txt").exists()
    assert claim()["task"]["id"] == i
    job = next(r for r in post("state")["runs"] if r["phase"] == "develop")
    post("recover", id=job["id"], started=job["started"], confirmed=True)
    assert not claim()
    post(
        "decisions/" + post("state")["decisions"][0]["id"] + "/resolve",
        choice="approve",
    )
    job = claim()
    assert job["task"]["id"] == i
    for phase in app.chain("S"):
        assert phase == job["phase"]
        post("result", "worker", **execute(job, cfg, tmp_path / "runs"))
        if phase != "evidence":
            job = claim()
    post(
        "decisions/" + post("state")["decisions"][0]["id"] + "/resolve",
        choice="approve",
    )
    assert claim()["task"]["id"] == k
