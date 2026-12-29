"""Exercise the actual approval/rollback controller using disposable offline Docker slots."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4
import release_pilot as release


class InjectedFailure(RuntimeError):
    pass


def rehearse(previous: str, candidate: str) -> dict:
    if os.getuid() == 0:
        raise ValueError("Run rehearsal as a non-root host user")
    if previous == candidate:
        raise ValueError("Need two distinct local images")
    for image in (previous, candidate):
        release.check_image(image)
    slot = "rl-rehearsal-" + uuid4().hex
    events = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data = root / "data"
        data.mkdir()
        folder = root / "review"
        docker = release.docker
        running = False

        def identity(path, require_healthy=True):
            if path != data:
                raise ValueError("Unexpected data path")
            return docker("inspect", slot, "--format", "{{.Image}}")

        def up(image):
            nonlocal running
            if running:
                docker("rm", "-f", slot)
                running = False
            docker(
                "run",
                "-d",
                "--name",
                slot,
                "--pull=never",
                "--network=none",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                "--read-only",
                f"--user={os.getuid()}:{os.getgid()}",
                "--memory=256m",
                "--pids-limit=80",
                "--tmpfs",
                "/tmp:size=16m,noexec,nosuid,nodev",
                "-v",
                f"{data}:/data",
                "-e",
                "RUNLOOM_OPERATOR=0",
                image,
            )
            running = True
            if identity(data) != image:
                raise ValueError("Unexpected slot image")
            for _ in range(30):
                try:
                    docker(
                        "exec",
                        slot,
                        "python",
                        "-c",
                        "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/static/boot.js',timeout=2)",
                    )
                    break
                except release.subprocess.CalledProcessError:
                    time.sleep(0.3)
            else:
                raise RuntimeError("Offline API failed to start")

        def request(path, body=None, actor="owner"):
            code = """import json,sys,urllib.request as u
token=json.load(open('/data/team.json'))[sys.argv[3]]
data=json.loads(sys.argv[2])
req=u.Request('http://127.0.0.1:8000/api/'+sys.argv[1],headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'},data=json.dumps(data).encode() if data is not None else None)
print(json.dumps(json.load(u.urlopen(req,timeout=3))))
"""
            return json.loads(
                docker("exec", slot, "python", "-c", code, path, json.dumps(body), actor)
            )

        def state_ids():
            return [item["id"] for item in request("state")["tasks"]]

        def create(title):
            return request("tasks", dict(title=title, project="demo", grade="S", eta=1))

        def verify_admission(closed):
            assert request("state")["release_admission"] == {"protocol": 1, "closed": closed}
            if closed:
                request("heartbeat", dict(projects=["demo"], routes={"default":"fixture"}), "worker")
                assert request("claim", {"projects":["demo"]}, "worker") is None

        def switch(folder, image, path):
            if path != data:
                raise ValueError("Refusing non-test switch")
            up(image)
            if first not in state_ids():
                raise RuntimeError("Missing baseline task")
            verify_admission(True)
            if image == candidate:
                events.append(create("candidate write"))
                raise InjectedFailure("Simulated post-switch probe failure")


        # Stage the offline preflight first so only one disposable container
        # needs disk space at any time. Bind the checked image to the manifest.
        release.test_candidate(candidate)

        def checked(image):
            if image != candidate:
                raise ValueError("Preflight image changed")

        try:
            up(previous)
            first = create("baseline write")
            events.append(first)
            owner = json.loads((data / "team.json").read_text())["owner"]
            # Each slot is real. Only the Compose transport, identity lookup and
            # owner input are replaced so the test cannot control the pilot.
            with (
                patch.object(release, "identity", identity),
                patch.object(release, "test_candidate", checked),
                patch.object(release, "switch", switch),
                patch.object(release, "verify_api_admission", verify_admission),
                patch.object(release.getpass, "getpass", lambda _: owner),
            ):
                digest = release.stage(folder, candidate, data)
                try:
                    release.apply(folder, data, digest)
                except InjectedFailure:
                    pass
                else:
                    raise RuntimeError("Expected injected failure")
            journal = [
                json.loads(line)["event"]
                for line in (folder / "events.jsonl").read_text().splitlines()
            ]
            with closing(
                sqlite3.connect((folder / "before.db").as_uri() + "?mode=ro", uri=True)
            ) as backup:
                original = backup.execute("select id from tasks").fetchall()
            if (
                journal[-3:] != ["switch_failed", "rolled_back", "admission_opened"]
                or identity(data) != previous
                or len(events) != 2
                or state_ids() != events
                or original != [(first,)]
            ):
                raise RuntimeError("Rollback or persisted task verification failed")
            verify_admission(False)
            request("heartbeat", dict(projects=["demo"], routes={"default":"fixture"}), "worker")
            job = request("claim", {"projects":["demo"]}, "worker")
            assert job and job["task"]["id"] == first
            return dict(
                previous=previous,
                candidate=candidate,
                events=journal,
                restored_image=True,
                offline=True,
                backup_tasks=1,
                retained_tasks=2,
                claim_fenced_during_switch=True,
                claim_reopened_after_rollback=True,
                fault="injected after candidate write",
                transport="isolated Docker, no production Compose",
            )
        finally:
            if running:
                docker("rm", "-f", slot)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--candidate", required=True)
    print(json.dumps(rehearse(**vars(parser.parse_args())), indent=2))
