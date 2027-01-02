"""Auditable self-development loop: intent -> gap -> proposal -> decision ->
goal -> verified tasks -> accepted outcome -> next round.

Cycles only link existing ledger objects; closing a delivered cycle rechecks
report digests, goal acceptance and independent review requirements instead of
trusting a worker self-report.
"""

from datetime import datetime
import hashlib
import json
import re

import independent_review
import product_model
import project_access
from evolution import audit, check, clean, now, uid

KINDS = ("gap", "proposal", "decision", "goal", "knowledge", "next")
APPROVED_PROPOSAL = ("queued", "active", "trial", "retained")
CAPTURE = re.compile(r"^([0-9a-f]{6,64}):([1-9][0-9]*)$")


def init(q):
    q(
        """create table if not exists self_loops(
        id text primary key, project text not null, name text not null,
        objective text not null, product_revision text not null,
        status text not null, outcome text, next_action text, metrics text,
        actor text not null, created text not null, updated text not null,
        closed text)"""
    )
    q(
        """create table if not exists self_loop_links(
        loop text not null, kind text not null, ref text not null,
        note text not null, actor text not null, created text not null,
        primary key(loop, kind, ref))"""
    )


def _loop(q, key):
    row = q("select * from self_loops where id=?", (key,)).fetchone()
    check(row, "自进化循环不存在", 404)
    return dict(row)


def _links(q, key):
    return [dict(r) for r in q(
        "select kind,ref,note,actor,created from self_loop_links where loop=? order by rowid",
        (key,),
    )]


def _proposal(q, ref):
    row = q(
        """select id,project,kind,status,summary source from proposals where id=?
           union all
           select id,project,kind,status,replacement source from product_proposals where id=?""",
        (ref, ref),
    ).fetchone()
    return dict(row) if row else None


def _validate_ref(q, project, kind, ref):
    if kind == "gap":
        if CAPTURE.match(ref):
            run, n = CAPTURE.match(ref).groups()
            row = q(
                """select t.project from captures c join runs r on r.id=c.run
                   join tasks t on t.id=r.task where c.run=? and c.n=?""",
                (run, int(n)),
            ).fetchone()
            check(row, "缺口引用的阶段证据不存在", 422)
            check(row["project"] == project, "证据不属于该循环项目", 409)
            return
        prop = _proposal(q, ref)
        check(prop, "缺口须引用阶段证据 run:n 或已有提案", 422)
        check(prop["project"] == project, "提案不属于该循环项目", 409)
    elif kind == "proposal":
        prop = _proposal(q, ref)
        check(prop, "提案不存在", 422)
        check(prop["project"] == project, "提案不属于该循环项目", 409)
    elif kind == "decision":
        prop = _proposal(q, ref)
        check(prop, "决策须引用已批准提案", 422)
        check(prop["project"] == project, "提案不属于该循环项目", 409)
        approved = (
            prop["status"] in APPROVED_PROPOSAL
            if q("select 1 from proposals where id=?", (ref,)).fetchone()
            else prop["status"] == "approved"
        )
        check(approved, "提案尚未获负责人批准", 409)
    elif kind == "goal":
        goal = q("select project from goals where id=?", (ref,)).fetchone()
        check(goal, "目标不存在", 422)
        check(goal["project"] == project, "目标不属于该循环项目", 409)
    elif kind == "knowledge":
        prop = q("select project,kind,status from proposals where id=?", (ref,)).fetchone()
        check(prop and prop["kind"] == "knowledge", "知识条目不存在", 422)
        check(prop["project"] == project, "知识不属于该循环项目", 409)
        check(prop["status"] in ("active", "retained"), "知识尚未激活", 409)
    elif kind == "next":
        check(clean(ref, 500), "下一轮行动无效", 422)
    else:
        check(False, "循环环节类型无效", 422)


