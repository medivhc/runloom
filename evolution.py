"""Project-scoped learning and versioned, additive workflow experiments."""

import hashlib
import diagnostics
import review_scorecard
import project_access
import redaction
import goal_tracking
from verdicts import ACCEPTED, gate_summary_only, triage_open
import json
import re
import uuid
from datetime import datetime, timezone, timedelta
from fastapi import HTTPException
from fastapi.responses import JSONResponse

RULES = {
    "trace": "验收时逐条列出标准、实际执行者、测试结果和可核查的证据位置。区分执行机测试与模型审阅，未验证项保留 NOT_RUN。",
    "boundary": "开发前列出边界条件，评审时逐项检查负向用例、预期与实际结果，复验时核查回归证据。",
    "wiring": "评审时核对从调用入口到变更的完整路径、异常处理及退出清理，列出对应证据。",
}
TRIAL_SIZE = 3
LIMIT = 40
CAPTURE_LIMIT = 300
# Cross-run deduplication and automatic inbox filtering must agree even before
# the next expiry sweep. A pending proposal has no expiry deadline.
CURRENT_KNOWLEDGE = """kind='knowledge' and status in ('pending','active')
    and (status='pending' or updated is null or updated>=?)"""
SENSITIVE = re.compile(
    r"(?i)(?:gh[pousr]_|github_pat_|oc_sk_|sk-[\w-]{8}|bearer\s|api[_ -]?key|password|token\s*[:=]|私钥|密码|-----begin|[\w.+-]+@[\w.-]+\.[\w-]+|\b\d{11,}\b|https?://\S*@)"
)


def now():
    return datetime.now(timezone.utc).isoformat()


def uid():
    # clean() rejects 11+ digit runs as phone numbers, so an all-numeric
    # 12-character hex ID would be unusable everywhere it is validated.
    while True:
        key = uuid.uuid4().hex[:12]
        if not key.isdigit():
            return key


def check(ok, detail="状态已变化，请刷新", code=409):
    if not ok:
        raise HTTPException(code, detail)


def audit(q, a, event, item):
    q(
        "insert into audit values(?,?,?,?)",
        (now(), a, event, redaction.redact(item) if isinstance(item, str) else item),
    )


def rows(q, sql, *args):
    return [dict(r) for r in q(sql, args)]


def clean(text, limit=320):
    return (
        isinstance(text, str)
        and 0 < len(text.strip()) <= limit
        and text.isprintable()
        and not SENSITIVE.search(text)
    )


def init(q):
    goal_tracking.init(q)
    q(
        "create table if not exists goals(id primary key,author,project,goal,created,plan,operator,status)"
    )
    for sql in [
        """create table if not exists proposals(
        id text primary key,kind text,project text,summary text,scope text,source text,proof text,
        author text,status text,created text,updated text,rule text,baseline text,reason text,task text,
        unique(kind,source,summary))""",
        "create table if not exists knowledge_reviews(entry text primary key, category text, confidence text, reviewer text, reviewed text, supersedes text)",
        "create table if not exists learning(run text primary key,project text,version integer,experiment text,created text)",
        "create table if not exists injections(run text,entry text,feedback text,primary key(run,entry))",
        "create table if not exists captures(run text,n integer,phase text,signal text,at text,digest text,primary key(run,n))",
        "create table if not exists versions(id integer primary key autoincrement,project text,proposal text,event text,at text)",
        "create table if not exists operators(name text primary key,seen text,summary text)",
        "create table if not exists planning(id text primary key,revision text,external integer)",
        "create table if not exists project_planner(project text primary key,go integer not null)",
        "create table if not exists trial_exclusions(proposal text primary key, records text)",
        "create table if not exists trial_results(proposal text primary key, observations text)",
        "create table if not exists runs_checked(run text primary key,n integer)",
        "create index if not exists proposals_scope on proposals(project,status)",
        "create index if not exists learning_trial on learning(experiment)",
    ]:
        q(sql)


def signal(x):
    if "NOT_RUN" in x["report"]:
        return "NOT_RUN"
    if x["verdict"] not in ACCEPTED:
        return x["verdict"]
    if x["phase"] == "evidence" and gate_summary_only(x["report"]):
        return "NOT_RUN"
    if x["phase"] in ("review", "re-verify") and triage_open(x["report"]):
        return "TRIAGE"
    if re.search(r"(?m)^LESSON: .+", x["report"]):
        return "LESSON"
    return "PASS"


def capture(q, run, n, x):
    label = signal(x)
    digest = hashlib.sha256(x["report"].encode()).hexdigest()
    q(
        "insert or ignore into captures values(?,?,?,?,?,?)",
        (run, n, x["phase"], label, x["at"], digest),
    )
    q("insert or replace into runs_checked values(?,?)", (run, n))
    return label


def backfill(q):
    # Repair only pending drafts from the old fixed-width task formatter.
    for p in rows(
        q,
        """select p.id,p.source,p.summary,t.title from proposals p
        join tasks t on t.run=p.source where p.kind='task' and p.status='pending'
        and p.author='coordinator' and length(t.title)>90""",
    ):
        prefix = p["title"][:90] + " · 来源 " + p["source"] + " · "
        if p["summary"].startswith(prefix) and subject(p["title"]):
            text = (
                p["summary"][len(prefix) :]
                + f"（关联 {subject(p['title'])}，来源 {p['source']}）"
            )
            if (
                clean(text)
                and q(
                    "update or ignore proposals set summary=?,updated=? where id=?",
                    (text, now(), p["id"]),
                ).rowcount
            ):
                audit(q, "system", "修正待审任务标题截断", p["id"])

    for r in rows(
        q,
        "select id,history from runs left join runs_checked c on runs.id=c.run where c.run is null or c.n<json_array_length(history)",
    ):
        for n, x in enumerate(json.loads(r["history"]), 1):
            capture(q, r["id"], n, x)


