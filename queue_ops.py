"""Queue operations run in the caller's transaction after role authorization."""

import json
import re
import time
from typing import Callable
from fastapi import HTTPException

import evolution
from evolution import check, now, uid


BATCH_TTL = 300


def batch_status(q: Callable, actor: str, ticket: str | None) -> dict:
    check(re.fullmatch("[0-9a-f]{24}", ticket or ""), "需要有效清单编号", 422)
    order = q(
        "select created,confirmed,items from batches where id=? and actor=?",
        (ticket, actor),
    ).fetchone()
    check(order, "找不到该清单", 404)
    # A task may have been dropped by another batch. Only this transaction counts.
    status = "unconfirmed"
    if order["confirmed"]:
        status = "confirmed"
    elif time.time() - order["created"] > BATCH_TTL:
        status = "expired"
    return dict(actor=actor, ticket=ticket, status=status, confirmed_at=order["confirmed"],
                ids=[t["id"] for t in json.loads(order["items"])])


def batch(
    q: Callable,
    a: str,
    op: str,
    b: dict,
    ts: list[dict],
    audit: Callable,
    nextphase: Callable,
) -> dict | bool:
    def manifest(ids, worker=None):
        check(
            isinstance(ids, list)
            and 1 <= len(ids) <= 50
            and all(isinstance(x, str) for x in ids)
            and len(set(ids)) == len(ids),
            "选择 1 至 50 个不同任务",
            422,
        )
        items = [t for t in ts if t["id"] in ids and t["status"] == "queued"]
        check(len(items) == len(ids), "任务已领取或不在队列中")
        check(
            not any(
                t["dep"] in ids and t["id"] not in ids and t["status"] == "queued"
                for t in ts
            ),
            "清单外有任务依赖这些任务",
        )
        if worker is not None:
            # Read the same bindings under the write transaction at both gates.
            projects = sorted({item["project"] for item in items})
            marks = ",".join("?" for _ in projects)
            bindings = q(
                f"select name,worker from projects where name in ({marks})", projects
            ).fetchall()
            if len(bindings) != len(projects) or any(row["worker"] != worker for row in bindings):
                raise HTTPException(
                    409,
                    "项目已不在所选执行机的绑定范围内，未放弃任何任务。请刷新队列后重新核对。",
                    headers={"X-Runloom-Conflict": "batch-worker"},
                )
            # Keep the existing list format so earlier readers reject changed manifests.
            return [dict(item, required_worker=worker) for item in items]
        return items

    if op == "batch/preview":
        worker = b.get("worker")
        if "worker" in b:
            check(isinstance(worker, str) and worker, "请指定执行机", 422)
        items = manifest(b.get("ids"), worker)
        ticket = uid() + uid()
        q(
            "insert into batches values(?,?,?,?,null)",
            (ticket, a, json.dumps(items, ensure_ascii=False), time.time()),
        )
        audit(q, a, "预览批量放弃 " + ticket, ", ".join(t["id"] for t in items))
        reply = dict(ticket=ticket, items=items)
        if worker is not None:
            reply["worker"] = worker
        return reply
    ticket = b.get("ticket")
    check(
        isinstance(ticket, str)
        and set(b) == {"ticket", "confirm"}
        and b.get("confirm") is True,
        "需要明确确认",
        422,
    )
    order = q(
        "select * from batches where id=? and actor=? and confirmed is null",
        (ticket, a),
    ).fetchone()
    check(order, "清单无效或已使用")
    check(
        10 <= time.time() - order["created"] <= BATCH_TTL,
        "请等待 10 秒，超过 5 分钟需要重新预览",
    )
    items = json.loads(order["items"])
    ids = [t["id"] for t in items]
    # Scope is part of the server-issued ticket, never supplied by the confirmer.
    worker = items[0].get("required_worker")
    check(manifest(ids, worker) == items, "清单有变，请重新核对")
    q("update batches set confirmed=? where id=?", (now(), ticket))
    audit(q, a, "确认批量放弃 " + ticket, ", ".join(ids))
    for item in items:
        i = item["id"]
        q("delete from queue_order where id=?", (i,))
        q("delete from web_grants where task=?", (i,))
        q("update tasks set status='dropped' where id=?", (i,))
        if item["run"]:
            nextphase(q, item["run"], "dropped")
            evolution.assess(q, item["project"])
        audit(q, a, "批量放弃完成 " + ticket, i)
    return True


def create(q: Callable, a: str, b: dict, ts: list[dict], audit: Callable) -> str:
    op = "tasks"
    i = uid()
    check(
        isinstance(b.get("title"), str)
        and evolution.clean(b["title"], 2000)
        and b.get("grade") in ["S", "M", "L"]
        and type(b.get("eta")) is int
        and 0 < b["eta"] <= 43200
        and isinstance(b.get("project"), str)
        and evolution.clean(b["project"], 80)
        and len(b["project"]) <= 80,
        "检查项目、目标、级别和时长",
        422,
    )
    dep = b.get("dep") or None
    check(not dep or any(t["id"] == dep for t in ts), "依赖不存在")
    q(
        "insert into tasks values(?,?,?,?,?,?,?,?,null)",
        (
            i,
            b["title"],
            b["project"],
            b["grade"],
            b["eta"],
            dep,
            "queued",
            now(),
        ),
    )
    q(
        "insert into queue_order values(?,(select coalesce(max(pos),0)+1 from queue_order))",
        (i,),
    )
    audit(q, a, op, i)
    return i


def reorder(
    q: Callable, a: str, op: str, b: dict, ts: list[dict], audit: Callable
) -> None:
    ids = [t["id"] for t in ts if t["status"] == "queued"]
    if op == "queue/order":
        new = b.get("task_ids", [])
    else:
        i = op.split("/")[-2]
        new = [i] + [x for x in ids if x != i]
    check(
        isinstance(new, list)
        and all(type(x) is str for x in new)
        and sorted(ids) == sorted(new)
        and b.get("before") == ids
    )
    for n, i in enumerate(new, 1):
        q("update queue_order set pos=? where id=?", (n, i))
    audit(q, a, op, str(new))
