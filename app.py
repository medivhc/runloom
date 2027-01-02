import sqlite3
import hashlib
import json
import os
import secrets
import time
import uuid
import subprocess
import sys
import evolution
import product_model
import program
import self_loop
import goal_tracking
import api_policy
import dashboard_history
import issue_intake
import queue_ops
import review_scorecard
import dispatch
import self_scope
import project_access
import independent_review
import notify
import redaction
from fastapi.staticfiles import StaticFiles
import ledger
import monitoring
import leases
import asyncio
import logging
import submissions
import route_policy
import release_admission
from web_policy import policy
from contextlib import asynccontextmanager
from contextlib import contextmanager
from pathlib import Path
from fastapi import Request, FastAPI, HTTPException, Header
from fastapi.responses import FileResponse, JSONResponse
from datetime import datetime, timezone


def sweep_leases():
    with db() as q:
        if route_policy.current(q, trusted_routes):
            leases.expire(q, audit, decision)


async def lease_watch(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(sweep_leases)
        except sqlite3.Error:
            logging.exception("Lease sweep failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=min(5, leases.timeout() / 3))
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(application):
    proc = None
    if os.environ.get("RUNLOOM_OPERATOR") == "1":
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("coordinator.py")), "watch"],
            env={
                "RUNLOOM_COORDINATOR_TOKEN": team["coordinator"],
                "RUNLOOM_URL": "http://127.0.0.1:8000",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
    stop = asyncio.Event()
    sweep = asyncio.create_task(lease_watch(stop))
    try:
        yield
    finally:
        stop.set()
        await sweep
        if proc:
            proc.terminate()
            proc.wait(timeout=5)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(api_policy.BodyLimit)
app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")))
root = Path(os.getenv("DATA", "data"))
root.mkdir(mode=0o700, exist_ok=True)
config = root / "team.json"
if not config.exists():
    config.touch(mode=0o600)
    config.write_text(
        json.dumps(
            {
                r: secrets.token_urlsafe(32)
                for r in ["owner", "member", "viewer", "worker", "coordinator"]
            },
            indent=2,
        )
    )
team = json.loads(config.read_text())
if "coordinator" not in team or "reviewer" not in team:
    team.setdefault("coordinator", secrets.token_urlsafe(32))
    team.setdefault("reviewer", secrets.token_urlsafe(32))
    temp = root / ("team-" + uuid.uuid4().hex + ".tmp")
    temp.touch(mode=0o600)
    temp.write_text(json.dumps(team, indent=2))
    temp.replace(config)


def now():
    return datetime.now(timezone.utc).isoformat()


def uid():
    return uuid.uuid4().hex[:12]


def check(ok, msg="状态已变化，请刷新", code=409):
    if not ok:
        raise HTTPException(code, msg)


@contextmanager
def db(*, sweep=False, enforce_policy=False):
    c = sqlite3.connect(root / "state.db", timeout=10)
    c.row_factory = sqlite3.Row
    try:
        with c:
            c.execute("begin immediate")
            if enforce_policy:
                check(route_policy.current(c.execute, trusted_routes), "服务端路由授权已变更，请重连", 409)
            if sweep and leases.expire(c.execute, audit, decision):
                # A rejected late delivery must not roll back the expiry.
                c.commit()
                c.execute("begin immediate")
                if enforce_policy:
                    check(route_policy.current(c.execute, trusted_routes), "服务端路由授权已变更，请重连", 409)
            yield c.execute
    finally:
        c.close()


def chain(g: str) -> list[str]:
    return (
        ([] if g == "S" else ["grill", "contract-review"])
        + ["develop", "review", "fix", "re-verify"]
        + (["product-review"] if g == "L" else [])
        + ["evidence"]
    )


trusted_routes = route_policy.load(
    root / "trusted-routes.json",
    [name for name in team if name.split(":")[0] == "worker"],
    chain("L"),
)

with db() as q:
    self_scope.init(q)
    notify.init(q)
    project_access.init(q)
    independent_review.init(q)
    q(
        "create table if not exists tasks(id primary key,title,project,grade,eta,dep,status,created,run)"
    )
    q("create table if not exists queue_order(id primary key,pos)")
    queue_ops.init(q)
    q(
        "create table if not exists runs(id primary key,task,phase,worker,lease,started,history)"
    )
    q(
        "create table if not exists decisions(id primary key,run,reason,target,choice,created)"
    )
    q("create table if not exists audit(at,actor,event,detail)")
    q(
        "create table if not exists agents(name primary key,seen real,projects text default '[]',routes text default '{}',paused integer default 0)"
    )
    q(
        "create table if not exists projects(name text primary key, paused integer not null, worker text, version integer not null)"
    )
    q("create index if not exists audit_detail on audit(detail)")
    q("create table if not exists sources(name primary key,at,payload)")
    q("create table if not exists web_grants(task text primary key,actor text,at text)")
    q("create table if not exists resolution_times(id primary key,at text)")
    q("""create table if not exists decision_guards(
        id text primary key, version text not null, actor text, choice text)""")
    q(
        "create table if not exists batches(id text primary key,actor text,items text,created real,confirmed text)"
    )
    q("create table if not exists watches(run text primary key,issue text,since real)")
    q("create table if not exists resources(worker text primary key,metrics text)")
    q(
        "create table if not exists web_retries(decision text primary key,policy text,used integer)"
    )
    q("create table if not exists web_scopes(task text primary key,policy text)")
    q(
        "create table if not exists receipts(worker text,id text,digest text,run text,n integer,primary key(worker,id))"
    )
    api_policy.init(q)
    issue_intake.init(q)
    submissions.init(q)
    leases.init(q)
    route_policy.init(q, trusted_routes)
    release_admission.init(q)
    evolution.init(q)
    product_model.init(q)
    program.init(q)
    self_loop.init(q)
    evolution.backfill(q)


def rows(q, s, *a):
    return [dict(r) for r in q(s, a)]


def audit(q, a, e, d):
    q(
        "insert into audit values(?,?,?,?)",
        (now(), a, e, redaction.redact(d) if isinstance(d, str) else d),
    )


def tasks(q, *, inbox=False) -> list[dict]:
    # The coordinator needs the status of each direct prerequisite, including
    # stopped ones. Do not follow the chain or load unrelated archived tasks.
    where = ""
    if inbox:
        where = """where t.status='queued' or t.id in (
            select dep from tasks where status='queued' and dep is not null
        )"""
    return rows(
        q,
        "select t.* from tasks t left join queue_order o using(id) "
        + where
        + " order by pos is null,pos,created desc",
    )


def supports_phase(q, run: str, phase: str) -> bool:
    if phase in ("done", "dropped"):
        return True
    task = q(
        """select worker,project,grade from runs join tasks on runs.id=tasks.run
                where runs.id=?""",
        (run,),
    ).fetchone()
    return leases.permits(leases.limits(q, task["worker"]), task, phase)


def nextphase(q, r: str, p: str) -> None:
    if not supports_phase(q, r, p):
        reason = f"当前执行机未声明 {p} 能力，请更新原工作区的执行机配置和心跳后批准"
        decision(q, r, reason, p)
        audit(q, "system", reason, r)
        return
    q("delete from lease_clock where run=?", (r,))
    q("update runs set phase=?,lease=null,started=null where id=?", (p, r))
    q(
        "update tasks set status=? where run=?",
        ("done" if p == "done" else "dropped" if p == "dropped" else "running", r),
    )


def decision(q, r, reason, target):
    key = uid()
    reason = redaction.redact(reason)
    q("insert into decisions values(?,?,?,?,null,?)", (key, r, reason, target, now()))
    q("update tasks set status='awaiting_decision' where run=?", (r,))
    q("update runs set lease=null where id=?", (r,))
    notify.enqueue(
        q, "decision:" + key, "decision",
        decision=key, run=r, reason=reason, target=target,
    )


HEARTBEAT_TTL = leases.timeout()


def worker_names():
    return sorted(k for k in team if k.split(":")[0] == "worker")


def agent_view(q):
    resources = {
        r["worker"]: json.loads(r["metrics"]) for r in q("select * from resources")
    }
    records = {r["name"]: r for r in q("select * from agents")}
    active = {
        r["worker"]: r["id"]
        for r in q("select id,worker from runs where lease is not null")
    }
    result = []
    for name in worker_names():
        record = records.get(name)
        profile = leases.limits(q, name)
        seen = record and record["seen"]
        beat = monitoring.heartbeat_status(seen, HEARTBEAT_TTL)
        result.append(
            dict(
                name=name,
                age=beat.age,
                metrics=resources.get(name),
                phases=profile.get("phases", []),
                max_grade=profile.get("max_grade"),
                online=beat.online,
                paused=bool(record and record["paused"]),
                run=active.get(name),
                projects=json.loads(record["projects"]) if record else [],
                routes=json.loads(record["routes"]) if record else {},
                route_authority=trusted_routes.mode,
            )
        )
    return result


def heartbeat(q, actor: str, b: dict):
    projects = b.get("projects")
    routes = b.get("routes")

    def label(x):
        return (
            isinstance(x, str)
            and 0 < len(x) <= 128
            and x.isprintable()
            and evolution.clean(x, 128)
            and not x.startswith(("oc_sk_", "ghp_", "sk-"))
        )

    check(
        isinstance(projects, list)
        and 0 < len(projects) <= 100
        and all(map(label, projects))
        and isinstance(routes, dict)
        and "default" in routes
        and set(routes) <= set(chain("L")) | {"default"}
        and all(map(label, routes.values())),
        "心跳仅接受项目标识与阶段模型名",
        422,
    )
    if not trusted_routes.allows(actor, routes):
        audit(q, actor, "拒绝心跳 · 模型路由不符合服务端授权", actor)
        return JSONResponse({"detail": "心跳模型路由不符合服务端授权"}, status_code=409)
    self_scope.register(q, actor, b, audit)
    leases.register(q, actor, b, chain("L"))
    metrics = b.get("metrics")
    if metrics is not None:
        check(
            isinstance(metrics, dict)
            and set(metrics) == {"disk_free_mb", "disk_total_mb", "load_pct"}
            and all(type(n) is int and 0 <= n < 10**12 for n in metrics.values())
            and metrics["disk_total_mb"] >= metrics["disk_free_mb"],
            "无效资源指标",
            422,
        )
        q("insert or replace into resources values(?,?)", (actor, json.dumps(metrics)))
    else:
        q("delete from resources where worker=?", (actor,))
    old = q("select * from agents where name=?", (actor,)).fetchone()
    values = (json.dumps(sorted(set(projects))), json.dumps(routes, sort_keys=True))
    if not old or not monitoring.heartbeat_status(old["seen"], HEARTBEAT_TTL).online:
        audit(q, actor, "执行机上线", actor)
    elif (old["projects"], old["routes"]) != values:
        audit(q, actor, "执行机配置更新", actor)
    q(
        """insert into agents(name,seen,projects,routes) values(?,?,?,?)
         on conflict(name) do update set seen=excluded.seen,projects=excluded.projects,routes=excluded.routes""",
        (actor, time.time(), *values),
    )
    return True


PROGRESS = {
    "workspace": "准备独立工作区",
    "execute": "执行阶段任务",
    "deliver": "提交阶段报告",
}


def project_view(q, projects, agents):
    policies = {r["name"]: dict(r) for r in q("select * from projects")}
    planned = {r["project"]: bool(r["go"]) for r in q("select * from project_planner")}
    names = (
        set(policies)
        | {t["project"] for t in projects}
        | {p for a in agents for p in a["projects"]}
    )
    return [
        dict(
            policies.get(name, dict(name=name, paused=0, worker=None, version=0)),
            go_plan=planned.get(name, False),
        )
        for name in sorted(names)
    ]


def save_project(q, actor, b):
    name = b.get("name")
    worker = b.get("worker")
    version = b.get("version")
    go_plan = b.get("go_plan")
    check(
        evolution.clean(name, 80)
        and name.isprintable()
        and 0 < len(name) <= 80
        and name.strip() == name
        and type(version) is int
        and version >= 0
        and type(b.get("paused")) is bool
        and (go_plan is None or type(go_plan) is bool)
        and (worker is None or worker in worker_names()),
        "项目、执行机或版本无效",
        422,
    )
    if worker == self_scope.WORKER or (
        name == self_scope.PROJECT
        and (self_scope.WORKER in team or self_scope.current(q))
    ):
        check(
            name == self_scope.PROJECT and worker == self_scope.WORKER,
            "自研项目需使用独立执行机",
            422,
        )
    previous = q("select * from projects where name=?", (name,)).fetchone()
    check(version == (previous["version"] if previous else 0), "项目配置已变化，请刷新")
    if go_plan is None:
        go_plan = evolution.project_go(q, name)
    if worker:
        check(
            not q(
                """select 1 from tasks t join runs r on t.run=r.id
            where t.project=? and (t.status in ('running','awaiting_decision')
                or (t.status='queued' and json_array_length(r.history)>0))
                and r.worker!=?""",
                (name, worker),
            ).fetchone(),
            "请先完成现有运行，再切换执行机",
        )
    q(
        "insert or replace into projects values(?,?,?,?)",
        (name, b["paused"], worker, version + 1),
    )
    q(
        "insert or replace into project_planner values(?,?)",
        (name, int(go_plan)),
    )
    audit(
        q,
        actor,
        "项目派发配置",
        json.dumps(
            dict(
                name=name,
                worker=worker,
                paused=b["paused"],
                go_plan=go_plan,
                version=version + 1,
            ),
            ensure_ascii=False,
        ),
    )
    return True


def audit_view(q):
    sources = rows(
        q,
        "select name,at,case when name=? then substr(json_extract(payload,'$.summary'),1,512) end as summary from sources",
        policy["source"],
    )
    for item in sources:
        if isinstance(item.get("summary"), str):
            item["summary"] = redaction.redact(item["summary"])
    return dict(
        events=rows(q, "select * from audit order by rowid desc limit 100"),
        sources=sources,
    )


def scoped_audit(q, actor, scope):
    data = audit_view(q)
    if scope is None:
        return data
    if not scope:
        data["events"] = [e for e in data["events"] if e["actor"] == actor]
        return data
    ids = set(scope)
    for table, column in (("tasks", "id"), ("tasks", "run"), ("runs", "id")):
        for (value,) in q(
            f"select {column} from {table} where project in ({','.join('?' for _ in scope)})"
            if table == "tasks"
            else f"select r.id from runs r join tasks t on t.run=r.id where t.project in ({','.join('?' for _ in scope)})",
            tuple(scope),
        ):
            if value:
                ids.add(value)
    for table in ("goals", "proposals"):
        for (value,) in q(
            f"select id from {table} where project in ({','.join('?' for _ in scope)})",
            tuple(scope),
        ):
            ids.add(value)
    data["events"] = [
        e for e in data["events"] if e["detail"] in ids or e["actor"] == actor
    ]
    return data


def scope_overview(overview, scope):
    if scope is None:
        return overview
    for key in ("proposals", "goals", "versions", "captures"):
        if isinstance(overview.get(key), list):
            overview[key] = [
                x for x in overview[key]
                if isinstance(x, dict) and x.get("project") in scope
            ]
    if isinstance(overview.get("diagnostics"), list):
        overview["diagnostics"] = [
            x for x in overview["diagnostics"]
            if isinstance(x, dict) and x.get("project") in scope
        ]
    return overview


def pending_count(q):
    # Same decision badge as navigation.js, without loading diagnostics.
    return (
        q("select count(*) from decisions where choice is null").fetchone()[0]
        + q("select count(*) from proposals where status='pending'").fetchone()[0]
        + q("select count(*) from goals where status='pending'").fetchone()[0]
        + sum(
            1 for goal in goal_tracking.tracked(q, active_only=True)
            if goal["progress"]["can_accept"] or goal["progress"]["can_replan"]
        )
    )


def require_decision(ok, detail="状态已变化，请刷新"):
    """Only mark rejections known to precede any decision write."""
    if not ok:
        raise HTTPException(409, detail, headers={"X-Runloom-Decision": "rejected"})


def decision_guard(q, key):
    row = q(
        "select version,actor,choice from decision_guards where id=?", (key,)
    ).fetchone()
    return dict(row) if row else None


def change_guard(q, op, actor, key, choice):
    # The caller holds BEGIN IMMEDIATE. Keep a new version even on cancellation:
    # a delayed reservation from the previous screen must never re-acquire it.
    q(
        "insert or replace into decision_guards values(?,?,?,?)",
        (key, uuid.uuid4().hex, actor if choice else None, choice),
    )
    # Team audit is shared. Only owners should see the uncommitted choice.
    audit(q, actor, op, "登记待提交决定" if choice else "撤销未生效登记")
    return decision_guard(q, key)


def decision_receipt(q, actor, run_id, key):
    """Report the ledger result, never acknowledge a specific HTTP request."""
    row = q("select choice from decisions where id=? and run=?", (key, run_id)).fetchone()
    check(row, "无法核实原决策", 404)
    choice = row["choice"]
    result = dict(actor=actor, id=key, run=run_id, choice=choice, resolved_by=None)
    if choice is None:
        if guard := decision_guard(q, key):
            result["guard"] = guard
        return result
    check(choice in ("approve", "drop", "request_fix"), "决策结果异常")
    audit_rows = q(
        "select actor,detail from audit where event=? limit 2",
        (f"decisions/{key}/resolve",),
    ).fetchall()
    if len(audit_rows) == 1:
        who, recorded = audit_rows[0]
        if recorded == choice and isinstance(who, str) and who.split(":")[0] == "owner":
            result["resolved_by"] = who
    return result


def proposal_decision_page(q, followup, key):
    """Use the task/run link just verified in this transaction. Never pick a successor."""
    page = dict(pending_count=pending_count(q), item=None)
    if not followup or not key or followup.get("pending_id") != key:
        return page
    row = q(
        """select d.id,d.run,d.reason,d.target,d.created,r.history
           from decisions d join runs r on r.id=d.run
           where d.id=? and d.run=? and d.choice is null""",
        (key, followup["run"]),
    ).fetchone()
    if row:
        item = dict(row)
        history = json.loads(item.pop("history"))
        page["history"] = [
            dict(phase=h.get("phase"), verdict=h.get("verdict"), weak=bool(h.get("weak")))
            for h in history
        ]
        if guard := decision_guard(q, key):
            item["guard"] = guard
        item["can_request_fix"] = key in submissions.fix_candidates(q, key)
        page["item"] = item
    return page


def live_run(q, run_id: str) -> dict:
    row = q(
        """select r.id,r.phase,r.started,r.worker,r.history,t.grade,t.project,t.title,t.status
             from runs r join tasks t on t.run=r.id where r.id=?""",
        (run_id,),
    ).fetchone()
    check(row, "运行不存在", 404)
    r = dict(row)
    r["history"] = json.loads(r["history"])
    for c in rows(q, "select n,digest,signal from captures where run=?", run_id):
        h = r["history"][c["n"] - 1]
        h.update(
            artifact=str(c["n"]) + "-" + ledger.files[h["phase"]],
            digest=c["digest"],
            signal=c["signal"],
        )
    for h in r["history"]:
        if "review_scores" in h:
            try:
                valid_report = hashlib.sha256(h["report"].encode()).hexdigest() == h.get("digest")
            except (KeyError, AttributeError, UnicodeError):
                valid_report = False
            if not valid_report or review_scorecard.verified(
                h["review_scores"], h.get("review_scores_digest")
            ) is None:
                h.pop("review_scores", None)
                h["review_score_status"] = "invalid"
            h.pop("review_scores_digest", None)
    r["plan"] = chain(r["grade"])
    r["learning"] = evolution.binding(q, run_id, r["grade"])
    r["events"] = rows(
        q,
        "select at,actor,event from audit where detail=? order by rowid desc limit 80",
        run_id,
    )
    r["pending"] = rows(
        q, "select id,reason,target from decisions where run=? and choice is null", run_id
    )
    r["paused"] = bool(
        q(
            "select 1 from projects where name=? and paused=1", (r["project"],)
        ).fetchone()
        or q(
            "select 1 from agents where name=? and paused=1", (r["worker"],)
        ).fetchone()
    )
    return r


@app.get("/")
def index():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.api_route("/api/{op:path}", methods=["GET", "POST", "PUT"])
def api(
    request: Request, op: str, b: dict | None = None, authorization: str = Header("")
):
    a = next(
        (
            k
            for k, v in team.items()
            if secrets.compare_digest(authorization.encode(), ("Bearer " + v).encode())
        ),
        None,
    )
    check(a, "访问令牌无效", 401)
    role = a.split(":")[0]
    b = b or {}
    if op in ("batch/status", "batch/history"):
        check(request.method == "GET", "需要读取请求", 405)
        check(role == "owner", "仅负责人可核对批量操作", 403)
        with db(sweep=False, enforce_policy=True) as q:
            if op == "batch/history":
                ids = request.query_params.getlist("task")
                check(len(ids) == 1, "请指定一个任务编号", 422)
                result = queue_ops.batch_history(q, a, ids[0])
            else:
                result = queue_ops.batch_status(q, a, request.headers.get("X-Runloom-Batch-Ticket"))
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
    if op == "result":
        if isinstance(b.get("report"), str):
            b["report"] = redaction.redact(b["report"])
        api_policy.check_report(b)
    check(
        request.method != "GET" or op in ("state", "queue", "audit") or op.startswith("runs/"),
        "需要写请求",
        405,
    )
    path = op.split("/")
    source_read = (
        len(path) == 4 and path[0] == "runs"
        and path[2] in ("knowledge", "proposals", "proposal-status", "decision-status")
    )
    # Catch up an owner's stale decision inbox without expiring unrelated leases.
    snapshot = (
        op == "state" and request.method == "GET"
        and request.query_params.get("readonly") == "1"
    )
    if snapshot:
        check(role == "owner", "仅负责人可读取决策快照", 403)
    with db(sweep=not (source_read or snapshot), enforce_policy=True) as q:
        scope = (
            project_access.allowed(q, a)
            if role in ("member", "viewer")
            else None
        )
        if scope is not None and not scope:
            scope = set()
        if op.startswith("runs/"):
            check(role in ("owner", "member", "viewer"), "无权限", 403)
            if scope is not None:
                project_access.require_run(q, a, path[1])
            if role == "viewer":
                check(
                    api_policy.setting(q, "viewer-access"),
                    "报告正文未向只读用户开放",
                    403,
                )
            if source_read:
                check(request.method == "GET", "需要读取请求", 405)
                compare = request.query_params.get("compare")
                reviewing = path[2] == "proposals" and request.query_params.get("review") == "1"
                check(compare is None or reviewing, "请从待审提案对照历史知识", 422)
                if path[2] == "knowledge":
                    result = evolution.knowledge_source(q, path[1], path[3])
                elif path[2] == "decision-status":
                    check(role == "owner", "仅负责人可核实运行决策", 403)
                    result = decision_receipt(q, a, path[1], path[3])
                elif path[2] == "proposal-status":
                    check(role == "owner", "仅负责人可核实提案状态", 403)
                    result = dict(actor=a, **evolution.proposal_status(q, path[1], path[3]))
                    pending = request.query_params.getlist("pending")
                    if pending:
                        check(len(pending) == 1 and pending[0], "请指定唯一待决策项", 422)
                        result["decision_page"] = proposal_decision_page(
                            q, result.get("followup"), pending[0]
                        )
                elif reviewing:
                    check(role == "owner", "仅负责人可核查待审提案", 403)
                    result = evolution.pending_review(q, path[1], path[3], compare=compare)
                else:
                    result = evolution.proposal_source(q, path[1], path[3])
                return JSONResponse(result, headers={"Cache-Control": "no-store"})
            result = live_run(q, op[5:])
            if isinstance(result, dict):
                result["reviews"] = independent_review.history(q, path[1])
            return result
        if op == "reviews/policy":
            return independent_review.set_policy(q, a, b, now(), audit, check)
        if op == "reviews/submit":
            return independent_review.submit(q, a, b, now(), audit, check)
        issue_intake.guard(q, op, b)
        if op.startswith("product/"):
            check(request.method == "POST", "需要 POST", 405)
            return JSONResponse(product_model.handle(q, a, op, b), headers={"Cache-Control": "no-store"})
        if op.startswith("program/"):
            check(request.method == "POST", "需要 POST", 405)
            return JSONResponse(program.handle(q, a, op, b), headers={"Cache-Control": "no-store"})
        if op.startswith("loop/"):
            check(request.method == "POST", "需要 POST", 405)
            return JSONResponse(self_loop.handle(q, a, op, b), headers={"Cache-Control": "no-store"})
        if op == "issues/reconfirm":
            return issue_intake.reconfirm(q, a, b)
        if op.startswith("issues/"):
            return issue_intake.handle(q, a, op, b)
        pagination = None
        if op in ("state", "queue", "run-history", "audit"):
            check(role in ("owner", "member", "viewer"), "无权限", 403)
            if op == "state":
                pagination = dashboard_history.query(request.query_params)
        if op == "audit":
            check(request.method == "GET", "需要读取请求", 405)
            return dict(
                actor=a,
                audit_page=dict(pending_count=pending_count(q)),
                **scoped_audit(q, a, scope),
            )
        if op == "run-history":
            check(request.method == "POST", "需要查询请求", 405)
            ts, rs, info = dashboard_history.run_page(q, b)
        elif pagination:
            ts, info = dashboard_history.page(q, *pagination)
        elif op == "evolution/propose":
            # propose() verifies the referenced run and capture directly.
            ts = []
        else:
            ts = tasks(q, inbox=op in ("agent/inbox", "agent/report"))
        if scope is not None:
            ts = [t for t in ts if isinstance(t, dict) and t.get("project") in scope]
            if op == "run-history":
                visible_runs = set()
                if scope:
                    visible_runs = {
                        r[0]
                        for r in q(
                            "select r.id from runs r join tasks t on t.run=r.id where t.project in (%s)"
                            % ",".join("?" for _ in scope),
                            tuple(scope),
                        )
                    }
                rs = [r for r in rs if r["id"] in visible_runs]
        if op in ("state", "queue", "run-history", "self/grant") and role == "owner":
            self_scope.annotate(q, ts, self_scope.current(q))
        if role == "coordinator" and op == "agent/report":
            monitoring.watch(q, HEARTBEAT_TTL, audit)
            window = api_policy.setting(q, "quota")
            if window:
                runs = rows(q, "select id,phase,worker,started,history from runs")
                notify.quota(q, api_policy.summarize(runs, window), now())
            notify.flush(q, now())
        if op == "goals" or op.startswith(("agent/", "evolution/", "goals/")):
            return evolution.handle(q, a, op, b, ts)
        if op in (
            "state",
            "queue",
            "run-history",
            "web/grant",
            "claim/web",
            "batch/preview",
            "batch/confirm",
        ):
            grants = {
                x[0]
                for x in q(
                    "select g.task from web_grants g join web_scopes s on g.task=s.task where s.policy=?",
                    (policy["key"],),
                )
            }
            if op == "claim/web":
                check(
                    b.get(
                        "policy",
                        policy["key"] if os.getenv("RUNLOOM_WEB_ONLY") != "1" else None,
                    )
                    == policy["key"],
                    "公开测试配置不一致",
                )
            for t in ts:
                if (
                    t["project"] == policy["project"]
                    and t["grade"] == "S"
                    and policy["function"] in t["title"]
                    and "测试" in t["title"]
                    and evolution.clean(t["title"], 2000)
                ):
                    t["web_granted"] = t["id"] in grants
                    if t["status"] == "running" and not t["web_granted"]:
                        retry = q(
                            """select d.id,d.target,d.choice,w.policy,w.used
                            from decisions d join runs r on r.id=d.run
                            left join web_retries w on w.decision=d.id
                            where r.id=? and r.phase='evidence' and r.lease is null
                            order by d.rowid desc limit 1""",
                            (t["run"],),
                        ).fetchone()
                        if (
                            retry
                            and retry["target"] == "evidence"
                            and retry["choice"] == "approve"
                            and not retry["used"]
                        ):
                            t["web_retry"] = retry["id"]
                            t["web_granted"] = retry["policy"] == policy["key"]
        if op == "run-history":
            info["pending_count"] = pending_count(q)
            return dict(
                actor=a, tasks=ts, runs=rs, run_page=info, web_policy=policy,
                self_scope=self_scope.current(q) if role == "owner" else None,
                viewer_reports=bool(api_policy.setting(q, "viewer-access")),
            )
        if op == "state" or op == "queue":
            if op == "queue":
                return [t for t in ts if t["status"] == "queued"]
            agents = agent_view(q)
            window = api_policy.setting(q, "quota")
            history = {}
            if pagination:
                rs, ds = dashboard_history.related(q, ts)
                usage = dashboard_history.PageUsage(rs)
                overview = evolution.overview(q, decode=usage.decode)
                info["model_usage"], quota = usage.totals(q, window)
                history["history_page"] = info
            else:
                rs = rows(q, "select id,phase,worker,started,history from runs")
                quota = api_policy.summarize(rs, window)
                ds = rows(
                    q,
                    "select d.*,r.at resolved from decisions d left join resolution_times r using(id) order by created desc",
                )
                overview = evolution.overview(q)
            if scope is not None:
                visible_runs = set()
                if scope:
                    visible_runs = {
                        r[0]
                        for r in q(
                            "select r.id from runs r join tasks t on t.run=r.id where t.project in (%s)"
                            % ",".join("?" for _ in scope),
                            tuple(scope),
                        )
                    }
                rs = [r for r in rs if r["id"] in visible_runs]
                ds = [d for d in ds if d["run"] in visible_runs]
                overview = scope_overview(overview, scope)
            if role == "owner" and any(not d["choice"] for d in ds):
                candidates = submissions.fix_candidates(q)
                guards = {
                    r["id"]: dict(version=r["version"], actor=r["actor"], choice=r["choice"])
                    for r in q("select * from decision_guards")
                }
                for d in ds:
                    if d["id"] in guards:
                        d["guard"] = guards[d["id"]]
                    if d["id"] in candidates:
                        d["can_request_fix"] = True
            visible_projects = project_view(
                q, overview["diagnostics"] if pagination else ts, agents
            )
            issues = issue_intake.overview(q)
            if scope is not None:
                visible_projects = [
                    p for p in visible_projects if p["name"] in scope
                ]
                for agent in agents:
                    if isinstance(agent.get("projects"), list):
                        agent["projects"] = [
                            name for name in agent["projects"] if name in scope
                        ]
                agents = [
                    agent for agent in agents
                    if agent.get("projects") or not scope
                ]
                issues = [
                    item for item in issues
                    if item.get("project") in scope
                ]
            return dict(
                **history,
                actor=a,
                release_admission=release_admission.view(q),
                issues=issues,
                quota=quota,
                viewer_reports=bool(api_policy.setting(q, "viewer-access")),
                web_policy=policy,
                self_scope=self_scope.current(q) if role == "owner" else None,
                project_access=project_access.listing(q) if role == "owner" else None,
                watches=rows(q, "select * from watches"),
                evolution=overview,
                agents=agents,
                heartbeat_ttl=HEARTBEAT_TTL,
                projects=visible_projects,
                tasks=ts,
                runs=rs,
                decisions=ds,
                **scoped_audit(q, a, scope),
            )
        check(
            role == "owner"
            or role in ("member", "viewer")
            and op == "tasks"
            or role in ("member", "viewer")
            and len(path) == 3
            and path[0] == "decisions"
            and path[2] in ("reserve", "cancel", "resolve")
            or role == "worker"
            and op in ["claim", "claim/web", "result", "heartbeat", "progress"]
            or role == "collector"
            and op.startswith("ingest/")
            or role == "reviewer"
            and op == "reviews/submit",
            "无权限",
            403,
        )
        if op == "access/save":
            check(role == "owner", "仅负责人可配置项目权限", 403)
            target = b.get("actor")
            project = b.get("project")
            new_role = b.get("role") or None
            check(
                isinstance(target, str)
                and target in team
                and target.split(":", 1)[0] in ("member", "viewer", "owner")
                and target.split(":", 1)[0] != "owner",
                "身份无效",
                422,
            )
            check(
                isinstance(project, str)
                and evolution.clean(project, 80)
                and (
                    q("select 1 from projects where name=?", (project,)).fetchone()
                    or q("select 1 from tasks where project=? limit 1", (project,)).fetchone()
                    or q("select 1 from product_heads where project=?", (project,)).fetchone()
                ),
                "项目不存在",
                422,
            )
            check(new_role is None or new_role in project_access.ROLES, "项目角色无效", 422)
            project_access.assign(q, target, project, new_role)
            audit(
                q,
                a,
                "项目权限",
                json.dumps(
                    dict(actor=target, project=project, role=new_role),
                    ensure_ascii=False,
                ),
            )
            return True
        if op in ("quota", "viewer-access"):
            check(role == "owner", "仅负责人可配置", 403)
            value = api_policy.configure(q, op, b)
            audit(q, a, op, json.dumps(value))
            return True
        if op in ("batch/preview", "batch/confirm"):
            return queue_ops.batch(q, a, op, b, ts, audit, nextphase)
        if op == "self/grant":
            check(role == "owner", "需要负责人身份", 403)
            return self_scope.grant(q, a, b, ts, audit)
        if op == "web/grant":
            t = next((t for t in ts if t["id"] == b.get("id")), None)
            if "retry" in b:
                check(
                    t
                    and t.get("web_retry")
                    and t["web_retry"] == b["retry"]
                    and b.get("policy") == policy["key"]
                )
                allow = b.get("allow")
                check(type(allow) is bool and allow != t["web_granted"])
                if allow:
                    q(
                        "insert or replace into web_retries values(?,?,0)",
                        (b["retry"], policy["key"]),
                    )
                else:
                    q("delete from web_retries where decision=?", (b["retry"],))
                audit(
                    q,
                    a,
                    "授权单次证据复验" if allow else "撤回单次证据复验",
                    b["retry"],
                )
                return True
            check(
                t and t["status"] == "queued" and "web_granted" in t,
                "仅支持排队中且符合配置的公开测试",
            )
            allow = b.get("allow")
            check(type(allow) is bool and allow != t["web_granted"], "授权状态已变化")
            if allow:
                check(
                    b.get(
                        "policy",
                        policy["key"] if os.getenv("RUNLOOM_WEB_ONLY") != "1" else None,
                    )
                    == policy["key"],
                    "项目配置已变化",
                )
                q(
                    "insert or replace into web_scopes values(?,?)",
                    (t["id"], policy["key"]),
                )
                q(
                    "insert or replace into web_grants values(?,?,?)",
                    (t["id"], a, now()),
                )
            else:
                q("delete from web_grants where task=?", (t["id"],))
            audit(q, a, "授权公开测试" if allow else "撤回公开测试授权", t["id"])
            return True
        if op == "projects/save":
            return save_project(q, a, b)
        if op == "progress":
            check(role == "worker", "需要执行机身份", 403)
            step = b.get("step")
            check(isinstance(step, str) and step in PROGRESS, "未知执行事件", 422)
            r = q(
                "select phase,id from runs where id=? and worker=? and lease=?",
                (b.get("run"), a, b.get("lease")),
            ).fetchone()
            check(r)
            audit(q, a, r["phase"] + " · " + PROGRESS[step], r["id"])
            return True
        if op == "heartbeat":
            check(role == "worker", "需要执行机身份", 403)
            return heartbeat(q, a, b)
        if op == "agents/pause":
            name = b.get("name")
            paused = b.get("paused")
            check(role == "owner", "无权限", 403)
            check(
                name in worker_names() and type(paused) is bool, "执行机或状态无效", 422
            )
            q(
                "insert into agents(name,paused) values(?,?) on conflict(name) do update set paused=excluded.paused",
                (name, paused),
            )
            audit(q, a, "暂停派发" if paused else "恢复派发", name)
            return True
        if op == "tasks":
            if isinstance(b.get("project"), str):
                project_access.require(
                    q, a, b["project"], ("owner", "member"), "无权在该项目创建任务"
                )
            return queue_ops.create(q, a, b, ts, audit)
        if op == "queue/order" or (
            op.startswith("queue/") and op.endswith("/pin-next") and op.count("/") == 2
        ):
            check(role == "owner", "仅负责人可调整队列", 403)
            queue_ops.reorder(q, a, op, b, ts, audit)
        elif op.startswith("ingest/"):
            q(
                "insert or replace into sources values(?,?,?)",
                (op, now(), json.dumps(b)),
            )
            audit(q, a, op, "同步快照")
        elif op in ("claim", "claim/web"):
            return dispatch.claim(
                q, a, role, op, b, ts, audit, chain, self_scope.WORKER in team,
                trusted_routes=trusted_routes, heartbeat_ttl=HEARTBEAT_TTL,
            )
        elif op == "recover":
            r = q(
                "select * from runs where id=? and lease is not null", (b.get("id"),)
            ).fetchone()
            check(r and r["started"] == b.get("started") and b.get("confirmed") is True)
            decision(q, r["id"], "人工中止已确认，重新派发 " + r["phase"], r["phase"])
            audit(q, a, "撤销领取凭证", r["id"])
        elif op == "result":
            return submissions.submit(
                q,
                a,
                b,
                ts,
                check=check,
                now=now,
                audit=audit,
                decision=decision,
                nextphase=nextphase,
                chain=chain,
                trusted_routes=trusted_routes,
            )
        elif len(path) == 3 and path[0] == "decisions" and path[2] in ("reserve", "cancel", "resolve"):
            _, key, action = path
            d = q("select * from decisions where id=? and choice is null", (key,)).fetchone()
            require_decision(d)
            decision_project = project_access.run_project(q, d["run"])
            project_access.require(
                q, a, decision_project, ("owner",), "仅项目负责人可审批"
            )
            latest = q(
                "select id from decisions where run=? and choice is null order by rowid desc limit 1",
                (d["run"],),
            ).fetchone()
            require_decision(latest and latest["id"] == d["id"], "该决策已过期，请核查最新决策")
            if "run" in b:
                require_decision(b.get("run") == d["run"])
            if "project" in b:
                require_decision(b.get("project") == decision_project)
            guard = decision_guard(q, key)
            version = guard["version"] if guard else ""
            held = guard and guard["actor"] is not None
            choice = b.get("choice")
            if action in ("reserve", "cancel"):
                require_decision(b.get("run") == d["run"] and b.get("version") == version)
                if action == "cancel":
                    require_decision(held and b.get("confirm") is True)
                    return change_guard(q, op, a, key, None)
                require_decision(not held, "该决策已有提交登记，请先核实")
            elif guard:
                require_decision(
                    held and b.get("version") == version and guard["actor"] == a
                    and guard["choice"] == choice, "提交登记已变化，请先核实"
                )
            else:
                # Existing unversioned clients can still resolve untouched decisions.
                require_decision("version" not in b)
            require_decision(choice in ("approve", "drop", "request_fix"))
            target = d["target"]
            if choice == "request_fix":
                require_decision(
                    d["id"] in submissions.fix_candidates(q, d["id"]),
                    "当前决策不能退回修复",
                )
                target = "fix"
            elif choice == "drop":
                target = "dropped"
            if choice != "drop":
                require_decision(
                    supports_phase(q, d["run"], target),
                    "原执行机尚未声明目标阶段能力",
                )
            if action == "resolve" and choice != "drop":
                phase = q(
                    "select phase from runs where id=?", (d["run"],)
                ).fetchone()["phase"]
                check(
                    not independent_review.require_enabled(q, decision_project)
                    or independent_review.has_accepted(q, d["run"], phase),
                    "该项目要求独立评审记录",
                    409,
                )
            if action == "reserve":
                return change_guard(q, op, a, key, choice)
            q("delete from decision_guards where id=?", (key,))
            q("update decisions set choice=? where id=?", (choice, d["id"]))
            q("insert into resolution_times values(?,?)", (d["id"], now()))
            nextphase(q, d["run"], target)
            if target in ("dropped", "done"):
                project = q(
                    "select project from tasks where run=?", (d["run"],)
                ).fetchone()[0]
                evolution.assess(q, project)
            audit(q, a, op, choice)
            label = {"drop": "放弃", "request_fix": "退回修复"}.get(choice, "批准 " + target)
            audit(q, a, "决策 · " + label, d["run"])
        else:
            raise HTTPException(404)
        return True
