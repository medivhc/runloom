"""Stage a trusted local image and switch the single-host Compose pilot under owner control."""

import argparse
from contextlib import closing, contextmanager
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import time
from uuid import uuid4

from verify_endurance import http_probe
import release_admission

ROOT = Path(__file__).resolve().parent
IMAGE = re.compile(r"sha256:[a-f0-9]{64}")
FILES = ("compose.yaml", "compose.pilot.yaml")
PILOT = "runloom-runloom-1"

# This probe runs INSIDE old and candidate images. Do not import a new host
# module into an old running image. A local credential must never leave it.
LOOPBACK_HTTP = """
import urllib.error,urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        raise urllib.error.HTTPError(req.full_url,code,'Board redirect rejected',headers,fp)
local_open=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open
"""


def docker(*args, data=None, timeout=90):
    env = dict(os.environ)
    if data:
        env["RUNLOOM_DATA"] = str(data)
    return subprocess.run(
        ["docker", *args],
        cwd=ROOT,
        check=True,
        env=env,
        timeout=timeout,
        capture_output=True,
        text=True,
    ).stdout.strip()


def record(folder: Path, event: str, **fields):
    with (folder / "events.jsonl").open("a") as out:
        out.write(json.dumps(dict(at=time.time(), event=event, **fields)) + "\n")
        out.flush()
        os.fsync(out.fileno())


def identity(data: Path, require_healthy=True) -> str:
    item = json.loads(docker("inspect", PILOT))[0]
    labels = item["Config"]["Labels"]
    if labels.get("com.docker.compose.project") != "runloom" or not any(
        m["Destination"] == "/data" and Path(m["Source"]).resolve() == data
        for m in item["Mounts"]
    ):
        raise ValueError("Unexpected Compose project or data directory")
    if require_healthy and item["State"]["Health"]["Status"] != "healthy":
        raise ValueError("Pilot is not healthy")
    return item["Image"]


def check_image(image: str):
    if (
        not IMAGE.fullmatch(image)
        or docker("image", "inspect", image, "--format", "{{.Id}}") != image
    ):
        raise ValueError("Require a full local Docker image ID")


def test_candidate(image: str):
    check_image(image)
    name = "rl-preflight-" + uuid4().hex
    try:
        docker(
            "run",
            "-d",
            "--name",
            name,
            "--pull",
            "never",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--read-only",
            "--user",
            "1000:1000",
            "--memory",
            "384m",
            "--pids-limit",
            "100",
            "--tmpfs",
            "/data:rw,nosuid,nodev,noexec,size=32m,uid=1000,gid=1000",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,size=16m",
            "-e",
            "RUNLOOM_OPERATOR=0",
            "-e",
            "RUNLOOM_WEB_ONLY=1",
            image,
        )
        # Only ephemeral credentials from this container. Do not mount the production workspace.
        probe = LOOPBACK_HTTP + """
import json,urllib.request
base='http://127.0.0.1:8000'
for path in ('/', '/static/dashboard.css','/static/boot.js'):
    if not local_open(base+path,timeout=3).read(1): raise ValueError()
token=json.load(open('/data/team.json'))['owner']
request=urllib.request.Request(base+'/api/state',headers={'Authorization':'Bearer '+token})
s=json.load(local_open(request,timeout=3))
if s.get('actor')!='owner' or s.get('tasks')!=[]: raise ValueError()
if s.get('release_admission')!={'protocol':1,'closed':False}: raise ValueError('Candidate lacks admission support')
"""
        for i in range(12):
            try:
                docker("exec", name, "python", "-c", probe, timeout=15)
                return
            except subprocess.CalledProcessError:
                if i == 11:
                    raise
                time.sleep(1)
    finally:
        docker("rm", "-f", name)


def config_hash(data: Path) -> str:
    # Hash the rendered model to bind environment overrides without logging their values.
    rendered = docker(
        "compose",
        "-p",
        "runloom",
        "-f",
        FILES[0],
        "-f",
        FILES[1],
        "config",
        "--format",
        "json",
        data=data,
    )
    normalized = json.dumps(json.loads(rendered), sort_keys=True).encode()
    return hashlib.sha256(normalized).hexdigest()


def stage(folder: Path, image: str, data: Path) -> str:
    folder.mkdir(mode=0o700)
    baseline = identity(data)
    check_image(baseline)
    record(folder, "preflight", image=image, baseline=baseline)
    try:
        test_candidate(image)
    except Exception:
        record(folder, "preflight_failed")
        raise
    manifest = dict(
        candidate=image,
        baseline=baseline,
        data=str(data),
        config=config_hash(data),
        nonce=uuid4().hex,
        created=time.time(),
    )
    payload = json.dumps(manifest, sort_keys=True).encode()
    with (folder / "manifest.json").open("xb") as out:
        out.write(payload)
        out.flush()
        os.fsync(out.fileno())
    digest = hashlib.sha256(payload).hexdigest()
    record(folder, "staged", digest=digest)
    return digest


def switch(folder: Path, image: str, data: Path):
    check_image(image)
    tag = "runloom-slot:" + image.split(":")[1]
    docker("tag", image, tag)
    override = folder / (tag.split(":")[1] + ".json")
    override.write_text(json.dumps({"services": {"runloom": {"image": tag}}}))
    docker(
        "compose",
        "-p",
        "runloom",
        "-f",
        FILES[0],
        "-f",
        FILES[1],
        "-f",
        str(override),
        "up",
        "--no-build",
        "--pull",
        "never",
        "-d",
        "--wait",
        "--wait-timeout",
        "60",
        "runloom",
        data=data,
        timeout=120,
    )
    if identity(data) != image:
        raise ValueError("Unexpected running image")
    for _ in range(3):
        http_probe(8080)
        time.sleep(1)