def propose(q, actor, b):
    kind = b.get("kind")
    if kind not in ("knowledge", "task", "experiment") or (
        kind == "experiment" and b.get("rule") not in tuple(RULES)
    ):
        audit(q, actor, "拒绝越界的流程变更", "protected")
        return JSONResponse(
            {"detail": "只允许预定义的附加检查，禁止修改权限、审批、阶段链和独立性"},
            403,
        )
    run = b.get("run")
    check(isinstance(run, str), "缺少来源运行", 422)
    ref = q("select project from tasks where run=?", (run,)).fetchone()
    check(ref, "来源运行不存在", 422)
    project = ref["project"]
    n = b.get("n")
    check(type(n) is int, "必须引用阶段证据序号", 422)
    proof = q("select * from captures where run=? and n=?", (run, n)).fetchone()
    check(proof, "缺少阶段证据", 422)
    text = b.get("summary")
    scope = b.get("scope", "*")
    check(
        clean(text) and clean(scope, 80), "摘要或范围无效，禁止包含凭据或个人信息", 422
    )
    allowed = {"kind", "run", "n", "summary", "scope", "rule"}
    automatic_score = "automatic_score" in b
    if automatic_score:
        check(actor.split(":")[0] == "coordinator" and kind == "task"
              and "automatic_lesson" not in b, "评分提议须由协调者提交", 403)
        allowed.add("automatic_score")
    automatic = b.get("automatic_lesson") is True
    if automatic and actor.split(":")[0] == "coordinator" and kind == "knowledge":
        allowed.add("automatic_lesson")
    check(
        not set(b) - allowed,
        "未知提案字段",
        422,
    )
    text, scope = text.strip(), scope.strip()
    if automatic_score:
        # The coordinator's snapshot may be stale: recalculate the exact
        # current finished-run candidate within the same write transaction.
        matches = [x for x in review_scorecard.followups(q, clean)
                   if x["project"] == project and x["run"] == run and x["n"] == n
                   and x["summary"] == text and x["scope"] == scope
                   and x["automatic_score"] == b["automatic_score"]]
        check(len(matches) == 1, "评分来源已变化或不适用，请重新巡检", 409)
    if automatic:
        # The API holds BEGIN IMMEDIATE here. Verify the same run/task/project
        # pair as the proof read, even on a retry. Never veto a manual proposal.
        row = q(
            """select r.history from runs r join tasks t on t.id=r.task and t.run=r.id
               where r.id=? and t.project=?""",
            (run, project),
        ).fetchone()
        history = diagnostics.history(row[0]) if row else []
        stage = history[n - 1] if 1 <= n <= len(history) else None
        info = diagnostics.describe(stage, proof["phase"], proof["signal"], proof["digest"])
        check(
            (raw_lesson(stage, info) or "").strip() == text and not mixed_lesson_runs(q, {run: history}),
            "自动经验的来源或评审已变化，请重新巡检",
        )
    old = q(
        "select id,scope,project from proposals where kind=? and source=? and summary=?",
        (kind, run, text),
    ).fetchone()
    if not old and kind == "knowledge":
        old = q(
            f"""select id,scope,project from proposals
                where project=? and summary=? and {CURRENT_KNOWLEDGE}""",
            (project, text, knowledge_cutoff(datetime.now(timezone.utc))),
        ).fetchone()
    if old:
        if automatic:
            check(old["project"] == project, "自动经验的来源或评审已变化，请重新巡检")
        # Case variants can coexist. A retry must match the stored scope exactly.
        if kind == "knowledge" and old["scope"] != scope:
            raise HTTPException(
                409,
                "同一摘要的知识提案已有不同的适用范围，原提案未修改。请核对后再提交。",
                headers={"X-Runloom-Conflict": "knowledge-scope"},
            )
        return old["id"]
    check(
        q(
            "select count(*) from proposals where project=? and status='pending'",
            (project,),
        ).fetchone()[0]
        < LIMIT,
        "待审提案达到上限",
    )
    i = uid()
    proof_id = f"{n}:{proof['phase']}:{proof['digest']}"
    q(
        "insert into proposals values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            i,
            kind,
            project,
            text,
            scope,
            run,
            proof_id,
            actor,
            "pending",
            now(),
            now(),
            b["rule"] if kind == "experiment" else None,
            None,
            "等待负责人核查证据",
            None,
        ),
    )
    audit(q, actor, "提交改进提案 · " + kind, i)
    return i


def sample(q, project, trial=None, excluded=None):
    # One observation per human-archived S run. Retries cannot dilute a failed first attempt.
    if trial:
        frozen = q(
            "select observations from trial_results where proposal=?", (trial,)
        ).fetchone()
        if frozen:
            if excluded is not None:
                snapshot = q(
                    "select records from trial_exclusions where proposal=?", (trial,)
                ).fetchone()
                if snapshot:
                    excluded.extend(json.loads(snapshot[0]))
            return json.loads(frozen[0])
    result = []
    records = rows(
        q,
        """select t.run,t.status,r.history,l.experiment from tasks t join runs r on r.id=t.run
      left join learning l on l.run=t.run where t.project=? and t.grade='S'
      and t.status in ('done','dropped') order by coalesce(l.created,t.created) desc""",
        project,
    )
    for row in records:
        if row["experiment"] != trial:
            continue
        hist = json.loads(row["history"])
        bad = any(signal(h) in ("FAIL", "PARTIAL", "BLOCKED", "NOT_RUN") for h in hist)
        if row["status"] != "dropped":
            missing = [h["phase"] for h in hist if not h.get("context_ack")]
            if not hist or (trial and missing):
                if excluded is not None:
                    excluded.append(dict(run=row["run"], missing=missing, bad=bad))
                continue
        result.append(
            dict(
                run=row["run"],
                bad=bad or row["status"] == "dropped",
                dropped=row["status"] == "dropped",
            )
        )
        if len(result) == 10:
            break
    return result


def finish(q, p, status, reason, actor):
    q(
        "update proposals set status=?,updated=?,reason=? where id=?",
        (status, now(), reason, p["id"]),
    )
    if p["kind"] == "experiment" and status in ("trial", "retained", "reverted"):
        q(
            "insert into versions(project,proposal,event,at) values(?,?,?,?)",
            (p["project"], p["id"], status, now()),
        )
    audit(q, actor, "改进提案 · " + status, p["id"])


def freeze_trial(q, proposal, observations, excluded):
    q("insert into trial_results values(?,?)", (proposal, json.dumps(observations)))
    q("insert into trial_exclusions values(?,?)", (proposal, json.dumps(excluded)))


