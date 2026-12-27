"""Real opt-in public Web regression. Disposable DB and Git copy, no team writes."""

import json
import os
from pathlib import Path
import tempfile
from fastapi.testclient import TestClient

import coordinator
import go_review
import worker
import web_cases
from web_policy import policy


def verify():
    source = Path(os.environ.get("NEXUS_REPO", "../nexus-next")).resolve()
    if not go_review.credential() or not worker.git(
        source, "rev-parse", "HEAD"
    ).startswith("dbb1984f51"):
        raise SystemExit("Requires public test revision dbb1984f51 and Go credentials")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        os.environ.update(
            RUNLOOM_LEASE_TTL="900",
            DATA=temp,
            RUNLOOM_OPERATOR="0",
            RUNLOOM_WEB_ONLY="1",
        )
        import app

        repo = root / "repo"
        worker.git(root, "clone", "-q", "--no-local", str(source), str(repo))
        worker.git(repo, "config", "user.name", "Runloom Test")
        worker.git(repo, "config", "user.email", "test@example.org")
        cfg = json.loads(
            Path(__file__).with_name("worker.web.example.json").read_text()
        )
        cfg["projects"] = {"nexus-next": str(repo)}
        with TestClient(app.app) as client:

            def post(path, role="owner", **kw):
                r = client.post(
                    "/api/" + path,
                    json=kw,
                    headers={"Authorization": "Bearer " + app.team[role]},
                )
                r.raise_for_status()
                return r.json()

            def claim():
                return post(
                    "claim/web", "worker", projects=["nexus-next"], policy=policy["key"]
                )

            post("heartbeat", "worker", **worker.capabilities(cfg))
            task = post(
                "tasks",
                project="nexus-next",
                grade="S",
                eta=15,
                title="仅给 secondsLeft 增加分钟边界回归测试，固定 now=0，严格断言 deadlineMs 为 59499、59500、60000 时的完整返回字符串，不改生产代码。",
            )
            assert not claim()
            post("web/grant", id=task, allow=True, policy=policy["key"])
            for _ in range(5):
                job = claim()
                if not job:
                    break
                result = worker.execute(job, cfg, root / "runs")
                print(job["phase"], result["verdict"], flush=True)
                post("result", "worker", **result)
                if result["verdict"] == "BLOCKED":
                    raise RuntimeError(result["report"])
            coordinator.cycle(lambda op, b=None: post(op, "coordinator", **(b or {})))
            state = post("state")
            run = post("runs/" + state["runs"][0]["id"])
            folder = root / "runs" / run["id"]
            diff = worker.git(
                folder / "src", "diff", (folder / "base").read_text().strip()
            )
            assert all(f"secondsLeft({n}, 0)" in diff for n in (59499, 59500, 60000))
            assert state["tasks"][0]["status"] == "awaiting_decision"
            print(
                json.dumps(
                    dict(
                        history=[
                            (h["phase"], h["verdict"], h["weak"])
                            for h in run["history"]
                        ],
                        decision=state["decisions"][0]["target"],
                        proposals=[p["kind"] for p in state["evolution"]["proposals"]],
                        tests=[
                            web_cases.evidence(f) for f in sorted(folder.glob("*.tap"))
                        ],
                        diff=diff,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            if state["decisions"][0]["target"] != "done":
                raise SystemExit("Needs evidence review")


if __name__ == "__main__":
    verify()
