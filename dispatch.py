"""Dispatch a single phase under the caller's write transaction."""

from typing import Callable
import json
import os
import evolution
import submissions
import leases
import issue_intake
import self_scope
import release_admission
from evolution import check, now, uid


def claim(
    q: Callable,
    a: str,
    role: str,
    op: str,
    b: dict,
    ts: list[dict],
    audit: Callable,
    chain: Callable,
    dedicated=False,
    *,
    trusted_routes,
    heartbeat_ttl,
) -> dict | None:
    if a == "worker" and os.getenv("RUNLOOM_WEB_ONLY") == "1":
        check(op == "claim/web", "此执行机仅允许领取已授权的公开测试", 403)

    check(role == "worker", "需要执行机身份", 403)
    if release_admission.gate(q) is not None:
        return
    if q("select 1 from agents where name=? and paused=1", (a,)).fetchone():
        return
    if q("select 1 from runs where worker=? and lease is not null", (a,)).fetchone():
        return
    if not trusted_routes.eligible(q, a, heartbeat_ttl):
        return
    profile = leases.limits(q, a)
    if not profile:
        return
    check(isinstance(b.get("projects", []), list), "无效项目范围", 422)
    denied = self_scope.restrict(q, a, op, b, ts, dedicated)
    held = issue_intake.held_tasks(q)
    excluded = {
        x["name"]
        for x in q("select name from projects where paused=1 or worker!=?", (a,))
    }
    for t in ts:
        if (
            t["status"] == "running"
            and t["project"] not in excluded
            and t["id"] not in held
            and t["id"] not in denied
        ):
            r = q("select * from runs where id=?", (t["run"],)).fetchone()
            if (
                r["worker"] == a
                and (op != "claim/web" or t.get("web_granted"))
                and not r["lease"]
                and leases.permits(profile, t, r["phase"])
                and t["project"] in b.get("projects", [])
            ):
                break
    else:
        skips = []
        for t in ts:
            if t["status"] != "queued":
                continue
            if t["id"] in denied:
                skips.append(t["id"] + " 自研范围未授权")
                continue
            if t["id"] in held:
                skips.append(t["id"] + " Issue 来源待复核")
                continue
            if op == "claim/web" and not t.get("web_granted"):
                skips.append(
                    t["id"]
                    + (" 未授权公开测试" if "web_granted" in t else " 超出公开测试范围")
                )
                continue
            if t["project"] in excluded:
                skips.append(t["id"] + " 项目暂停或指定其他执行机")
                continue
            if t["project"] not in b.get("projects", []):
                skips.append(t["id"] + " 项目不匹配")
                continue
            retry = (
                q("select * from runs where id=?", (t["run"],)).fetchone()
                if t["run"]
                else None
            )
            phase = retry["phase"] if retry else chain(t["grade"])[0]
            if retry and retry["worker"] != a and json.loads(retry["history"]):
                skips.append(t["id"] + " 已有阶段成果，等待原执行机")
                continue
            if not leases.permits(profile, t, phase):
                skips.append(t["id"] + " 超出执行机项目、阶段或等级范围")
                continue
            if t["dep"] and not any(
                x["id"] == t["dep"] and x["status"] == "done" for x in ts
            ):
                skips.append(t["id"] + " 等待依赖")
                continue
            break
        else:
            return
        i = t["run"] or uid()
        audit(q, a, "按队列派发", ", ".join(skips + [t["id"]]))
        q("delete from queue_order where id=?", (t["id"],))
        q("update tasks set status='running',run=? where id=?", (i, t["id"]))
        if retry:
            q("update runs set worker=? where id=?", (a, i))
        else:
            q(
                "insert into runs values(?,?,?,?,null,null,'[]')",
                (i, t["id"], chain(t["grade"])[0], a),
            )
        r = q("select * from runs where id=?", (i,)).fetchone()
    if t.get("web_retry") and t.get("web_granted"):
        q("update web_retries set used=1 where decision=?", (t["web_retry"],))
        audit(q, a, "领取单次证据复验", t["web_retry"])
    token = uid() + uid()
    q("update runs set lease=?,started=? where id=?", (token, now(), r["id"]))
    model = submissions.bind(q, a, r["id"], r["phase"], trusted_routes)
    attempt = leases.issue(q, r["id"])
    audit(q, a, "领取 " + r["phase"], r["id"])
    t.update(run=r["id"], status="running")
    return dict(
        task=t,
        run=r["id"],
        phase=r["phase"],
        lease=token,
        attempt=attempt,
        model=model,
        triage_required=r["phase"] == "review" or submissions.owner_recheck(q, r["id"], r["phase"]),
        route_authority=trusted_routes.mode,
        history=json.loads(r["history"]),
        learning=evolution.context(q, r["id"], t),
    )