def assess(q, project):
    for p in rows(
        q, "select * from proposals where project=? and status='trial'", project
    ):
        base = json.loads(p["baseline"])
        excluded = []
        obs = sample(q, project, p["id"], excluded)
        if any(x["dropped"] for x in obs) or len(obs) >= TRIAL_SIZE:
            freeze_trial(q, p["id"], obs, excluded)
        if any(x["dropped"] for x in obs):
            finish(q, p, "reverted", "观察期出现放弃运行，恢复原流程", "system")
        elif len(obs) >= TRIAL_SIZE:

            def rate(data):
                return sum(x["bad"] for x in data) / len(data)

            keep = rate(obs) < rate(base)
            finish(
                q,
                p,
                "retained" if keep else "reverted",
                f"异常运行占比 {rate(base):.0%} → {rate(obs):.0%}，"
                + ("保留附加检查" if keep else "未改善，恢复原流程"),
                "system",
            )


def review_snapshot(p):
    """Bind a dashboard decision to the proposal and citation the owner saw."""
    fields = ("id", "kind", "project", "summary", "scope", "rule", "source", "proof",
              "author", "updated")
    return {field: p[field] for field in fields}


def knowledge_inventory(q, p, at):
    """Project the same active set for a read-only review and a locked approval."""
    entries = rows(
        q,
        """select id,kind,scope,summary,source,updated<? as due,
                  lower(scope)=lower(?) as same_keyword
           from proposals where project=? and kind='knowledge' and status='active'
           order by scope,id""",
        knowledge_cutoff(at), p["scope"], p["project"],
    )
    due = []
    prior = None
    variants = []
    for entry in entries:
        if entry["due"]:
            due.append(entry)
        elif p["scope"] != "*" and entry["same_keyword"]:
            item = {k: entry[k] for k in ("id", "summary", "source")}
            if entry["scope"] == p["scope"]:
                check(prior is None, "同一范围存在多条生效知识，请先核对")
                prior = item
            else:
                variants.append(dict(item, scope=entry["scope"]))
    # A replacement retires its predecessor in the same transaction.
    occupied = len(entries) - len(due) - int(prior is not None)
    return prior, variants, due, occupied >= LIMIT


def knowledge_cutoff(at):
    return (at - timedelta(days=90)).isoformat()


def review_due(status, updated, cutoff):
    """Read-only hint for the interval before the next persisted expiry sweep."""
    return status == "active" and isinstance(updated, str) and updated < cutoff


def knowledge_picks(q, project, title, *, at=None, candidate=None, replaced=None):
    """Use the same SQLite title matching and ranking for first claim and preview."""
    pool = """select id,summary,scope,updated from proposals
              where project=? and status='active'"""
    args = [project]
    if at is not None:
        # Claim has already expired old entries. A preview must not write to the ledger.
        pool += " and updated>=?"
        args.append(knowledge_cutoff(at))
    if candidate is not None:
        pool += " and id is not ? union all select ?,?,?,?"
        args.extend(
            [replaced, candidate["id"], candidate["summary"], candidate["scope"], at.isoformat()]
        )
    return rows(
        q,
        f"""select id,summary from ({pool})
            where scope='*' or instr(lower(?),lower(scope))>0
            order by scope='*',updated desc limit 5""",
        *args,
        title,
    )


def preview_selection(q, p, title, prior, at):
    replaced = prior["id"] if prior else None
    after = knowledge_picks(q, p["project"], title, at=at, candidate=p, replaced=replaced)
    selected = {row["id"] for row in after}
    if p["id"] not in selected:
        return dict(selected=False, displaced=None)
    before = knowledge_picks(q, p["project"], title, at=at)
    displaced = next(
        (row for row in before if row["id"] != replaced and row["id"] not in selected),
        None,
    )
    return dict(selected=True, displaced=displaced)


def knowledge_impact(q, p):
    """Preview matching queue titles, not a promise of a future injection."""
    check(isinstance(p["scope"], str) and p["scope"].strip(), "知识适用范围缺失")
    sample = rows(
        q,
        """select t.id,t.title,count(*) over () as total
           from tasks t left join queue_order o on o.id=t.id
           where t.project=? and t.status='queued'
             and not exists (select 1 from learning l where l.run=t.run)
             and (?='*' or instr(lower(t.title),lower(?))>0)
           order by o.pos is null,o.pos,t.created desc,t.id limit 3""",
        p["project"], p["scope"], p["scope"],
    )
    at = datetime.now(timezone.utc)
    prior, variants, due, full = knowledge_inventory(q, p, at)
    impact = dict(
        prior=prior,
        variants=variants,
        matched=sample[0]["total"] if sample else 0,
        sample=[dict(id=t["id"], title=t["title"]) for t in sample],
    )
    if due:
        impact["due_count"] = len(due)
    if full:
        impact["budget_full"] = True
        return impact
    for task in impact["sample"]:
        task.update(preview_selection(q, p, task["title"], prior, at))
    return impact


def previous_approvals(q, p):
    """Bound comparison to other runs of the same project's exact summary."""
    if p["kind"] != "knowledge":
        return []
    entries = rows(
        q,
        """select p.id,p.source,p.scope,p.status,p.proof,p.updated,k.reviewed
           from proposals p join knowledge_reviews k on k.entry=p.id
           where p.project=? and p.kind='knowledge' and p.summary=? and p.source!=?
             and p.status in ('active','stale','retired','superseded')
           order by k.reviewed desc,p.id desc limit 3""",
        p["project"], p["summary"], p["source"],
    )
    cutoff = knowledge_cutoff(datetime.now(timezone.utc))
    for item in entries:
        item["review_due"] = review_due(item["status"], item.pop("updated"), cutoff)
    return entries


def original_decision(q, p):
    """The indexed audit detail is the proposal ID. Later transitions are not approvals."""
    records = rows(
        q,
        """select at, actor, event from audit where detail=?
           and event in ('改进提案 · active','改进提案 · queued',
                         '改进提案 · trial','改进提案 · rejected') limit 2""",
        p["id"],
    )
    if len(records) != 1:
        return None
    record = records[0]
    actor = record["actor"]
    if not isinstance(actor, str) or actor.split(":")[0] != "owner" or actor == p["author"]:
        return None
    try:
        if datetime.fromisoformat(record["at"]).tzinfo is None:
            return None
    except (TypeError, ValueError):
        return None
    rejected = p["status"] == "rejected"
    expected = "rejected" if rejected else {
        "knowledge": "active", "task": "queued", "experiment": "trial"
    }.get(p["kind"])
    if not expected or record["event"] != "改进提案 · " + expected:
        return None
    return dict(action="reject" if rejected else "approve", actor=actor, at=record["at"])


