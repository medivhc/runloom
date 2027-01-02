"""Project-scoped goal execution and evidence summaries. Never execute a new plan here."""

import hashlib
import json
from datetime import datetime
from typing import Callable

from coordinator import replacement


def init(q: Callable) -> None:
    q("""create table if not exists goal_repairs(
        goal text, old_task text primary key, new_task text unique,
        actor text, at text, previous text)""")
    q("""create table if not exists goal_acceptance(
        goal text primary key, actor text, at text, evidence text)""")


def inspect(q: Callable, goal: dict) -> dict:
    """Recompute under the request transaction so stale plans cannot be approved."""
    plan = json.loads(goal["plan"])
    steps = []
    for step in plan:
        row = q(
            """select t.id task,t.run,t.status,r.phase,t.dep,c.signal,c.digest,
             c.phase last_phase, d.id decision
             from tasks t left join runs r on r.id=t.run and r.task=t.id
             left join captures c on c.run=r.id and c.n=json_array_length(r.history)
             left join decisions d on d.run=t.run and d.choice is null
             where t.id=? and t.project=?""",
            (step["task"], goal["project"]),
        ).fetchone()
        steps.append(dict(row) if row else dict(task=step["task"], status="missing"))
    done = sum(t["status"] == "done" for t in steps)
    first = next((i for i, t in enumerate(steps) if t["status"] != "done"), len(steps))
    active = steps[first] if first < len(steps) else {}
    status = active.get("status")
    next_task = active.get("task")
    can_replan = False
    if goal["status"] == "accepted":
        state, reason = "accepted", "负责人已确认目标"
    elif not steps or any(
        t["status"] == "missing"
        or (
            t["status"] == "done"
            and (
                t["phase"] != "done"
                or t["decision"]
                or t["last_phase"] != "evidence"
                or not t["digest"]
                or t["signal"] not in ("PASS", "LESSON")
            )
        )
        for t in steps
    ):
        state, reason = "blocked", "任务或最终验收记录缺失，请核对账本"
    elif (
        done != first
        or len({s["task"] for s in steps}) != len(steps)
        or any(
            t["dep"] != (steps[i - 1]["task"] if i else None)
            for i, t in enumerate(steps)
            if t["status"] not in ("dropped", "failed")
        )
    ):
        # A linear plan needs a contiguous archive prefix and matching
        # dependencies. A terminated task may refer to a superseded predecessor;
        # preserve that history instead of silently changing its dependency.
        state, reason = "blocked", "步骤重复或归档顺序/依赖异常，请核对依赖关系"
    elif done == len(steps):
        state, reason = "approval", "各步骤已归档，等待负责人核对总目标"
    elif status in ("dropped", "failed"):
        state, reason = "blocked", "步骤已终止，请核对历史证据后批准替代任务"
        can_replan = all(
            t["status"] in ("dropped", "failed")
            or (
                t["status"] == "queued"
                and t["run"] is None
                and t["dep"] == steps[i - 1]["task"]
            )
            for i, t in enumerate(steps[first + 1 :], first + 1)
        )
    elif status == "awaiting_decision":
        state, reason = "waiting", "请先处理运行决策"
    elif status == "running":
        state, reason = "running", "执行机正在处理当前步骤"
    elif q(
        "select 1 from projects where name=? and paused=1", (goal["project"],)
    ).fetchone():
        state, reason = "paused", "项目已暂停"
    elif status == "queued":
        state, reason = "queued", "等待符合要求的执行机"
    else:
        state, reason = "blocked", "请检查任务状态"
    repairs = [
        dict(r)
        for r in q(
            "select old_task,new_task,actor,at from goal_repairs where goal=? order by at",
            (goal["id"],),
        )
    ]
    revision = hashlib.sha256(
        json.dumps([goal["id"], goal["plan"], state, steps], sort_keys=True).encode()
    ).hexdigest()
    return dict(
        state=state,
        done=done,
        total=len(steps),
        percent=100 * done // len(steps) if steps else 0,
        next_task=next_task,
        reason=reason,
        revision=revision,
        steps=steps,
        suggestion=replacement(plan[first], active["signal"]) if can_replan else None,
        can_replan=can_replan,
        can_accept=state == "approval",
        repairs=repairs,
    )


def tracked(q: Callable, active_only=False) -> list[dict]:
    where = "where g.status='queued'" if active_only else ""
    goals = [
        dict(g)
        for g in q(
            f"""select g.*,coalesce(p.external,0) as external,
            coalesce(p.revision,g.id) as revision from goals g
            left join planning p on p.id=g.id {where} order by g.created desc"""
        )
    ]
    for g in goals:
        if g["status"] in ("queued", "accepted"):
            g["progress"] = inspect(q, g)
    return goals


