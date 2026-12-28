"""Offline model doubles, real HTTP, Git, Docker gates and a worker process restart."""

import argparse
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import httpx

import delivery
import go_review
from self_scope import WORKER, PROJECT
import self_worker
import worker


def child(root, url, crash):
    # Use only this disposable service. Both model entry points are replaced.
    configure = self_worker.configuration

    def local(folder, token):
        return configure(folder, token) | {"url": url}

    self_worker.configuration = local
    go_review.preflight = lambda *_: None
    go_review.credential = lambda: "fixture"
    worker.credential = lambda: "fixture"

    def generate(*_):
        old = "def valid(value: object) -> bool:"
        return json.dumps(
            {
                "verdicts.py": {
                    "before": old,
                    "after": old + '\n    """Check a single verdict."""',
                }
            }
        ), "fixture-dev"

    go_review.run = generate
    go_review.review = lambda phase, *_: (
        dict(verdict="PASS", report="SIMULATED\nTRIAGE: open=0"),
        "fixture-" + phase,
    )
    if crash:

        def stop(*_):
            os._exit(77)

        delivery.send = stop
    os.environ["RUNLOOM_SELF_TOKEN"] = json.loads(
        (root / "data/team.json").read_text()
    )[WORKER]
    self_worker.main(root)


def wait(check, seconds=75):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.25)
    raise TimeoutError("worker verification timed out")


def run(root, image):
    repo = root / "repo"
    repo.mkdir()
    for name in ("ledger.py", "verdicts.py"):
        (repo / name).write_bytes(Path(__file__).with_name(name).read_bytes())
    for command in (
        ("init", "-q"),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@example.org"),
        ("add", "."),
        ("commit", "-qm", "isolated fixture"),
    ):
        worker.git(repo, *command)
    policy = dict(
        files=["ledger.py", "verdicts.py"],
        revision=worker.git(repo, "rev-parse", "HEAD").strip(),
        image=image,
    )
    for role, test in [
        ("regression", "valid('PASS') and not valid('UNKNOWN')"),
        ("acceptance", "valid.__doc__ == 'Check a single verdict.'"),
    ]:
        path = root / (role + ".py")
        path.write_text(
            f'from verdicts import valid\nassert {test}\nprint("ACCEPTANCE_OK")\n'
        )
        policy[role] = str(path)
    (root / "policy.json").write_text(json.dumps(policy))
    data = root / "data"
    data.mkdir()
    team = {
        k: secrets.token_urlsafe()
        for k in ("owner", "member", "coordinator", "worker", WORKER)
    }
    (data / "team.json").write_text(json.dumps(team))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        sock.listen()
        server = subprocess.Popen(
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
            cwd=Path(__file__).resolve().parent,
            env=dict(
                PATH=os.environ["PATH"],
                DATA=str(data),
                RUNLOOM_WEB_ONLY="1",
                RUNLOOM_OPERATOR="0",
                RUNLOOM_LEASE_TTL="180",
            ),
        )
    processes = [server]
    try:
        with httpx.Client(base_url=url, trust_env=False, timeout=10) as client:

            def post(op, actor="owner", **kw):
                res = client.post(
                    "/api/" + op,
                    json=kw,
                    headers={"Authorization": "Bearer " + team[actor]},
                )
                res.raise_for_status()
                return res.json()

            post("projects/save", name=PROJECT, worker=WORKER, version=0, paused=False)
            task = post(
                "tasks",
                "member",
                project=PROJECT,
                title="Fixture docstring",
                grade="S",
                eta=5,
            )

            def start(crash):
                p = multiprocessing.get_context("spawn").Process(
                    target=child, args=(root, url, crash)
                )
                p.start()
                processes.append(p)
                return p

            first = start(True)
            wait(lambda: post("state").get("self_scope"))
            item = post("state")["tasks"][0]
            assert not item["run"] and not item["self_granted"]
            post("self/grant", id=task, binding=item["self_confirmation"], allow=True)
            first.join(90)
            assert first.exitcode == 77
            (pending,) = (root / "runs").glob("*/pending.json")
            assert not post("state")["runs"][0]["history"]
            start(False)
            wait(lambda: post("state")["tasks"][0]["status"] == "awaiting_decision")
            info = post("runs/" + pending.parent.name)
            assert not pending.exists()
            assert [x["phase"] for x in info["history"]] == [
                "develop",
                "review",
                "evidence",
            ]
            assert info["pending"][0]["target"] == "done"
            assert len(list(pending.parent.glob("*.proof.json"))) == 3
            assert worker.git(repo, "status", "--porcelain") == ""
            print(
                json.dumps(
                    dict(
                        model="simulated",
                        http="loopback",
                        recovered=True,
                        receipts=3,
                        worker=WORKER,
                        phases=[x["phase"] for x in info["history"]],
                        pending="done",
                        image=image,
                    )
                )
            )
    finally:
        for p in reversed(processes):
            if p == server:
                p.terminate()
                p.wait(timeout=10)
            elif p.is_alive():
                p.terminate()
                p.join(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp), parser.parse_args().image)