def _verified_goal(q, project, goal):
    """Return metrics and evidence after checking every final report digest."""
    check(goal["project"] == project, "目标不属于该循环项目", 409)
    check(goal["status"] == "accepted", "总目标尚未通过负责人验收", 409)
    accepted = q(
        "select actor,at from goal_acceptance where goal=?", (goal["id"],)
    ).fetchone()
    check(accepted, "缺少总目标验收记录", 409)
    plan = json.loads(goal["plan"] or "[]")
    check(plan, "目标没有可验收步骤", 409)
    evidence = []
    runs = []
    stages = rework = missing_cost = 0
    usd = 0.0
    independent = scorecards = 0
    for step in plan:
        task = q("select * from tasks where id=?", (step["task"],)).fetchone()
        check(task and task["project"] == project, "目标步骤任务缺失", 409)
        check(task["status"] == "done" and task["run"], "目标步骤尚未完成", 409)
        run = q("select * from runs where id=?", (task["run"],)).fetchone()
        check(run, "目标步骤运行记录缺失", 409)
        history = json.loads(run["history"] or "[]")
        check(history, "运行历史为空", 409)
        last = history[-1]
        capture = q(
            "select phase,signal,digest from captures where run=? and n=?",
            (run["id"], len(history)),
        ).fetchone()
        check(
            capture
            and last.get("phase") == "evidence"
            and capture["phase"] == "evidence"
            and capture["signal"] in ("PASS", "LESSON")
            and hashlib.sha256(last.get("report", "").encode()).hexdigest()
            == capture["digest"],
            "最终证据摘要无法核实",
            409,
        )
        for event in history:
            stages += 1
            rework += event.get("phase") == "fix"
            cost = (event.get("usage") or {}).get("usd")
            if type(cost) in (int, float):
                usd += cost
            else:
                missing_cost += 1
        reviews = q(
            "select count(*) n from independent_reviews where run=?",
            (run["id"],),
        ).fetchone()["n"]
        accepted_reviews = q(
            """select count(*) n from independent_reviews where run=?
               and verdict in ('PASS','PARTIAL')""",
            (run["id"],),
        ).fetchone()["n"]
        independent += reviews
        if independent_review.require_enabled(q, project):
            check(accepted_reviews > 0, "该项目要求独立评审通过证据", 409)
        for event in history:
            card = event.get("review_scores")
            if isinstance(card, dict) and event.get("review_scores_digest"):
                try:
                    import review_scorecard
                    if review_scorecard.verified(
                        card, event["review_scores_digest"]
                    ) is not None:
                        scorecards += 1
                except (ValueError, TypeError):
                    pass
        runs.append(run["id"])
        evidence.append(dict(
            run=run["id"], phase=last["phase"], digest=capture["digest"],
            signal=capture["signal"], independent_accepted=accepted_reviews > 0,
        ))
    try:
        elapsed = max(
            0.0,
            (
                datetime.fromisoformat(accepted["at"])
                - datetime.fromisoformat(goal["created"])
            ).total_seconds(),
        )
    except (TypeError, ValueError):
        elapsed = None
    interventions = q(
        "select count(*) n from decisions where run in (%s)"
        % ",".join("?" for _ in runs),
        tuple(runs),
    ).fetchone()["n"]
    return dict(
        accepted=True,
        accepted_by=accepted["actor"],
        accepted_at=accepted["at"],
        task_runs=runs,
        evidence=evidence,
        stages=stages,
        rework_stages=rework,
        human_interventions=interventions,
        independent_reviews=independent,
        scorecards=scorecards,
        elapsed_seconds=round(elapsed, 3) if elapsed is not None else None,
        cost_usd=round(usd, 6) if stages and not missing_cost else None,
        missing_cost=missing_cost,
    )


def chain_state(q, loop):
    """Recompute the cycle evidence under the caller's write transaction."""
    links = _links(q, loop["id"])
    kinds = {}
    for item in links:
        kinds.setdefault(item["kind"], []).append(item["ref"])
    revision = q(
        "select * from product_revisions where id=? and project=?",
        (loop["product_revision"], loop["project"]),
    ).fetchone()
    current = product_model.head(q, loop["project"])
    missing = []
    if not revision:
        missing.append("产品意图版本缺失")
    if not kinds.get("gap"):
        missing.append("缺少有证据的缺口")
    if not kinds.get("proposal"):
        missing.append("缺少改进提案")
    # A delivered cycle must prove a causal path, not just contain four
    # unrelated records from the same project. The immutable product proposal
    # stores both its originating revision and the goal created by approval.
    # Other proposals may be useful context, but cannot certify this linkage.
    proposals = set(kinds.get("proposal", []))
    decisions = set(kinds.get("decision", []))
    goals = set(kinds.get("goal", []))
    goal = None
    chain = None
    if len(goals) != 1:
        missing.append("交付需要且仅需要一个目标")
    else:
        row = q("select * from goals where id=? and project=?",
                (next(iter(goals)), loop["project"])).fetchone()
        if row:
            goal = dict(row)
    for ref in sorted(proposals & decisions):
        prop = q(
            """select id,base,result,reviewer from product_proposals
               where id=? and project=? and kind='goal' and status='approved'
               and reviewer is not null and resolved is not null""",
            (ref, loop["project"]),
        ).fetchone()
        if (prop and goal and prop["base"] == loop["product_revision"]
                and prop["result"] == goal["id"]
                and ref in kinds.get("gap", [])):
            chain = dict(proposal=ref, goal=goal["id"],
                         revision=prop["base"], reviewer=prop["reviewer"])
            break
    if not chain:
        missing.append("缺少同一产品版本、缺口、批准提案和其派生目标的关联")
    metrics = None
    if loop["status"] == "closed" and loop.get("metrics"):
        try:
            metrics = json.loads(loop["metrics"])
        except (TypeError, ValueError):
            metrics = None
    if loop["status"] == "open":
        if goal and goal["status"] == "accepted":
            try:
                metrics = _verified_goal(q, loop["project"], goal)
            except Exception:
                metrics = None
        if not metrics:
            if not goal:
                missing.append("目标尚未验收")
            else:
                missing.append("目标尚未完成独立验收")
    ready = loop["status"] == "open" and not missing and metrics is not None
    return dict(
        links=links,
        product_revision={
            "recorded": revision["id"] if revision else None,
            "current": current,
            "stale": bool(revision and current and revision["id"] != current),
        },
        goal=dict(id=goal["id"], status=goal["status"]) if goal else None,
        chain=chain,
        metrics=metrics,
        missing=missing,
        ready_to_close=ready,
    )


