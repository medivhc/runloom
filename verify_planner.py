"""Explicit live OpenCode v2 check. Only a fixed public test goal leaves the host."""

import json
import os
import tempfile
import time

from fastapi.testclient import TestClient
import coordinator
import go_review


def verify():
    if not go_review.credential():
        raise SystemExit("Missing Go credential")
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(DATA=folder, RUNLOOM_OPERATOR="0")
        import app

        with TestClient(app.app) as client:

            def post(path, body=None, role="coordinator"):
                r = client.post(
                    "/api/" + path,
                    json=body or {},
                    headers={"Authorization": "Bearer " + app.team[role]},
                )
                r.raise_for_status()
                return r.json()

            goal = "仅为 secondsLeft 补充分钟边界回归测试，固定 now=0，覆盖 deadlineMs 为 59499、59500、60000 毫秒，保持生产代码不变。"
            post(
                "projects/save",
                dict(name="nexus-next", worker=None, paused=False, go_plan=True, version=0),
                "owner",
            )
            post("goals", dict(project="nexus-next", goal=goal), "member")
            start = time.monotonic()
            coordinator.cycle(post)
            state = post("state", role="owner")
            g = state["evolution"]["goals"][0]
            if not g["operator"].endswith("OpenCode Go"):
                raise SystemExit("FAIL: fallback is not live inference")
            steps = json.loads(g["plan"])
            if (
                g["status"] != "pending"
                or state["tasks"]
                or len(steps) != 1
                or not all(goal in x["title"] and "验收：" in x["title"] for x in steps)
            ):
                raise SystemExit("FAIL: plan or approval boundary")
            print(
                json.dumps(
                    dict(
                        model=go_review.route,
                        elapsed_seconds=round(time.monotonic() - start, 1),
                        status=g["status"],
                        tasks=len(state["tasks"]),
                        steps=steps,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )


if __name__ == "__main__":
    verify()
