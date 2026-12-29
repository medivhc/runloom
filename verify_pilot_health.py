"""Check the local pilot without consuming work or returning team tokens."""

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

import go_review
import leases
import verify_endurance as monitor
from web_policy import policy


def check(*, workers=None):
    workers = {} if workers is None else workers
    monitor.validate_workers(workers)
    team = json.loads(
        (Path(os.getenv("RUNLOOM_DATA", "data")) / "team.json").read_text()
    )
    client = build_opener(ProxyHandler({}), monitor.NoRedirect())

    def post(role, path, body):
        request = Request(
            "http://127.0.0.1:8080/api/" + path,
            data=json.dumps(body).encode(),
            headers={
                "Authorization": "Bearer " + team[role],
                "Content-Type": "application/json",
            },
        )
        with client.open(request, timeout=10) as r:
            return json.load(r)

    try:
        post("worker", "claim", {"projects": []})
    except HTTPError as e:
        if e.code != 403:
            raise
    else:
        raise SystemExit("Missing scoped claim restriction")
    state = post("owner", "state", {})
    op = next(x for x in state["evolution"]["operators"] if x["name"] == "coordinator")
    age = (
        datetime.now(timezone.utc) - datetime.fromisoformat(op["seen"])
    ).total_seconds()
    if (
        age > 145
        or (workers and not 0 <= age < 145)
        or json.loads(op["summary"]).get("go_project") != policy["project"]
    ):
        raise SystemExit("Missing recent Go planner heartbeat")
    agents = {x["name"]: x for x in state["agents"]}
    a = agents.get("worker")
    ttl = leases.timeout() if workers else None
    if (
        not a
        or a["age"] is None
        or (not workers and a["age"] > 35)
        or (workers and (not a["online"] or not 0 <= a["age"] < ttl))
        or policy["project"] not in a["projects"]
        or a["routes"].get("default") != go_review.route
    ):
        raise SystemExit("Missing recent free web worker heartbeat")
    result = dict(
        planner_age_seconds=int(age),
        worker_age_seconds=a["age"],
        paused=a["paused"],
        legacy_claim="denied",
        queued=sum(t["status"] == "queued" for t in state["tasks"]),
        awaiting_decision=sum(
            t["status"] == "awaiting_decision" for t in state["tasks"]
        ),
    )
    if workers:
        bindings = {x["name"]: x for x in state["projects"]}
        checks = {}
        for name, project in workers.items():
            checks[name] = monitor.worker_check(
                name,
                project,
                agents.get(name),
                bindings.get(project),
                state.get("self_scope"),
                ttl,
            )
        problems = [
            f"{name} ({item['status']})"
            for name, item in checks.items()
            if item["status"] != "ok"
        ]
        if problems:
            raise SystemExit("Required worker check failed: " + ", ".join(problems))
        result.update(required_workers=workers, worker_checks=checks, worker_ttl=ttl)
    print(json.dumps(result))


if __name__ == "__main__":
    args = monitor.parse_args(argparse.ArgumentParser(description=__doc__))
    check(workers=args.workers)