def handle(q, actor, op, b):
    role = actor.split(":", 1)[0]
    if op == "loop/view":
        check(role in ("owner", "coordinator", "member", "viewer"), "无权限", 403)
        scope = project_access.allowed(q, actor)
        key = b.get("loop")
        project = b.get("project")
        if key is not None:
            check(clean(key, 80), "循环编号无效", 422)
            loops = [_loop(q, key)]
        elif project is not None:
            check(clean(project, 80), "项目标识无效", 422)
            loops = [dict(r) for r in q(
                "select * from self_loops where project=? order by created desc limit 100",
                (project,),
            )]
        else:
            loops = [dict(r) for r in q(
                "select * from self_loops order by created desc limit 100"
            )]
        if scope is not None:
            loops = [item for item in loops if item["project"] in scope]
        result = []
        for item in loops:
            state = chain_state(q, item)
            item.pop("metrics", None)
            item.update(state)
            result.append(item)
        return dict(loops=result)
    if op == "loop/open":
        check(role in ("owner", "member"), "需要团队成员身份", 403)
        project = b.get("project")
        name, objective = b.get("name"), b.get("objective")
        check(clean(project, 80), "项目标识无效", 422)
        project_access.require(q, actor, project, ("owner", "member"), "无权限")
        revision = product_model.head(q, project)
        check(revision is not None, "请先提交产品意图文档", 409)
        check(clean(name, 200) and clean(objective, 1000), "循环名称或目标无效", 422)
        key = uid()
        stamp = now()
        q(
            "insert into self_loops values(?,?,?,?,?,'open',null,null,null,?,?,?,null)",
            (key, project, name, objective, revision, actor, stamp, stamp),
        )
        audit(q, actor, "开启自进化循环", key)
        return dict(id=key, product_revision=revision)
    key = b.get("loop")
    check(clean(key, 80), "循环编号无效", 422)
    loop = _loop(q, key)
    project = loop["project"]
    if op == "loop/link":
        check(role in ("owner", "member", "coordinator"), "无权限", 403)
        if role != "coordinator":
            project_access.require(q, actor, project, ("owner", "member"), "无权限")
        check(loop["status"] == "open", "循环已关闭", 409)
        kind, ref = b.get("kind"), b.get("ref")
        note = b.get("note", "")
        check(kind in KINDS and isinstance(ref, str) and clean(ref, 500), "循环环节或引用无效", 422)
        check(note == "" or clean(note, 1000), "说明无效", 422)
        _validate_ref(q, project, kind, ref)
        q(
            """insert into self_loop_links values(?,?,?,?,?,?)
               on conflict(loop,kind,ref) do update set note=excluded.note, actor=excluded.actor""",
            (key, kind, ref, note, actor, now()),
        )
        q("update self_loops set updated=? where id=?", (now(), key))
        audit(q, actor, "记录循环环节 · " + kind, key)
        return True
    if op == "loop/close":
        check(project_access.role(q, actor, project) == "owner", "仅项目负责人可关闭循环", 403)
        check(loop["status"] == "open", "循环已关闭", 409)
        outcome = b.get("outcome")
        next_action = b.get("next_action", "")
        check(outcome in ("delivered", "rejected", "abandoned"), "关闭结果无效", 422)
        check(next_action == "" or clean(next_action, 1000), "下一轮行动无效", 422)
        state = chain_state(q, loop)
        if outcome == "delivered":
            check(
                not state["missing"] and state["metrics"],
                "交付前须补齐：" + "、".join(state["missing"] or ["验收证据"]),
                409,
            )
        else:
            check(state["links"], "关闭前至少记录一个循环环节", 409)
        stamp = now()
        metrics = state["metrics"]
        q(
            """update self_loops set status='closed', outcome=?, next_action=?,
               metrics=?, updated=?, closed=? where id=?""",
            (outcome, next_action, json.dumps(metrics, ensure_ascii=False) if metrics else None,
             stamp, stamp, key),
        )
        audit(q, actor, "关闭自进化循环 · " + outcome, key)
        return True
    check(False, "未知循环接口", 404)
