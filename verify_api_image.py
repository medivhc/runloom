"""Temporary local container smoke of the actual release Dockerfile."""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid


def run(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def smoke(image):
    name = "runloom-api-smoke-" + uuid.uuid4().hex[:12]
    started = False
    try:
        run("run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::8000", image)
        started = True
        port = run("port", name, "8000/tcp").splitlines()[0].rsplit(":", 1)[1]
        base = "http://127.0.0.1:" + port
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(base + "/", timeout=2) as response:
                    assert response.status == 200
                break
            except (OSError, urllib.error.URLError):
                time.sleep(0.25)
        else:
            raise AssertionError("Actual API container did not start")
        token = json.loads(run("exec", name, "cat", "/data/team.json"))["owner"]
        request = urllib.request.Request(
            base + "/api/state?limit=10",
            headers={"Authorization": "Bearer " + token},
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            state = json.load(response)
        assert state["actor"] == "owner" and state["history_page"]["limit"] == 10
        print("Actual Dockerfile API: loopback HTTP, owner auth, history projection passed")
    finally:
        if started:
            subprocess.run(
                ["docker", "rm", "-f", name], check=True, capture_output=True
            )


if __name__ == "__main__":
    smoke(sys.argv[1])
