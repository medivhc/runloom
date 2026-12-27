"""Phase-scoped renewals, timeout fencing and worker eligibility.

All state transitions run inside the API's SQLite BEGIN IMMEDIATE transaction.
No lease token is copied into audit records or the public state.
"""

import json
import os
import time
from fastapi import HTTPException

GRADES = ("S", "M", "L")


def timeout() -> int:
    interval = max(1, int(os.getenv("RUNLOOM_HEARTBEAT_INTERVAL", "10")))
    return max(1, int(os.getenv("RUNLOOM_LEASE_TTL", str(3 * interval))))


def init(q) -> None:
    q("""create table if not exists lease_clock(
          run text primary key, renewed real, attempt integer not null)""")
    q("""create table if not exists capabilities(
          worker text primary key, phases text not null, max_grade text not null)""")
    # Existing installations: one heartbeat grace window, never reset on restart.
    q(
        """insert or ignore into lease_clock
         select id,?,0 from runs where lease is not null""",
        (time.time(),),
    )


def register(q, actor: str, body: dict, supported: list[str]) -> None:
    phases = body.get("phases", supported)
    grade = body.get("max_grade", "L")
    if not (
        isinstance(phases, list)
        and 0 < len(phases) <= len(supported)
        and all(p in supported for p in phases)
        and len(set(phases)) == len(phases)
        and grade in GRADES
    ):
        raise HTTPException(422, "执行阶段或最高任务等级无效")
    if "run" in body or "lease" in body:
        run, token = body.get("run"), body.get("lease")
        if not (isinstance(run, str) and isinstance(token, str)):
            raise HTTPException(422, "续租需要运行编号和领取凭证")
        renewed = q(
            """update lease_clock set renewed=?
               where run in (select id from runs where id=? and worker=? and lease=?)""",
            (time.time(), run, actor, token),
        )
        if renewed.rowcount != 1:
            raise HTTPException(409, "阶段凭证失效，无法续租")
    q(
        "insert or replace into capabilities values(?,?,?)",
        (actor, json.dumps(sorted(phases)), grade),
    )


def limits(q, actor: str) -> dict:
    row = q(
        """select a.projects,c.phases,c.max_grade from capabilities c
           join agents a on a.name=c.worker where c.worker=?""",
        (actor,),
    ).fetchone()
    if row is None:
        return {}
    return dict(
        projects=json.loads(row["projects"]),
        phases=json.loads(row["phases"]),
        max_grade=row["max_grade"],
    )


def permits(profile: dict, task: dict, phase: str) -> bool:
    return bool(profile) and (
        task["project"] in profile["projects"]
        and phase in profile["phases"]
        and GRADES.index(task["grade"]) <= GRADES.index(profile["max_grade"])
    )


def issue(q, run: str) -> int:
    q(
        """insert into lease_clock values(?,?,0)
         on conflict(run) do update set renewed=excluded.renewed""",
        (run, time.time()),
    )
    return q("select attempt from lease_clock where run=?", (run,)).fetchone()[0]


def expire(q, audit, decision) -> bool:
    cap = max(1, int(os.getenv("RUNLOOM_MAX_ATTEMPTS", "3")))
    stale = q(
        """select r.id,r.task,r.phase,r.worker,c.attempt
           from lease_clock c join runs r on c.run=r.id
           where r.lease is not null and c.renewed<=? order by c.renewed,r.id""",
        (time.time() - timeout(),),
    ).fetchall()
    for run, task, phase, actor, count in stale:
        attempt = count + 1
        q("update lease_clock set attempt=?,renewed=null where run=?", (attempt, run))
        q("update runs set lease=null,started=null where id=?", (run,))
        q("delete from watches where run=?", (run,))
        if attempt >= cap:
            action = "等待负责人决定"
            decision(q, run, f"{phase} 租约连续超时 {attempt} 次，确认后重试", phase)
        else:
            action = "重新排队"
            q("update tasks set status='queued' where id=?", (task,))
            q(
                "insert into queue_order values(?,(select coalesce(max(pos),0)+1 from queue_order))",
                (task,),
            )
        audit(
            q,
            "system",
            f"租约超时 · {actor} · {phase} · {attempt}/{cap} · {action}",
            run,
        )
    return bool(stale)