def proposal_followup(q, p):
    """Read the linked task and its exact run without loading reports or exposing leases."""
    row = q(
        """select t.id,t.status,t.run,r.phase,r.worker,r.lease is not null as claimed
           from tasks t left join runs r on r.id=t.run and r.task=t.id
           where t.id=? and t.project=? and t.title=? and t.grade='M'""",
        (p["task"], p["project"], p["summary"]),
    ).fetchone()
    if not row:
        return None
    task = dict(id=row["id"], status=row["status"], run=row["run"])
    if row["run"] is None:
        return task if row["status"] in ("queued", "dropped") else None
    if not row["phase"] or row["run"] == p["source"]:
        return None
    task.update(phase=row["phase"], worker=row["worker"], claimed=bool(row["claimed"]))
    if task["status"] == "awaiting_decision" and not task["claimed"]:
        pending = q(
            "select id from decisions where run=? and choice is null limit 2",
            (task["run"],),
        ).fetchall()
        if len(pending) == 1 and pending[0]["id"]:
            task["pending_id"] = pending[0]["id"]
    return task


def proposal_status(q, source, entry):
    """Return current proposal metadata, never an acknowledgement of a particular write."""
    p = q("select * from proposals where id=? and source=?", (entry, source)).fetchone()
    check(p, "未找到对应提案", 404)
    due = p["kind"] == "knowledge" and review_due(
        p["status"], p["updated"], knowledge_cutoff(datetime.now(timezone.utc))
    )
    result = dict(review=review_snapshot(p), status=p["status"], review_due=due)
    if p["status"] != "pending":
        result["decision"] = original_decision(q, p)
    if p["kind"] == "task" and p["status"] == "queued":
        result["followup"] = proposal_followup(q, p)
    return result


def pending_review(q, source, entry, *, compare=None):
    p = q("select * from proposals where id=?", (entry,)).fetchone()
    check(p and p["status"] == "pending" and p["source"] == source,
          "待审提案已变化，请同步后重新核查")
    if compare is not None:
        # Recheck both sides under the same read, never substitute another report.
        prior = next((x for x in previous_approvals(q, p) if x["id"] == compare), None)
        check(prior, "未找到可对照的历史知识，请同步后重试", 404)
        verified_proposal(q, p)
        return dict(
            review=review_snapshot(p), previous=prior, evidence=verified_proposal(q, prior),
            usage=goal_tracking.knowledge(q, prior["id"]),
        )
    try:
        result = verified_proposal(q, p)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        # A missing report must not trap this item in the pending quota.
        # Only the owner receives this metadata, never the unverified text.
        return dict(review=review_snapshot(p), unavailable=exc.detail)
    if p["kind"] == "knowledge":
        result["impact"] = knowledge_impact(q, p)
        result["previous"] = previous_approvals(q, p)
        # Feedback can arrive after approval. Keep it out of citation identity.
        result["previous_usage"] = {
            item["id"]: goal_tracking.knowledge(q, item["id"]) for item in result["previous"]
        }
    return dict(result, review=review_snapshot(p))


def verified_proposal(q, p):
    result = proposal_source(q, p["source"], p["id"], missing=409)
    check(result["report"].strip(), "报告正文不可用")
    return result


def check_reviewed_corrections(q, p, decision):
    """Compare only the visible history and negative votes, under the write lock."""
    current = {
        item["id"]: goal_tracking.knowledge(q, item["id"])["wrong"]
        for item in previous_approvals(q, p)
    }
    # A legacy request can assert an empty history only. Never infer approval
    # of a prior entry or its correction count from the current ledger.
    if current:
        check("review" in decision, "请使用新版工作台核查提案和历史纠错反馈")
    reviewed = decision.get("reviewed_corrections", {})
    if not isinstance(reviewed, dict) or reviewed != current or any(
        type(n) is not int for n in reviewed.values()
    ):
        raise HTTPException(
            409,
            "历史知识或纠错反馈已变化，请重新核查",
            headers={"X-Runloom-Conflict": "knowledge-corrections"},
        )


def resolve(q, actor, b):
    p = q("select * from proposals where id=?", (b.get("id"),)).fetchone()
    check(p and p["author"] != actor, "不可自批或提案不存在")
    action = b.get("action")
    if action == "revert":
        check(p["status"] in ("active", "trial", "retained"))
        if p["status"] == "trial":
            excluded = []
            obs = sample(q, p["project"], p["id"], excluded)
            freeze_trial(q, p["id"], obs, excluded)
        finish(
            q,
            p,
            "retired" if p["kind"] == "knowledge" else "reverted",
            "负责人撤回",
            actor,
        )
        return True
    check(p["status"] == "pending")
    if "review" in b:
        check(b["review"] == review_snapshot(p), "待审提案已变化，请同步后重新核查")
    if action == "reject":
        reason = "负责人拒绝"
        if b.get("reject_unavailable") is True:
            check("review" in b, "请先核查当前提案", 422)
            check("unavailable" in pending_review(q, p["source"], p["id"]),
                  "来源证据已恢复，请重新核查")
            reason = "负责人拒绝 · 来源证据无法核实"
        finish(q, p, "rejected", reason, actor)
        return True
    check(
        action == "approve" and b.get("verified") is True, "须先独立核查阶段证据", 422
    )
    project = p["project"]
    # Recheck in this write transaction, even if the read succeeded earlier.
    verified_proposal(q, p)
    if p["kind"] == "task":
        tid = uid()
        q(
            "insert into tasks values(?,?,?,?,?,?,?, ?,null)",
            (tid, p["summary"], project, "M", 60, None, "queued", now()),
        )
        q(
            "insert into queue_order values(?,(select coalesce(max(pos),0)+1 from queue_order))",
            (tid,),
        )
        q("update proposals set task=? where id=?", (tid, p["id"]))
        audit(q, actor, "项目改进任务已入队", tid)
        finish(q, p, "queued", "已加入队尾 · " + tid, actor)
    elif p["kind"] == "knowledge":
        prev, variants, due, full = knowledge_inventory(q, p, datetime.now(timezone.utc))
        if "reviewed_variants" in b:
            check(
                b["reviewed_variants"] == variants,
                "大小写不同的同名知识已变化，请同步后重新核查",
            )
        if "reviewed_replacement" in b:
            check(b["reviewed_replacement"] == prev, "待替代知识已变化，请同步后重新核查")
        check(
            b.get("replace") == prev["id"] if prev else b.get("replace") in (None, ""),
            "范围冲突，请明确选择替代条目 " + prev["id"] if prev
            else "待替代知识已撤回或到期，请同步后重新核查",
        )
        check_reviewed_corrections(q, p, b)
        check(not full, "知识预算已满")
        category = b.get("category", "pattern")
        confidence = b.get("confidence", "observed")
        check(
            category
            in ("fact", "decision", "pattern", "anti-pattern", "procedure", "question")
            and confidence in ("observed", "verified", "hypothesized"),
            "知识类别或置信度无效",
            422,
        )
        check(
            category != "question" or confidence == "hypothesized",
            "开放问题不能当作已确认结论",
            422,
        )
        for entry in due:
            mark_due(q, entry)
        if prev:
            q(
                "update proposals set status='superseded',reason=?,updated=? where id=?",
                ("由 " + p["id"] + " 替代", now(), prev["id"]),
            )
        q(
            "insert into knowledge_reviews values(?,?,?,?,?,?)",
            (p["id"], category, confidence, actor, now(), prev["id"] if prev else None),
        )
        finish(q, p, "active", "已核查证据，90 天复核", actor)
    else:
        check(
            not q(
                "select 1 from proposals where project=? and (status='trial' or (status='retained' and rule=?))",
                (project, p["rule"]),
            ).fetchone(),
            "已有实验或该检查已启用",
        )
        stats = sample(q, project)
        check(len(stats) >= 2, "至少需要 2 个已结束的 S 级基线运行")
        q("update proposals set baseline=? where id=?", (json.dumps(stats), p["id"]))
        finish(
            q, p, "trial", "限本项目 S 级，观察 3 个新运行，异常率未下降则回滚", actor
        )
    return True


