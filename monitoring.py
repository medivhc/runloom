"""Worker heartbeat metrics and non-destructive lease checks."""

import os
import shutil
import time
from datetime import datetime
from typing import NamedTuple


class Heartbeat(NamedTuple):
    age: int | None
    online: bool


def heartbeat_status(seen, ttl):
    """Use the server's observation only. A clock rollback needs a fresh heartbeat."""
    now = time.time()
    if not isinstance(seen, (int, float)) or not 0 < seen <= now:
        return Heartbeat(None, False)
    age = now - seen
    return Heartbeat(int(age), age < ttl)


def snapshot():
    total, _, free = shutil.disk_usage(".")
    return dict(
        disk_free_mb=free // 1048576,
        disk_total_mb=total // 1048576,
        load_pct=int(100 * os.getloadavg()[0] / (os.cpu_count() or 1)),
    )


def watch(q, ttl, audit):
    active = q("""select r.id,r.worker,r.started,t.eta,a.seen from runs r join tasks t
        on t.run=r.id left join agents a on a.name=r.worker where r.lease is not null""").fetchall()
    before = {x["run"]: x["issue"] for x in q("select * from watches")}
    current = {}
    for r in active:
        age = time.time() - datetime.fromisoformat(r["started"]).timestamp()
        missing = (
            not heartbeat_status(r["seen"], ttl).online
            if r["seen"] is not None else age >= ttl
        )
        if missing or age > r["eta"] * 60:
            current[r["id"]] = (
                "心跳中断，请核查原会话" if missing else "超过预估时间，请查执行状态"
            )
    for run in before.keys() | current.keys():
        if before.get(run) == current.get(run):
            continue
        if run in current:
            q(
                "insert or replace into watches values(?,?,?)",
                (run, current[run], time.time()),
            )
        else:
            q("delete from watches where run=?", (run,))
        audit(q, "system", current.get(run, "取消运行告警"), run)
    return current