def review(q: Callable, actor: str, op: str, b: dict) -> str:
    from evolution import audit, check, clean, now, uid
    import project_access

    check(isinstance(b.get("id"), str), "目标编号无效", 422)
    key = b["id"]
    goal = q("select * from goals where id=? and status='queued'", (key,)).fetchone()
    check(goal, "目标不可调整")
    check(
        project_access.role(q, actor, goal["project"]) == "owner",
        "仅负责人可验收或重新规划",
        403,
    )
    progress = inspect(q, goal)
    check(progress["revision"] == b.get("revision"), "目标进度已变化，请重新核对")
    if op == "goals/accept":
        check(progress["can_accept"], "需先完成各项验收")
        for entry in progress["steps"]:
            history = json.loads(
                q("select history from runs where id=?", (entry["run"],)).fetchone()[0]
            )
            last = history[-1]
            check(
                last["phase"] == "evidence"
                and hashlib.sha256(last["report"].encode()).hexdigest()
                == entry["digest"],
                "验收报告摘要与记录不一致",
            )
        q(
            "insert into goal_acceptance values(?,?,?,?)",
            (key, actor, now(), json.dumps(progress["steps"])),
        )
        q("update goals set status='accepted' where id=?", (key,))
        audit(q, actor, "验收总目标", key)
        return key
    check(progress["can_replan"], "仅允许替代已终止的步骤")
    plan = json.loads(goal["plan"])
    index = next(
        (i for i, step in enumerate(plan) if step["task"] == progress["next_task"]),
        None,
    )
    check(index is not None and index == progress["done"], "步骤归档顺序异常")
    step = plan[index]
    old = step["task"]
    grade = b.get("grade")
    eta = b.get("eta")
    title = b.get("title")
    levels = ("S", "M", "L")
    check(
        grade in levels
        and levels.index(grade) >= levels.index(step["grade"])
        and type(eta) is int
        and 1 <= eta <= 43200
        and clean(title, 1600),
        "请检查范围、时长和敏感内容，替代任务不可降级",
        422,
    )
    new = uid()
    q(
        "insert into tasks values(?,?,?,?,?,?,'queued',?,null)",
        (
            new,
            title,
            goal["project"],
            grade,
            eta,
            plan[index - 1]["task"] if index else None,
            now(),
        ),
    )
    q(
        "insert into queue_order values(?,(select coalesce(max(pos),0)+1 from queue_order))",
        (new,),
    )
    if index + 1 < len(plan) and progress["steps"][index + 1]["status"] == "queued":
        changed = q(
            """update tasks set dep=? where id=? and dep=? and status='queued' and run is null""",
            (new, plan[index + 1]["task"], old),
        )
        check(changed.rowcount == 1, "后续任务已变更")
    q(
        "insert into goal_repairs values(?,?,?,?,?,?)",
        (key, old, new, actor, now(), json.dumps(step, ensure_ascii=False)),
    )
    plan[index] = dict(task=new, title=title, grade=grade, eta=eta)
    q("update goals set plan=? where id=?", (json.dumps(plan, ensure_ascii=False), key))
    audit(q, actor, f"批准替代步骤 {old} → {new}", key)
    return new


def cohort(q: Callable, samples: list) -> dict:
    """Use the exact same run IDs as the existing observation/rollback gate."""
    count = len(samples)
    abnormal = sum(t["bad"] for t in samples)
    rework = missing = stages = 0
    usd = seconds = 0.0
    for sample in samples:
        row = q("select history from runs where id=?", (sample["run"],)).fetchone()
        if not row:
            continue
        for h in json.loads(row[0]):
            stages += 1
            rework += h["phase"] == "fix"
            seconds += max(
                0,
                (
                    datetime.fromisoformat(h["at"])
                    - datetime.fromisoformat(h["started"])
                ).total_seconds(),
            )
            value = (h.get("usage") or {}).get("usd")
            if value is None:
                missing += 1
            else:
                usd += value
    return dict(
        runs=count,
        abnormal=abnormal,
        rate=abnormal / count if count else None,
        rework=rework,
        seconds=round(seconds, 3),
        usd=usd if stages > missing else None,
        stages=stages,
        missing_cost=missing,
    )


def knowledge(q: Callable, key: str) -> dict:
    row = q(
        """select count(*) assigned,count(case when t.status='done' then 1 end) archived,
        count(case when i.feedback='used' then 1 end) used,
        count(case when i.feedback='wrong' then 1 end) wrong,
        count(case when i.feedback='unused' then 1 end) unused,
        count(case when i.feedback is null then 1 end) unrated
        from injections i join tasks t on t.run=i.run
        join proposals p on p.id=i.entry and p.project=t.project
        where i.entry=?""",
        (key,),
    ).fetchone()
    return dict(row)