def mark_due(q, p):
    finish(q, p, "stale", "已到复核期限", "system")


def expire(q):
    cutoff = knowledge_cutoff(datetime.now(timezone.utc))
    for p in rows(
        q, "select * from proposals where status='active' and updated<?", cutoff
    ):
        mark_due(q, p)


def context(q, run, t):
    expire(q)
    project = t["project"]
    record = q("select * from learning where run=?", (run,)).fetchone()
    if not record:
        version = q(
            "select coalesce(max(id),0) from versions where project=?", (project,)
        ).fetchone()[0]
        trial = (
            q(
                "select id from proposals where status='trial' and project=?",
                (project,),
            ).fetchone()
            if t["grade"] == "S"
            else None
        )
        q(
            "insert into learning values(?,?,?,?,?)",
            (run, project, version, trial and trial["id"], now()),
        )
        picks = knowledge_picks(q, project, t["title"])
        for x in picks:
            q("insert into injections values(?,?,null)", (run, x["id"]))
    return binding(q, run, t["grade"])


def binding(q, run, grade):
    r = q("select * from learning where run=?", (run,)).fetchone()
    if not r:
        return dict(version=0, knowledge=[], rules=[], experiment=None)
    knowledge = rows(
        q,
        """select p.id,p.summary,p.source,p.status,p.updated,i.feedback,k.category,coalesce(k.confidence,'observed') as confidence from injections i
        join proposals p on p.id=i.entry left join knowledge_reviews k on k.entry=p.id where i.run=?""",
        run,
    )
    cutoff = knowledge_cutoff(datetime.now(timezone.utc))
    for item in knowledge:
        if review_due(item["status"], item.pop("updated"), cutoff):
            item["review_due"] = True
    rules = []
    if grade == "S":
        for p in rows(
            q,
            """select distinct p.id,p.rule from proposals p join versions v on p.id=v.proposal
         where p.project=? and p.status in ('trial','retained') and v.id<=? and
         (p.id=? or v.event='retained')""",
            r["project"],
            r["version"],
            r["experiment"],
        ):
            rules.append(dict(id=p["id"], text=RULES[p["rule"]]))
    return dict(
        version=r["version"],
        knowledge=knowledge,
        rules=rules,
        experiment=r["experiment"],
    )


def knowledge_source(q, run, entry):
    row = q(
        """select p.source from injections i join learning l on l.run=i.run
           join proposals p on p.id=i.entry and p.project=l.project
           join tasks current on current.run=i.run and current.project=l.project
           join runs current_run on current_run.id=i.run and current_run.task=current.id
           where i.run=? and i.entry=? and p.kind='knowledge'""",
        (run, entry),
    ).fetchone()
    check(row, "未找到本次注入对应的来源证据", 404)
    return dict(proposal_source(q, row["source"], entry), run=run)


def proposal_source(q, source, entry, *, missing=404):
    """Return only the cited attempt, including when the same phase ran again."""
    row = q(
        """select t.title,r.history,c.n,c.phase,c.digest,p.kind,p.status,p.updated
           from proposals p join tasks t on t.run=p.source and t.project=p.project
           join runs r on r.id=p.source and r.task=t.id
           join captures c on c.run=r.id
             and p.proof=(c.n || ':' || c.phase || ':' || c.digest)
           where p.source=? and p.id=?""",
        (source, entry),
    ).fetchone()
    check(row, "未找到提案引用的来源证据", missing)
    n = row["n"]
    invalid = "来源报告与引用不一致，无法展示"
    try:
        history = json.loads(row["history"])
        check(isinstance(history, list) and type(n) is int and 1 <= n <= len(history), invalid)
        item = history[n - 1]
        check(isinstance(item, dict) and item.get("phase") == row["phase"], invalid)
        text = item.get("report")
        check(isinstance(text, str) and hashlib.sha256(text.encode()).hexdigest() == row["digest"], invalid)
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(409, invalid) from None
    result = dict(
        entry=entry, source=source, title=row["title"],
        n=n, phase=row["phase"], digest=row["digest"], report=text,
    )
    if row["kind"] == "knowledge" and review_due(
        row["status"], row["updated"], knowledge_cutoff(datetime.now(timezone.utc))
    ):
        result["review_due"] = True
    return result


