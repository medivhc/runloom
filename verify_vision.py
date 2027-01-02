"""End-to-end offline check for the v0.4 program and self-loop control plane.

Uses a private temporary DATA directory, real FastAPI app and SQLite ledgers,
and deterministic test reports (no external model, no network, no credentials).
Prints a JSON receipt; exits non-zero on any failed assertion.
"""

import importlib.util
import json
import os
from pathlib import Path
import tempfile

from fastapi.testclient import TestClient


def run():
    previous = os.environ.get("DATA")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DATA"] = tmp
        try:
            spec = importlib.util.spec_from_file_location(
                "vision_app", Path(__file__).with_name("app.py")
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            client = TestClient(module.app)

            def post(op, actor="owner", code=200, **body):
                response = client.post(
                    "/api/" + op, json=body,
                    headers={"Authorization": "Bearer " + module.team[actor]},
                )
                assert response.status_code == code, (op, response.text[:300])
                return response.json()

            projects = ("alpha", "beta", "gamma")
            for name in projects:
                post("product/revise", project=name, base=None,
                     document=f"# {name} 产品意图\n离线可验收")
            pid = post("program/save", name="统一产品群",
                       objective="三个子项目共同交付可验证体验",
                       constraints="先安全、质量与依赖，再比较收益")
            for name, value, cost, priority in (
                ("alpha", 90, 10, 4), ("beta", 70, 8, 3), ("gamma", 40, 6, 2),
            ):
                post("program/project", id=pid, project=name,
                     requirement=f"{name} 接口可独立验收", capability="首发",
                     expected_value=value, estimated_cost=cost, priority=priority)
            post("program/dependency", id=pid, from_project="alpha", to_project="beta",
                 requirement="alpha 需要 beta 的稳定接口")
            post("program/dependency", id=pid, from_project="beta", to_project="gamma",
                 requirement="beta 需要 gamma 的认证与数据契约")
            post("program/resource", id=pid, name="迭代预算", unit="人日", capacity=10,
                 allocations=[{"project": "alpha", "amount": 6},
                              {"project": "gamma", "amount": 6}])
            before = post("program/view", "coordinator", id=pid)
            assert before["ranking"][0]["project"] == "gamma"
            assert before["bottlenecks"][0]["to_project"] == "gamma"
            assert before["bottlenecks"][0]["blocks"] == 2
            assert before["resources"][0]["overcommitted"]
            assert before["recommendation_status"] == "resource_conflict"
            assert before["recommended"]["kind"] == "resource"

            ev1 = post("program/evidence", id=pid, project="gamma", kind="integration",
                       ref="test:gamma-auth", summary="gamma 认证契约离线集成测试")
            post("program/dependency", id=pid, from_project="beta", to_project="gamma",
                 requirement="beta 需要 gamma 的认证与数据契约", status="met",
                 evidence_id=ev1)
            ev2 = post("program/evidence", id=pid, project="beta", kind="test",
                       ref="test:beta-contract", summary="beta 接口契约离线测试")
            post("program/dependency", id=pid, from_project="alpha", to_project="beta",
                 requirement="alpha 需要 beta 的稳定接口", status="met",
                 evidence_id=ev2)
            after = post("program/view", "coordinator", id=pid)
            assert not any(p["blocked"] for p in after["projects"])
            assert after["ranking"][0]["project"] == "alpha"
            assert after["recommended"]["kind"] == "resource"
            post("program/resource", id=pid, name="迭代预算", unit="人日", capacity=10,
                 allocations=[{"project": "alpha", "amount": 4},
                              {"project": "gamma", "amount": 6}])
            after = post("program/view", "coordinator", id=pid)
            assert after["recommended"]["project"] == "alpha"
            assert after["recommendation_status"] == "available"

            # One complete self-loop cycle for project alpha with independent review.
            base = post("product/propose", "coordinator", project="alpha",
                        base=post("product/view", project="alpha")["current"],
                        kind="goal", target="离线可验收", replacement="通过离线验收测试",
                        rationale="覆盖首轮产品意图", evidence="产品文档与验收要求")
            goal = post("product/resolve", project="alpha", id=base, action="approve")["result"]
            inbox = post("agent/inbox", "coordinator")
            tracked = next(g for g in inbox["goals"] if g["id"] == goal)
            post("agent/plan", "coordinator", id=goal, revision=tracked["revision"],
                 steps=[dict(title="离线验收测试", grade="S", eta=1)])
            post("goals/resolve", id=goal, action="approve")
            post("reviews/policy", project="alpha", required=True)
            post("heartbeat", "worker", projects=["alpha"],
                 routes={"default": "develop", "review": "review", "evidence": "evidence"})
            job = post("claim", "worker", projects=["alpha"])
            final = None
            for phase in ("develop", "review", "evidence"):
                assert job["phase"] == phase
                if phase == "evidence":
                    post("reviews/submit", "reviewer", run=job["run"], phase="evidence",
                         verdict="PASS", report="独立评审确认最终证据", model="independent-reviewer")
                learn = job["learning"]
                post("result", "worker", run=job["run"], lease=job["lease"],
                     session=str(len(job["history"])), model=phase, verdict="PASS",
                     report="离线测试通过" + ("\nTRIAGE: open=0" if phase == "review" else ""),
                     context_ack=dict(version=learn["version"], rules=[r["id"] for r in learn["rules"]]))
                final = job["run"]
                if phase != "evidence":
                    job = post("claim", "worker", projects=["alpha"])
            decision = next(d for d in post("state")["decisions"] if d["target"] == "done")
            post(f"decisions/{decision['id']}/resolve", choice="approve")
            progress = next(g for g in post("agent/inbox", "coordinator")["tracking"]
                            if g["id"] == goal)
            post("goals/accept", id=goal, revision=progress["revision"])
            covered = post("product/coverage", "coordinator", project="alpha")
            assert covered["summary"]["accepted"] == 1
            linked_req = next(
                r for r in covered["requirements"]
                if r["text"] == "离线可验收"
            )
            assert linked_req["state"] == "accepted"
            assert linked_req["links"][0]["goal"]["verified"] == 1
            loop = post("loop/open", project="alpha", name="首轮自研",
                        objective="把产品意图转化为可核验交付")["id"]
            for kind, ref in (
                ("gap", base), ("proposal", base), ("decision", base), ("goal", goal),
            ):
                post("loop/link", "coordinator", loop=loop, kind=kind, ref=ref,
                     note="离线演练记录")
            preview = post("loop/view", loop=loop)["loops"][0]
            assert preview["ready_to_close"] and preview["missing"] == []
            assert preview["metrics"]["independent_reviews"] == 1
            post("loop/close", loop=loop, outcome="delivered", next_action="依据新证据进入下一轮")
            closed = post("loop/view", loop=loop)["loops"][0]
            assert closed["status"] == "closed" and closed["outcome"] == "delivered"

            return dict(
                ok=True,
                mode="isolated-fixture",
                program=dict(
                    id=pid,
                    before_ready=before["ranking"][0]["project"],
                    before_top_bottleneck=before["bottlenecks"][0],
                    overcommitted=before["resources"][0]["overcommitted"],
                    before_recommended=before["recommended"]["kind"],
                    after_ready=after["ranking"][0]["project"],
                    after_recommended=after["recommended"]["project"],
                    dependencies_met=sum(d["status"] == "met" for d in after["dependencies"]),
                ),
                coverage=dict(
                    summary=covered["summary"],
                    requirement=dict(
                        key=linked_req["key"], state=linked_req["state"],
                        verified=linked_req["links"][0]["goal"]["verified"],
                    ),
                ),
                loop=dict(
                    id=loop, final_run=final, goal=goal,
                    outcome=closed["outcome"],
                    metrics=closed["metrics"],
                    next_action=closed["next_action"],
                ),
            )
        finally:
            if previous is None:
                os.environ.pop("DATA", None)
            else:
                os.environ["DATA"] = previous


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