@contextmanager
def maintenance(data: Path):
    with (data / "pilot.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def snapshot(data: Path, folder: Path, *, check_only=False):
    with closing(
        sqlite3.connect((data / "state.db").as_uri() + "?mode=ro", uri=True)
    ) as db:
        if db.execute("select 1 from runs where lease is not null").fetchone():
            raise ValueError("Active lease")
        if check_only:
            return
        path = folder / "before.db"
        path.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(path)) as saved:
            db.backup(saved)
            if saved.execute("pragma integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Invalid SQLite backup")


def verify_api_admission(closed: bool):
    # Verify the executing API, not merely a table left behind by newer code.
    probe = LOOPBACK_HTTP + """
import json,sys,urllib.request
token=json.load(open('/data/team.json'))['owner']
request=urllib.request.Request('http://127.0.0.1:8000/api/state?limit=1',headers={'Authorization':'Bearer '+token})
view=json.load(local_open(request,timeout=3)).get('release_admission')
if view!={'protocol':1,'closed':sys.argv[1]=='true'}: raise ValueError('Running API admission state is unsupported or unexpected')
"""
    docker("exec", PILOT, "python", "-c", probe, str(closed).lower(), timeout=15)


def close_admission(folder, data, digest, *, resume=False):
    release_admission.set_gate(data, digest, close=True, resume=resume)
    record(folder, "admission_closed", digest=digest)


def open_admission(folder, data, digest):
    release_admission.set_gate(data, digest, close=False)
    record(folder, "admission_opened", digest=digest)


def apply(folder: Path, data: Path, digest: str, rollback: bool = False, *, recover=False):
    payload = (folder / "manifest.json").read_bytes()
    manifest = json.loads(payload)
    if (
        hashlib.sha256(payload).hexdigest() != digest
        or manifest["data"] != str(data)
        or manifest["config"] != config_hash(data)
    ):
        raise ValueError("Review digest, target or configuration changed")
    expected = json.loads((data / "team.json").read_text())["owner"]
    if not expected or not secrets.compare_digest(
        getpass.getpass("Owner token: ").encode(), expected.encode()
    ):
        raise PermissionError("Owner required")
    previous = manifest["baseline"]
    candidate = manifest["candidate"]
    with maintenance(data):
        if manifest["config"] != config_hash(data):
            raise ValueError("Configuration drift while awaiting approval")
        check_image(previous)
        if recover:
            current = identity(data)
            if current not in {previous, candidate}:
                raise ValueError("A different release is active")
            verify_api_admission(True)
            open_admission(folder, data, digest)
            record(folder, "owner_recovered_admission", image=current)
            return
        if rollback:
            if not (folder / "before.db").is_file():
                raise ValueError("No prior release snapshot")
            try:
                current = identity(data, require_healthy=False)
            except subprocess.CalledProcessError:
                # Interrupted Compose replacement may have removed the old container.
                if PILOT in docker("ps", "-a", "--format", "{{.Names}}").splitlines():
                    raise
                current = None
            if current not in {previous, candidate, None}:
                raise ValueError("A different release is active")
            held = release_admission.read(data)
            if held is None:
                if current is None:
                    raise ValueError("Missing running gate-aware API and admission")
                verify_api_admission(False)
            elif current is not None:
                verify_api_admission(True)
            close_admission(folder, data, digest, resume=True)
            snapshot(data, folder, check_only=True)
            record(folder, "owner_rollback", digest=digest)
            try:
                switch(folder, previous, data)
                verify_api_admission(True)
            except BaseException:
                record(folder, "rollback_failed")
                raise
            record(folder, "rolled_back", image=previous)
            open_admission(folder, data, digest)
            return
        if (
            previous == candidate
            or identity(data) != previous
            or not 0 <= time.time() - manifest["created"] <= 86400
        ):
            raise ValueError("Stale or unchanged release")
        check_image(candidate)
        if (folder / "before.db").exists():
            raise FileExistsError("Release snapshot already exists")
        verify_api_admission(False)
        close_admission(folder, data, digest)
        verify_api_admission(True)
        snapshot(data, folder)
        record(folder, "approved", actor="owner", digest=digest)
        try:
            switch(folder, candidate, data)
            verify_api_admission(True)
        except BaseException as error:
            record(folder, "switch_failed", kind=type(error).__name__)
            try:
                switch(folder, previous, data)
                verify_api_admission(True)
            except BaseException:
                record(folder, "rollback_failed")
                raise
            record(folder, "rolled_back", image=previous)
            open_admission(folder, data, digest)
            raise
        record(folder, "healthy", image=candidate)
        open_admission(folder, data, digest)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["stage", "promote", "rollback", "recover-admission"])
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--image")
    parser.add_argument("--approve")
    opts = parser.parse_args()
    folder, data = opts.release.resolve(), opts.data.resolve()
    if data in folder.parents or folder == data:
        parser.error(
            "Keep the private release directory outside the container data mount"
        )
    if opts.action == "stage" and opts.image:
        print(stage(folder, opts.image, data))
    elif opts.action != "stage" and opts.approve:
        apply(folder, data, opts.approve, opts.action == "rollback",
              recover=opts.action == "recover-admission")
    else:
        parser.error("Use --image to stage, --approve to promote or roll back")