def feedback(q, actor, b):
    status = b.get("feedback")
    check(status in ("used", "wrong", "unused"), "反馈类型无效", 422)
    entry = b.get("entry")
    rec = q(
        "select * from injections where run=? and entry=?", (b.get("run"), entry)
    ).fetchone()
    check(rec and not rec["feedback"], "未注入或已经反馈")
    q(
        "update injections set feedback=? where run=? and entry=?",
        (status, b["run"], entry),
    )
    if status == "wrong":
        q(
            "update proposals set status='stale',updated=?,reason=? where id=? and status='active'",
            (now(), "被反馈有误 · " + b["run"], entry),
        )
    audit(q, actor, "知识反馈 · " + status, entry)
    return True


def overview(q, *, decode=None):
    items = rows(
        q,
        "select p.*,k.category,k.confidence,k.reviewer,k.supersedes from proposals p left join knowledge_reviews k on p.id=k.entry order by p.created desc",
    )
    cutoff = knowledge_cutoff(datetime.now(timezone.utc))
    for p in items:
        if p["kind"] == "experiment":
            p["change"] = RULES[p["rule"]]
            p["baseline"] = (
                json.loads(p["baseline"]) if p["baseline"] else sample(q, p["project"])
            )
            p["excluded"] = []
            p["observed"] = sample(q, p["project"], p["id"], p["excluded"])
            if (
                p["status"] in ("retained", "reverted")
                and not q(
                    "select 1 from trial_exclusions where proposal=?", (p["id"],)
                ).fetchone()
            ):
                p["excluded"] = None
            p["impact"] = {
                name: goal_tracking.cohort(q, p[name])
                for name in ("baseline", "observed")
            }
        elif p["kind"] == "knowledge":
            if review_due(p["status"], p["updated"], cutoff):
                p["review_due"] = True
            p["impact"] = goal_tracking.knowledge(q, p["id"])
    return dict(
        proposals=items,
        diagnostics=diagnostics.report(q, decode=decode),
        goals=goal_tracking.tracked(q),
        operators=rows(q, "select * from operators"),
        versions=rows(q, "select * from versions order by id desc limit 50"),
        rules=RULES,
        counts=rows(
            q, "select feedback,count(*) as n from injections group by feedback"
        ),
        captures=signals(q, panel=True),
        telemetry=rows(
            q, "select phase,signal,count(*) as n from captures group by phase,signal"
        ),
    )


def subject(title):
    if not clean(title, 2000):
        return ""
    first = re.split(r"[。；\n]", title)[0].strip()
    return first if len(first) <= 90 else first[:89] + "…"


def signal_rows(q, limit, automatic, backfill, seen=None):
    source = """
        from captures c join tasks t on c.run=t.run join runs r on r.id=t.run
        where (c.signal!='PASS' or c.phase='evidence')"""
    order = " order by c.at desc,c.rowid limit ?"
    fields = """select c.rowid as capture_id,c.run,c.n,c.phase,c.signal,c.at,c.digest,
                       t.project,t.grade,t.title,r.history"""
    if not automatic:
        return q(fields + source + order, (limit,)), None

    # Exclude projects with no room before applying the page limit.
    eligible = source + """ and t.project not in (
        select project from proposals where status='pending' and project is not null
        group by project having count(*)>=?)"""
    if backfill:
        # Rank small capture references, never entire report histories. Preserve
        # unseen-project priority, then take turns within each priority group.
        if seen is None:  # Older clients do not send their first page.
            first = "select c.rowid as id,t.project,c.signal" + eligible + order
            params = (LIMIT, limit)
        else:
            # A project can fill up or reopen between requests. Recomputing
            # page one would then exclude records the client never received.
            first = """select c.rowid as id,t.project,c.signal from json_each(?) ref
                join captures c on c.run=json_extract(ref.value,'$[0]')
                    and c.n=json_extract(ref.value,'$[1]')
                join tasks t on t.run=c.run"""
            params = (json.dumps(seen),)
        sql = (
            "with recent as (" + first + """), ranked as (
                select c.rowid as id, c.at,
                       row_number() over (partition by t.project order by c.at desc,c.rowid) as position,
                       t.project in (select project from recent where signal!='PASS') as seen
            """ + eligible + """
                and c.signal!='PASS' and c.rowid not in (select id from recent)
            ), picked as (
                select * from ranked order by seen,position,at desc,id limit ?
            ) """ + fields + """
            from picked p join captures c on c.rowid=p.id
            join tasks t on c.run=t.run join runs r on r.id=t.run
            order by p.seen,p.position,p.at desc,p.id"""
        )
        return q(sql, (*params, LIMIT, limit)), set()

    # Only the original unfiltered sample may trigger workflow experiments.
    recent = {r[0] for r in q("select c.rowid" + source + order, (limit,))}
    return q(fields + eligible + order, (LIMIT, limit)), recent


def mixed_lesson_runs(q, histories):
    """Verify same-run captures outside the bounded automatic proposal page."""
    if not histories:
        return set()
    # Only returned lesson runs, at most CAPTURE_LIMIT. The (run,n) primary
    # key serves the lookup; raw reports are already in these histories.
    placeholders = ",".join("?" for _ in histories)
    mixed = set()
    for run, n, phase, signal, digest in q(
        "select run,n,phase,signal,digest from captures where run in ("
        + placeholders + ")", tuple(histories),
    ):
        history = histories[run]
        if run in mixed or type(n) is not int or not 1 <= n <= len(history):
            continue
        info = diagnostics.describe(history[n - 1], phase, signal, digest)
        labels = info["signals"]
        if (
            not info.get("invalid_report")
            and labels[0] in ("CHANGES_REQUESTED", "TRIAGE")
            and "NOT_RUN" in labels
        ):
            mixed.add(run)
    return mixed


def raw_lesson(stage, info):
    if info.get("invalid_report") or info["signals"][0] in ("CHANGES_REQUESTED", "TRIAGE"):
        return None
    lesson = re.search(r"(?m)^LESSON: (.+)$", stage["report"])
    if lesson and clean(lesson[1], 240):
        return lesson[1]
    return None


