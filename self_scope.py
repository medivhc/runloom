"""Owner grants for the dedicated Runloom worker, in the dispatch transaction."""

import hashlib
import json
import re
import uuid
from evolution import check

WORKER = "worker:runloom"
PROJECT = "Runloom"


def init(q):
    q(
        "create table if not exists self_epochs(task text primary key, epoch text not null)"
    )
    q("create table if not exists self_scope(slot integer primary key, data text)")
    q(
        "create table if not exists self_grants(task text primary key, binding text, owner text)"
    )


def advance(q, task):
    q("insert or replace into self_epochs values(?,?)", (task, uuid.uuid4().hex))


def register(q, actor, body, audit):
    if actor != WORKER:
        check("self_scope" not in body, "需要独立自研身份", 403)
        return
    scope = body.get("self_scope")
    check(
        body.get("projects") == [PROJECT]
        and isinstance(scope, dict)
        and set(scope) == {"revision", "files", "stamp"}
        and isinstance(scope["revision"], str)
        and re.fullmatch("[a-f0-9]{40}", scope["revision"])
        and isinstance(scope["stamp"], str)
        and re.fullmatch("[a-f0-9]{64}", scope["stamp"])
        and isinstance(scope["files"], list)
        and 1 <= len(scope["files"]) <= 16
        and all(
            isinstance(f, str)
            and len(f) <= 200
            and re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.(?:py|mjs|js)", f, re.ASCII)
            for f in scope["files"]
        )
        and len(set(scope["files"])) == len(scope["files"]),
        "自研范围无效",
        422,
    )
    value = json.dumps(scope, sort_keys=True)
    row = q("select data from self_scope where slot=1").fetchone()
    if not row or row[0] != value:
        advance(q, "*")
        q("update self_grants set owner=null")
        q("insert or replace into self_scope values(1,?)", (value,))
        audit(q, actor, "自研范围更新，原授权失效", scope["stamp"])


def current(q):
    row = q("select data from self_scope where slot=1").fetchone()
    return json.loads(row[0]) if row else None


def assigned(q):
    return bool(
        q(
            "select 1 from projects where name=? and worker=?", (PROJECT, WORKER)
        ).fetchone()
    )


def binding(t, scope):
    return hashlib.sha256(
        json.dumps(
            [t[k] for k in ("id", "title", "project", "grade")] + [scope],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def annotate(q, ts, scope, *, confirmation=True):
    if not scope or not assigned(q):
        return
    grants = {r["task"]: r for r in q("select * from self_grants")}
    epochs = (
        dict(q("select task,epoch from self_epochs").fetchall()) if confirmation else {}
    )
    for t in ts:
        if t["project"] == PROJECT:
            t["self_binding"] = binding(t, scope)
            # Worker scope is stable. An owner's confirmation expires after either
            # a scope change or another decision, even if identical values return.
            if confirmation:
                t["self_confirmation"] = hashlib.sha256(
                    json.dumps(
                        [t["self_binding"], epochs.get("*"), epochs.get(t["id"])]
                    ).encode()
                ).hexdigest()
            record = grants.get(t["id"])
            same = bool(record and record["binding"] == t["self_binding"])
            t["self_granted"] = same and record["owner"] is not None
            t["self_eligible"] = t["status"] not in ("done", "dropped") and (
                same or (not t["run"] and t["status"] == "queued")
            )


def grant(q, actor, body, ts, audit):
    t = next((t for t in ts if t["id"] == body.get("id")), None)
    check(
        t
        and "self_confirmation" in t
        and t["self_confirmation"] == body.get("binding"),
        "任务或自研范围已变化",
    )
    allow = body.get("allow")
    check(type(allow) is bool and allow != t["self_granted"])
    check(
        t["self_eligible"],
        "仅允许新任务或原范围恢复",
    )
    advance(q, t["id"])
    if allow:
        q(
            "insert or replace into self_grants values(?,?,?)",
            (t["id"], t["self_binding"], actor),
        )
    else:
        q("update self_grants set owner=null where task=?", (t["id"],))
    audit(
        q,
        actor,
        "授权自研任务" if allow else "撤回自研任务",
        t["id"] + " " + t["self_binding"],
    )
    return True


def restrict(q, actor, op, body, ts, enabled):
    scope = current(q)
    if actor != WORKER:
        if enabled or scope or assigned(q):
            return {t["id"] for t in ts if t["project"] == PROJECT}
        return set()
    check(
        op == "claim"
        and body.get("projects") == [PROJECT]
        and scope
        and body.get("self_scope") == scope
        and assigned(q),
        "自研范围或项目指派不匹配",
        403,
    )
    annotate(q, ts, scope, confirmation=False)
    return {t["id"] for t in ts if not t.get("self_granted")}
