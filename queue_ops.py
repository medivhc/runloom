"""Queue operations run in the caller's transaction after role authorization."""

import hashlib
import json
import re
import time
from typing import Callable
from fastapi import HTTPException

import evolution
from evolution import check, now, uid


BATCH_TTL = 300


def init(q: Callable) -> None:
    q("""create table if not exists task_submissions(
        actor text not null, request_id text not null, digest text not null,
        task text not null, primary key(actor,request_id))""")


def batch_status(q: Callable, actor: str, ticket: str | None) -> dict:
    check(re.fullmatch("[0-9a-f]{24}", ticket or ""), "需要有效清单编号", 422)
    order = q(
        "select created,confirmed,items from batches where id=? and actor=?",
        (ticket, actor),
    ).fetchone()
    check(order, "找不到该清单", 404)
    return dict(
        actor=actor, ticket=ticket, status=_batch_state(order, time.time()),
        confirmed_at=order["confirmed"], ids=[t["id"] for t in json.loads(order["items"])],
    )


def _batch_state(order, at: float) -> str:
    # Only this ticket's transaction counts, even when two lists overlap.
    if order["confirmed"]:
        return "confirmed"
    return "expired" if at - order["created"] > BATCH_TTL else "unconfirmed"


def batch_history(q: Callable, actor: str, task: str) -> dict:
    check(re.fullmatch("[0-9a-fA-F]{12}", task), "请输入完整的 12 位任务编号", 422)
    task = task.lower()
    # The confirmed list can be older than later abandoned previews. Do not
    # expose usable tickets or unrelated task details in this recovery view.
    # Skip JSON parsing for obvious misses. An escaped ID is possible in
    # older JSON, so keep the exact per-item check for any Unicode escape.
    # Read both groups in the caller's transaction. In rowid order SQLite
    # can stop as soon as the page and its one lookahead row are full.
    query = r"""select substr(b.id,-6) as suffix, b.created, b.confirmed,
                  json_array_length(b.items) as size
           from batches b
           where b.actor=? and (b.confirmed is not null)=?
             and (instr(b.items, ?) > 0 or instr(b.items, '\u') > 0)
             and exists (
               select 1 from json_each(b.items) item
               where json_extract(item.value,'$.id')=?
           )
           order by b.rowid desc limit ?"""
    rows = []
    for confirmed in (True, False):
        remaining = 11 - len(rows)
        if not remaining:
            break
        rows.extend(q(query, (actor, confirmed, task, task, remaining)))
    at = time.time()
    items = [
        dict(suffix=row["suffix"], count=row["size"], created=row["created"],
             confirmed_at=row["confirmed"], status=_batch_state(row, at))
        for row in rows[:10]
    ]
    return dict(actor=actor, task=task, items=items, more=len(rows) > 10)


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
    request_id = b.get("request_id")
    if "request_id" in b:
        check(
            isinstance(request_id, str)
            and re.fullmatch(r"[a-zA-Z0-9._:-]{16,128}", request_id),
            "请求编号须为 16 至 128 位 ASCII 字符",
            422,
        )
        # Compare only the effective creation fields, not subsequent task
        # state or unrecognized metadata. The actor comes from authentication.
        data = [b["title"], b["project"], b["grade"], b["eta"], dep]
        digest = hashlib.sha256(
            json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode()
        ).hexdigest()
        receipt = q(
            "select digest,task from task_submissions where actor=? and request_id=?",
            (a, request_id),
        ).fetchone()
        if receipt:
            check(receipt["digest"] == digest, "请求编号已用于不同任务", 409)
            return receipt["task"]
    check(not dep or any(t["id"] == dep for t in ts), "依赖不存在")
    i = uid()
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
    if request_id is not None:
        q(
            "insert into task_submissions values(?,?,?,?)",
            (a, request_id, digest, i),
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
