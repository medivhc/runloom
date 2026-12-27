"""Check the local pilot without consuming work or returning team tokens."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from web_policy import policy
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError


def check():
    team = json.loads(
        (Path(os.getenv("RUNLOOM_DATA", "data")) / "team.json").read_text()
    )
    client = build_opener(ProxyHandler({}))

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
    if age > 145 or json.loads(op["summary"]).get("go_project") != policy["project"]:
        raise SystemExit("Missing recent Go planner heartbeat")
    a = next(x for x in state["agents"] if x["name"] == "worker")
    if (
        a["age"] is None
        or a["age"] > 35
        or policy["project"] not in a["projects"]
        or a["routes"].get("default") != "opencode-go/iceman-contributor-free"
    ):
        raise SystemExit("Missing recent free web worker heartbeat")
    print(
        json.dumps(
            dict(
                planner_age_seconds=int(age),
                worker_age_seconds=a["age"],
                paused=a["paused"],
                legacy_claim="denied",
                queued=sum(t["status"] == "queued" for t in state["tasks"]),
                awaiting_decision=sum(
                    t["status"] == "awaiting_decision" for t in state["tasks"]
                ),
            )
        )
    )


if __name__ == "__main__":
    check()