def signals(q, *, panel=False, automatic=False, backfill=False, seen=None):
    records, recent = signal_rows(q, 80 if panel else CAPTURE_LIMIT, automatic, backfill, seen)
    data = []
    histories = {}
    for row in records:
        item = dict(row)
        capture = item.pop("capture_id")
        if recent is not None and capture not in recent:
            item["backfilled"] = True
        title = item.pop("title")
        history = diagnostics.history(item.pop("history"))
        n = item["n"]
        stage = history[n - 1] if type(n) is int and 1 <= n <= len(history) else None
        item.update(
            diagnostics.describe(
                stage, item["phase"], item["signal"], item.pop("digest")
            )
        )
        if panel:
            item.pop("grade")
        else:
            item["subject"] = subject(title)
            lesson = raw_lesson(stage, item)
            if lesson:
                item["lesson"] = lesson
                if automatic:
                    histories[item["run"]] = history
        data.append(item)
    if automatic:
        mixed = mixed_lesson_runs(q, histories)
        for item in data:
            if item["run"] in mixed:
                item.pop("lesson", None)
    return data


def proposal_refs(q, automatic):
    """Let the coordinator skip project duplicates without sending proposal text."""
    refs = rows(
        q,
        f"""select id,project,kind,status,source,rule,
                   case when ? and {CURRENT_KNOWLEDGE} then summary end as summary
            from proposals order by created desc""",
        automatic, knowledge_cutoff(datetime.now(timezone.utc)),
    )
    for ref in refs:
        text = ref.pop("summary")
        if text:
            ref["summary_sha256"] = hashlib.sha256(text.encode()).hexdigest()
    return refs


def inbox(q, ts, *, automatic=False, backfill=False, seen=None):
    # No raw reports, secrets, or command lines are needed by the unattended operator.
    queue = [
        {k: t[k] for k in ("id", "project", "grade", "dep", "title")}
        for t in ts
        if t["status"] == "queued"
    ]
    statuses = {t["id"]: t["status"] for t in ts}
    allowed = {
        "queued", "running", "blocked", "awaiting_decision", "done", "failed", "dropped"
    }
    paused = {r["name"] for r in q("select name from projects where paused=1")}
    for t in queue:
        dep = t["dep"]
        status = statuses.get(dep)
        if dep and status not in allowed:
            status = "unknown"
        t["dependency_status"] = status if dep else None
        t["held"] = (
            "paused"
            if t["project"] in paused
            else "dependency"
            if dep and status != "done"
            else None
        )
        if not clean(t["title"], 2000):
            t["title"] = "[filtered]"
    review_gaps = review_scorecard.gaps(q, clean)
    data = dict(
        queue=queue,
        tracking=[
            dict(id=g["id"], project=g["project"], **g["progress"])
            for g in goal_tracking.tracked(q, active_only=True)
        ],
        goals=rows(
            q,
            "select g.id,g.project,g.goal,coalesce(p.revision,g.id) as revision,coalesce(p.external,0) as external from goals g left join planning p on p.id=g.id where status='open' order by created",
        ),
        decisions=rows(q, "select id,run,target from decisions where choice is null"),
        active=rows(
            q,
            "select t.project,r.id,r.phase,r.started from runs r join tasks t on r.id=t.run where t.status='running'",
        ),
        captures=signals(q, automatic=automatic, backfill=backfill, seen=seen),
        review_gaps=review_gaps,
        score_followups=review_scorecard.followups(q, clean, review_gaps),
        proposals=proposal_refs(q, automatic),
        rules=RULES,
    )
    if automatic:
        data["guard_lessons"] = True
        data["pending_proposal_limit"] = LIMIT
        # Avoid an extra HTTP request if the page already contains all non-PASS
        # signals. This is an upper bound; backfill rechecks project eligibility.
        page = data["captures"]
        data["can_backfill"] = (
            not backfill
            and len(page) == CAPTURE_LIMIT
            and q(
                "select 1 from captures where signal!='PASS' limit 1 offset ?",
                (sum(e["signal"] != "PASS" for e in page),),
            ).fetchone() is not None
        )
    return data


def handle(q, actor, op, b, ts):
    role = actor.split(":")[0]
    if op in ("goals/replan", "goals/accept"):
        return goal_tracking.review(q, actor, op, b)
    if op in ("goals", "agent/plan", "goals/resolve"):
        return goal_action(q, actor, op, b)
    if op == "evolution/resolve":
        target = q(
            "select project from proposals where id=?", (b.get("id"),)
        ).fetchone()
        check(
            role == "owner"
            or (
                target
                and project_access.role(q, actor, target["project"]) == "owner"
            ),
            "仅负责人可审批",
            403,
        )
        return resolve(q, actor, b)
    if op == "evolution/feedback":
        check(role in ("owner", "coordinator", "member"), "无权限", 403)
        if project_access.allowed(q, actor) is not None:
            project_access.require_run(
                q, actor, b.get("run"), ("owner", "member")
            )
        return feedback(q, actor, b)
    if op == "evolution/propose":
        check(
            role in ("coordinator", "member"), "提案须由独立协调者或团队成员提交", 403
        )
        if project_access.allowed(q, actor) is not None:
            ref = q(
                "select project from tasks where run=?", (b.get("run"),)
            ).fetchone()
            check(ref, "来源运行不存在", 422)
            project_access.require(q, actor, ref["project"], ("owner", "member"))
        return propose(q, actor, b)
    check(role == "coordinator", "需要协调者身份", 403)
    if op == "agent/inbox":
        automatic = b.get("proposal_window") is True
        backfill = automatic and b.get("backfill") is True
        seen = b.get("seen_captures")
        if "seen_captures" in b:
            check(
                backfill and isinstance(seen, list) and len(seen) <= CAPTURE_LIMIT
                and all(
                    isinstance(ref, list) and len(ref) == 2
                    and isinstance(ref[0], str) and 0 < len(ref[0]) <= 128
                    and type(ref[1]) is int and 0 < ref[1] < 2**63
                    for ref in seen
                ),
                "补读引用无效", 422,
            )
        return inbox(q, ts, automatic=automatic, backfill=backfill, seen=seen)
    if op == "agent/evidence":
        check(
            isinstance(b.get("run"), str) and type(b.get("n")) is int,
            "请指定运行和阶段序号",
            422,
        )
        source = q(
            "select r.history,t.title,c.digest from runs r join tasks t on t.run=r.id join captures c on c.run=r.id where r.id=? and c.n=?",
            (b["run"], b["n"]),
        ).fetchone()
        check(source, "证据不存在", 404)
        x = json.loads(source["history"])[b["n"] - 1]
        lines = [line for line in x["report"].splitlines() if clean(line, 600)]
        return dict(
            title=source["title"] if clean(source["title"], 2000) else "[filtered]",
            phase=x["phase"],
            verdict=x["verdict"],
            sha256=source["digest"],
            excerpt="\n".join(lines)[:3000],
        )
    if op == "agent/context":
        r = q("select grade from tasks where run=?", (b.get("run"),)).fetchone()
        check(r, "运行不存在", 404)
        return binding(q, b["run"], r["grade"])
    if op == "agent/report":
        expire(q)
        data = inbox(q, ts)
        first = next((t["id"] for t in data["queue"] if not t["held"]), None)
        repeats = {}
        for item in data["captures"]:
            if item.get("invalid_report"):
                continue
            for label in item["signals"]:
                if label in diagnostics.ISSUES:
                    k = (item["project"], item["phase"], label)
                    repeats.setdefault(k, set()).add(item["run"])
        ready = b.get("go_ready")
        summary = dict(
            dependency_alerts={
                status: sum(t["dependency_status"] == status for t in data["queue"])
                for status in ("dropped", "failed", "unknown")
            },
            go_ready=ready is True,
            escalations=[
                dict(project=k[0], phase=k[1], signal=k[2], count=len(ids))
                for k, ids in repeats.items()
                if len(ids) >= 3
            ],
            goal_actions=[
                dict(
                    id=g["id"],
                    state=g["state"],
                    task=g["next_task"],
                    reason=g["reason"],
                )
                for g in data["tracking"]
                if g["state"] in ("approval", "blocked", "waiting", "paused")
            ],
            next=first,
            queue=len(data["queue"]),
            running=len(data["active"]),
            decisions=len(data["decisions"]),
            suggested=sum(p["status"] == "pending" for p in data["proposals"]),
        )
        q(
            "insert or replace into operators values(?,?,?)",
            (actor, now(), json.dumps(summary)),
        )
        return summary
    if op.startswith("agent/") or op.startswith("evolution/"):
        audit(q, actor, "拒绝越界的流程变更", "protected")
        return JSONResponse({"detail": "协调者不能自行修改系统策略"}, 403)
    raise HTTPException(404)


