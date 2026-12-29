"""Fresh actual API container with a synthetic, operator-owned route policy."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

from verify_api_image import run


def smoke(image):
    name = "runloom-route-smoke-" + uuid.uuid4().hex[:12]
    routes = {"default": "fixture-dev", "review": "fixture-review"}
    with tempfile.TemporaryDirectory(prefix="runloom-route-fixture-") as directory:
        (Path(directory) / "trusted-routes.json").write_text(
            json.dumps(dict(version=1, mode="server-pinned", workers={"worker": routes}))
        )
        started = False
        try:
            run(
                "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::8000",
                "--mount", f"type=bind,source={directory},target=/data", image,
            )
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
                raise AssertionError("Actual strict route API container did not start")

            team = json.loads(run("exec", name, "cat", "/data/team.json"))

            def post(op, actor="worker", code=200, **body):
                request = urllib.request.Request(
                    base + "/api/" + op,
                    data=json.dumps(body).encode(),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + team[actor],
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(request, timeout=3) as response:
                        assert response.status == code
                        return json.load(response)
                except urllib.error.HTTPError as error:
                    assert error.code == code
                    return json.load(error)

            post("tasks", "owner", title="isolated fixture", project="demo", grade="S", eta=1)
            post("heartbeat", code=409, projects=["demo"], routes={"default": "unapproved"})
            assert post("claim", projects=["demo"]) is None
            post("heartbeat", projects=["demo"], routes=routes)
            job = post("claim", projects=["demo"])
            assert job["model"] == "fixture-dev" and job["route_authority"] == "server-pinned"
            result = dict(run=job["run"], lease=job["lease"], session="fixture",
                          verdict="PASS", report="manual fixture", delivery="c" * 32)
            post("result", code=409, model="unapproved", **result)
            assert post("result", model="fixture-dev", **result)
            assert post("result", model="fixture-dev", **result)
            history = post("state", "owner")["runs"][0]["history"]
            assert len(history) == 1 and history[0]["route_authority"] == "server-pinned"
            print("Actual API image: rejected spoofed routes/result, authorized claim, pinned receipt replay passed")
        finally:
            if started:
                subprocess.run(["docker", "rm", "-f", name], check=True, capture_output=True)


if __name__ == "__main__":
    smoke(sys.argv[1])
