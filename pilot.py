"""Supervise the Linux nexus-next pilot on the same trusted host as the API."""

import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from go_review import credential
from web_policy import policy

ROOT = Path(__file__).resolve().parent


def main():
    os.umask(0o077)
    os.chdir(ROOT)
    data = Path(os.environ.get("RUNLOOM_DATA", "data")).resolve()
    repo = Path(os.environ.get("NEXUS_REPO", "../nexus-next")).resolve()
    key = credential()
    if not key or not (repo / "web" / (policy["module"] + ".mjs")).is_file():
        raise SystemExit("Check Go credential and NEXUS_REPO")
    lock = (data / "pilot.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in (
            "PATH",
            "LANG",
            "HOME",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "NO_PROXY",
            "NODE_EXTRA_CA_CERTS",
            "SSL_CERT_FILE",
            "https_proxy",
            "http_proxy",
            "no_proxy",
            "DOCKER_HOST",
            "XDG_RUNTIME_DIR",
            "RUNLOOM_HEARTBEAT_INTERVAL",
        )
    }
    env.update(
        RUNLOOM_GO_KEY=key,
        RUNLOOM_GO_PROJECT=policy["project"],
        RUNLOOM_WEB_PROJECT=policy["project"],
        RUNLOOM_WEB_MODULE=policy["module"],
        RUNLOOM_WEB_FUNCTION=policy["function"],
        RUNLOOM_URL="http://127.0.0.1:8080",
    )
    children = {}
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while not stopping:
            for role in ("coordinator", "worker"):
                if role in children and children[role].poll() is None:
                    continue
                tokens = json.loads((data / "team.json").read_text())
                if role == "coordinator":
                    cmd = ["coordinator.py", "watch"]
                    extra = dict(RUNLOOM_COORDINATOR_TOKEN=tokens[role])
                else:
                    cmd = ["pilot.py", "worker"]
                    extra = dict(
                        NEXUS_REPO=str(repo), RUNLOOM_WORKER_TOKEN=tokens[role]
                    )
                children[role] = subprocess.Popen(
                    [sys.executable, *cmd], env={**env, **extra}, start_new_session=True
                )
                print(role, "started", children[role].pid, flush=True)
            time.sleep(5)
    finally:
        for proc in children.values():
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
        for proc in children.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)


if __name__ == "__main__":
    if sys.argv[1:] == ["worker"]:
        import worker

        worker.cfg = json.loads((ROOT / "worker.web.example.json").read_text())
        worker.cfg.update(
            token=os.environ.pop("RUNLOOM_WORKER_TOKEN"),
            web_grants_only=True,
            projects={policy["project"]: os.environ["NEXUS_REPO"]},
            public_review_projects=[policy["project"]],
            web_policy=policy["key"],
            web_cases={
                policy["project"]: dict(
                    module=policy["module"], function=policy["function"]
                )
            },
        )
        worker.serve()
    else:
        main()
