"""Local process smoke test using a synthetic adapter, real HTTP, and isolated Git."""

import json
import os
from pathlib import Path
import socket
import subprocess as sp
import sys
import tempfile
import time
import httpx

ROOT = Path(__file__).resolve().parent


def wait(check, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(0.25)
    raise TimeoutError(check)


def exercise(directory, url):
    def team_ready():
        try:
            return httpx.get(url, trust_env=False, timeout=0.5).is_success
        except httpx.TransportError:
            return False

    wait(team_ready)
    team = json.loads((directory / "team.json").read_text())

    def post(path, **data):
        r = httpx.post(
            url + "/api/" + path,
            headers={"Authorization": "Bearer " + team["owner"]},
            json=data,
            trust_env=False,
        )
        r.raise_for_status()
        return r.json()

    def agent():
        return post("state")["agents"][0]

    repo = directory / "repo"
    repo.mkdir()
    for args in [
        ["init", "-q"],
        ["config", "user.name", "Test"],
        ["config", "user.email", "test@example.org"],
        ["commit", "--allow-empty", "-qm", "init"],
    ]:
        sp.run(["git", *args], cwd=repo, check=True)
    adapter = directory / "fixture.py"
    adapter.write_text("""import sys,time,json
from pathlib import Path
s=sys.stdin.read()
if '阶段 develop ' in s:
    time.sleep(14)
    Path('sample.txt').write_text('sample')
print(json.dumps({'verdict':'PASS','report':'test fixture\\nTRIAGE: open=0'}))
""")
    cfg = directory / "worker.json"
    cfg.write_text(
        json.dumps(
            dict(
                url=url,
                token=team["worker"],
                projects={"demo": str(repo)},
                routes={
                    "review": {
                        "model": "review",
                        "command": [sys.executable, str(adapter)],
                    },
                    "default": {
                        "model": "fixture",
                        "command": [sys.executable, str(adapter)],
                    },
                },
            )
        )
    )
    post("tasks", project="demo", grade="S", eta=2, title="process test")
    proc = sp.Popen(
        [sys.executable, ROOT / "worker.py", cfg],
        cwd=directory,
        env={**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"},
    )
    try:
        run = wait(lambda: agent()["run"])
        post("agents/pause", name="worker", paused=True)
        wait(lambda: agent()["age"] >= 5)
        wait(lambda: agent()["age"] <= 2)
        assert agent()["run"] == run
        wait(lambda: not agent()["run"])
        assert agent()["paused"] and post("state")["runs"][0]["phase"] == "review"
        post("agents/pause", name="worker", paused=False)
        wait(lambda: post("state")["decisions"])
        phases = [h["phase"] for h in post("state")["runs"][0]["history"]]
        assert phases == ["develop", "review", "evidence"], phases
        assert not (repo / "sample.txt").exists()
        print("Worker heartbeat, pause, resume, and evidence approval gate passed")
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = sp.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app:app",
                "--fd",
                str(sock.fileno()),
                "--log-level",
                "warning",
            ],
            pass_fds=(sock.fileno(),),
            cwd=ROOT,
            env=dict(os.environ, DATA=tmp),
        )
        try:
            exercise(Path(tmp), f"http://127.0.0.1:{sock.getsockname()[1]}")
        finally:
            server.terminate()
            server.wait(timeout=10)