def project_go(q, project):
    """Owner-managed project default: send new goals to OpenCode Go planning."""
    row = q("select go from project_planner where project=?", (project,)).fetchone()
    return bool(row and row["go"])


def planning(q, actor, i, project, b):
    if "external" in b:
        external = b["external"]
        check(type(external) is bool, "授权格式错误", 422)
        check(
            not external
            or project_access.role(q, actor, project) == "owner",
            "仅负责人可授权外部规划",
            403,
        )
    else:
        # Project default is standing owner authorization for new/revised goals.
        external = project_go(q, project)
    q("insert or replace into planning values(?,?,?)", (i, uid(), int(external)))


def goal_action(q, actor, op, b):
    role = actor.split(":")[0]
    i = b.get("id")
    if op == "goals":
        check(
            clean(b.get("goal"), 1000) and clean(b.get("project"), 80),
            "项目和目标必须填写，不能包含凭据",
            422,
        )
        project = b["project"].strip()
        project_access.require(
            q, actor, project, ("owner", "member"), "无权限"
        )
        i = uid()
        q(
            "insert into goals values(?,?,?,?,?,null,null,'open')",
            (i, actor, project, b["goal"].strip(), now()),
        )
        planning(q, actor, i, project, b)
        audit(q, actor, "提交目标", i)
        return i
    check(isinstance(i, str), "目标编号无效", 422)
    goal = q("select * from goals where id=?", (i,)).fetchone()
    check(goal, "目标不存在", 404)
    if op == "agent/plan":
        check(role == "coordinator", "仅协调者可提交方案", 403)
        check(goal["status"] == "open")
        config = q("select revision,external from planning where id=?", (i,)).fetchone()
        check(
            b.get("revision") == (config["revision"] if config else i),
            "目标已更新，请重新读取",
        )
        method = b.get("method", "MCP")
        check(method in ("MCP", "规则", "OpenCode Go", "规则回退"), "规划方式无效", 422)
        check(
            method != "OpenCode Go" or (config and config["external"]),
            "该目标未授权",
            403,
        )
        steps = b.get("steps")
        check(
            isinstance(steps, list) and 1 <= len(steps) <= 8,
            "需 1 至 8 项有序任务",
            422,
        )
        for step in steps:
            check(
                isinstance(step, dict)
                and set(step) == {"title", "grade", "eta"}
                and clean(step["title"], 1600)
                and step["grade"] in ("S", "M", "L")
                and type(step["eta"]) is int
                and 1 <= step["eta"] <= 43200,
                "任务项无效",
                422,
            )
        q(
            "update goals set plan=?,operator=?,status='pending' where id=?",
            (json.dumps(steps, ensure_ascii=False), actor + " · " + method, i),
        )
        audit(q, actor, "提交拆解方案 · " + method, i)
        return True
    check(
        op == "goals/resolve"
        and project_access.role(q, actor, goal["project"]) == "owner",
        "仅负责人可审批",
        403,
    )
    check(goal["status"] in ("pending", "open"))
    action = b.get("action")
    check(action in ("approve", "reject", "revise"), "审批动作无效", 422)
    if action == "approve":
        check(goal["status"] == "pending")
        steps = json.loads(goal["plan"])
        prev = None
        for step in steps:
            tid = uid()
            q(
                "insert into tasks values(?,?,?,?,?,?,?, ?,null)",
                (
                    tid,
                    step["title"],
                    goal["project"],
                    step["grade"],
                    step["eta"],
                    prev,
                    "queued",
                    now(),
                ),
            )
            q(
                "insert into queue_order values(?,(select coalesce(max(pos),0)+1 from queue_order))",
                (tid,),
            )
            step["task"] = tid
            prev = tid
        q(
            "update goals set status='queued',plan=? where id=?",
            (json.dumps(steps, ensure_ascii=False), i),
        )
    elif action == "revise":
        check(clean(b.get("goal"), 1000), "请补充目标与约束", 422)
        planning(q, actor, i, goal["project"], b)
        q(
            "update goals set status='open',plan=null,operator=null,goal=? where id=?",
            (b["goal"], i),
        )
    else:
        q("update goals set status='rejected' where id=?", (i,))
    audit(q, actor, "处理目标 · " + action, i)
    return True
