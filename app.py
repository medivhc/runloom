import sqlite3, json, os, secrets, time, uuid, subprocess, sys
import evolution
import ledger
import monitoring
import delivery
from web_policy import policy
from contextlib import asynccontextmanager
from contextlib import contextmanager
from pathlib import Path
from fastapi import Request, FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from datetime import datetime, timezone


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
    try:
        yield
    finally:
        if proc:
            proc.terminate()
            proc.wait(timeout=5)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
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
if "coordinator" not in team:
    team["coordinator"] = secrets.token_urlsafe(32)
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
def db():
    c = sqlite3.connect(root / "state.db", timeout=10)
    c.row_factory = sqlite3.Row
    try:
        with c:
            c.execute("begin immediate")
            yield c.execute
    finally:
        c.close()


with db() as q:
    q(
        "create table if not exists tasks(id primary key,title,project,grade,eta,dep,status,created,run)"
    )
    q("create table if not exists queue_order(id primary key,pos)")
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
    q(
        "create table if not exists batches(id text primary key,actor text,items text,created real,confirmed text)"
    )
    q("create table if not exists watches(run text primary key,issue text,since real)")
    q("create table if not exists resources(worker text primary key,metrics text)")
    q("create table if not exists web_scopes(task text primary key,policy text)")
    q(
        "create table if not exists receipts(worker text,id text,digest text,run text,n integer,primary key(worker,id))"
    )
    evolution.init(q)
    evolution.backfill(q)


def rows(q, s, *a):
    return [dict(r) for r in q(s, a)]


def audit(q, a, e, d):
    q("insert into audit values(?,?,?,?)", (now(), a, e, d))


def chain(g):
    return (
        ([] if g == "S" else ["grill", "contract-review"])
        + ["develop", "review", "fix", "re-verify"]
        + (["product-review"] if g == "L" else [])
        + ["evidence"]
    )


def tasks(q):
    return rows(
        q,
        "select t.* from tasks t left join queue_order o using(id) order by pos is null,pos,created desc",
    )


def nextphase(q, r, p):
    q("update runs set phase=?,lease=null,started=null where id=?", (p, r))
    q(
        "update tasks set status=? where run=?",
        ("done" if p == "done" else "dropped" if p == "dropped" else "running", r),
    )


def decision(q, r, reason, target):
    q("insert into decisions values(?,?,?,?,null,?)", (uid(), r, reason, target, now()))
    q("update tasks set status='awaiting_decision' where run=?", (r,))
    q("update runs set lease=null where id=?", (r,))


HEARTBEAT_TTL = 45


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
        seen = record and record["seen"]
        age = max(0, int(time.time() - seen)) if seen else None
        result.append(
            dict(
                name=name,
                age=age,
                metrics=resources.get(name),
                online=age is not None and age < HEARTBEAT_TTL,
                paused=bool(record and record["paused"]),
                run=active.get(name),
                projects=json.loads(record["projects"]) if record else [],
                routes=json.loads(record["routes"]) if record else {},
            )
        )
    return result


def heartbeat(q, actor, b):
    projects = b.get("projects")
    routes = b.get("routes")

    def label(x):
        return (
            isinstance(x, str)
            and 0 < len(x) <= 128
            and x.isprintable()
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
    if not old or not old["seen"] or time.time() - old["seen"] >= HEARTBEAT_TTL:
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


def project_view(q, ts, agents):
    policies = {r["name"]: dict(r) for r in q("select * from projects")}
    names = (
        set(policies)
        | {t["project"] for t in ts}
        | {p for a in agents for p in a["projects"]}
    )
    return [
        policies.get(name, dict(name=name, paused=0, worker=None, version=0))
        for name in sorted(names)
    ]


def save_project(q, actor, b):
    name = b.get("name")
    worker = b.get("worker")
    version = b.get("version")
    check(
        isinstance(name, str)
        and name.isprintable()
        and 0 < len(name) <= 80
        and name.strip() == name
        and type(version) is int
        and version >= 0
        and type(b.get("paused")) is bool
        and (worker is None or worker in worker_names()),
        "项目、执行机或版本无效",
        422,
    )
    previous = q("select * from projects where name=?", (name,)).fetchone()
    check(version == (previous["version"] if previous else 0), "项目配置已变化，请刷新")
    if worker:
        check(
            not q(
                """select 1 from tasks t join runs r on t.run=r.id
            where t.project=? and t.status in ('running','awaiting_decision') and r.worker!=?""",
                (name, worker),
            ).fetchone(),
            "请先完成现有运行，再切换执行机",
        )
    q(
        "insert or replace into projects values(?,?,?,?)",
        (name, b["paused"], worker, version + 1),
    )
    audit(
        q,
        actor,
        "项目派发配置",
        json.dumps(
            dict(name=name, worker=worker, paused=b["paused"], version=version + 1),
            ensure_ascii=False,
        ),
    )
    return True


def live_run(q, run_id):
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
    r["plan"] = chain(r["grade"])
    r["learning"] = evolution.binding(q, run_id, r["grade"])
    r["events"] = rows(
        q,
        "select at,actor,event from audit where detail=? order by rowid desc limit 80",
        run_id,
    )
    r["pending"] = rows(
        q, "select reason,target from decisions where run=? and choice is null", run_id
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
            if secrets.compare_digest(authorization, "Bearer " + v)
        ),
        None,
    )
    check(a, "访问令牌无效", 401)
    role = a.split(":")[0]
    b = b or {}
    check(
        request.method != "GET" or op in ("state", "queue") or op.startswith("runs/"),
        "需要写请求",
        405,
    )
    with db() as q:
        if op.startswith("runs/"):
            check(role in ("owner", "member", "viewer"), "无权限", 403)
            return live_run(q, op[5:])
        ts = tasks(q)
        if role == "coordinator" and op == "agent/report":
            monitoring.watch(q, HEARTBEAT_TTL, audit)
        if op == "goals" or op.startswith(("agent/", "evolution/", "goals/")):
            return evolution.handle(q, a, op, b, ts)
        if op in (
            "state",
            "queue",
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
        if op == "state" or op == "queue":
            check(role in ("owner", "member", "viewer"), "无权限", 403)
            if op == "queue":
                return [t for t in ts if t["status"] == "queued"]
            rs = rows(q, "select id,phase,worker,started,history from runs")
            for r in rs:
                r["history"] = json.loads(r["history"])
            agents = agent_view(q)
            return dict(
                actor=a,
                web_policy=policy,
                watches=rows(q, "select * from watches"),
                evolution=evolution.overview(q),
                agents=agents,
                projects=project_view(q, ts, agents),
                tasks=ts,
                runs=rs,
                decisions=rows(
                    q,
                    "select d.*,r.at resolved from decisions d left join resolution_times r using(id) order by created desc",
                ),
                events=rows(q, "select * from audit order by rowid desc limit 100"),
                sources=rows(
                    q,
                    "select name,at,case when name=? then json_extract(payload,'$.summary') end as summary from sources",
                    policy["source"],
                ),
            )
        check(
            role == "owner"
            or role == "member"
            and op == "tasks"
            or role == "worker"
            and op in ["claim", "claim/web", "result", "heartbeat", "progress"]
            or role == "collector"
            and op.startswith("ingest/"),
            "无权限",
            403,
        )
        if op in ("batch/preview", "batch/confirm"):
            check(role == "owner", "仅负责人可操作", 403)

            def manifest(ids):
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
                        t["dep"] in ids
                        and t["id"] not in ids
                        and t["status"] == "queued"
                        for t in ts
                    ),
                    "清单外有任务依赖这些任务",
                )
                return items

            if op == "batch/preview":
                items = manifest(b.get("ids"))
                ticket = uid() + uid()
                q(
                    "insert into batches values(?,?,?,?,null)",
                    (ticket, a, json.dumps(items, ensure_ascii=False), time.time()),
                )
                audit(q, a, "预览批量放弃 " + ticket, ", ".join(t["id"] for t in items))
                return dict(ticket=ticket, items=items)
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
                10 <= time.time() - order["created"] <= 300,
                "请等待 10 秒，超过 5 分钟需要重新预览",
            )
            items = json.loads(order["items"])
            ids = [t["id"] for t in items]
            check(manifest(ids) == items, "清单有变，请重新核对")
            q("update batches set confirmed=? where id=?", (now(), ticket))
            audit(q, a, "确认批量放弃 " + ticket, ", ".join(ids))
            for i in ids:
                q("delete from queue_order where id=?", (i,))
                q("delete from web_grants where task=?", (i,))
                q("update tasks set status='dropped' where id=?", (i,))
                audit(q, a, "批量放弃完成 " + ticket, i)
            return True
        if op == "web/grant":
            t = next((t for t in ts if t["id"] == b.get("id")), None)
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
            i = uid()
            check(
                isinstance(b.get("title"), str)
                and 0 < len(b["title"].strip()) <= 2000
                and b.get("grade") in ["S", "M", "L"]
                and isinstance(b.get("eta"), int)
                and 0 < b["eta"] <= 43200
                and isinstance(b.get("project"), str)
                and 0 < len(b["project"]) <= 80,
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
        if op == "queue/order" or op.endswith("/pin-next"):
            ids = [t["id"] for t in ts if t["status"] == "queued"]
            if op == "queue/order":
                new = b.get("task_ids", [])
            else:
                i = op.split("/")[-2]
                new = [i] + [x for x in ids if x != i]
            check(sorted(ids) == sorted(new) and b.get("before", ids) == ids)
            for n, i in enumerate(new):
                q("update queue_order set pos=? where id=?", (n, i))
            audit(q, a, op, str(new))
        elif op.startswith("ingest/"):
            q(
                "insert or replace into sources values(?,?,?)",
                (op, now(), json.dumps(b)),
            )
            audit(q, a, op, "同步快照")
        elif op in ("claim", "claim/web"):
            if a == "worker" and os.getenv("RUNLOOM_WEB_ONLY") == "1":
                check(op == "claim/web", "此执行机仅允许领取已授权的公开测试", 403)

            check(role == "worker", "需要执行机身份", 403)
            if q("select 1 from agents where name=? and paused=1", (a,)).fetchone():
                return
            if q(
                "select 1 from runs where worker=? and lease is not null", (a,)
            ).fetchone():
                return
            excluded = {
                x["name"]
                for x in q(
                    "select name from projects where paused=1 or worker!=?", (a,)
                )
            }
            for t in ts:
                if t["status"] == "running" and t["project"] not in excluded:
                    r = q("select * from runs where id=?", (t["run"],)).fetchone()
                    if (
                        r["worker"] == a
                        and (op != "claim/web" or t.get("web_granted"))
                        and not r["lease"]
                        and t["project"] in b.get("projects", [])
                    ):
                        break
            else:
                skips = []
                for t in ts:
                    if t["status"] != "queued":
                        continue
                    if op == "claim/web" and not t.get("web_granted"):
                        skips.append(
                            t["id"]
                            + (
                                " 未授权公开测试"
                                if "web_granted" in t
                                else " 超出公开测试范围"
                            )
                        )
                        continue
                    if t["project"] in excluded:
                        skips.append(t["id"] + " 项目暂停或指定其他执行机")
                        continue
                    if t["project"] not in b.get("projects", []):
                        skips.append(t["id"] + " 项目不匹配")
                        continue
                    if t["dep"] and not any(
                        x["id"] == t["dep"] and x["status"] == "done" for x in ts
                    ):
                        skips.append(t["id"] + " 等待依赖")
                        continue
                    break
                else:
                    return
                i = uid()
                audit(q, a, "按队列派发", ", ".join(skips + [t["id"]]))
                q("delete from queue_order where id=?", (t["id"],))
                q("update tasks set status='running',run=? where id=?", (i, t["id"]))
                q(
                    "insert into runs values(?,?,?,?,null,null,'[]')",
                    (i, t["id"], chain(t["grade"])[0], a),
                )
                r = q("select * from runs where id=?", (i,)).fetchone()
            token = uid() + uid()
            q("update runs set lease=?,started=? where id=?", (token, now(), r["id"]))
            audit(q, a, "领取 " + r["phase"], r["id"])
            t.update(run=r["id"], status="running")
            return dict(
                task=t,
                run=r["id"],
                phase=r["phase"],
                lease=token,
                history=json.loads(r["history"]),
                learning=evolution.context(q, r["id"], t),
            )
        elif op == "recover":
            r = q(
                "select * from runs where id=? and lease is not null", (b.get("id"),)
            ).fetchone()
            check(r and r["started"] == b.get("started") and b.get("confirmed") is True)
            decision(q, r["id"], "人工中止已确认，重新派发 " + r["phase"], r["phase"])
            audit(q, a, "撤销领取凭证", r["id"])
        elif op == "result":
            ticket = b.get("delivery")
            if ticket is not None:
                check(
                    isinstance(ticket, str) and len(ticket) == 32 and ticket.isalnum(),
                    "无效交卷编号",
                    422,
                )
                previous = q(
                    "select * from receipts where worker=? and id=?", (a, ticket)
                ).fetchone()
                if previous:
                    check(previous["digest"] == delivery.digest(b), "交卷内容发生变化")
                    count = q(
                        "select json_array_length(history) from runs where id=?",
                        (previous["run"],),
                    ).fetchone()[0]
                    return True if count == previous["n"] else "historical"
            r = q(
                "select * from runs where id=? and worker=? and lease=?",
                (b.get("run"), a, b.get("lease")),
            ).fetchone()
            check(r)
            t = next(x for x in ts if x["run"] == r["id"])
            p = r["phase"]
            h = json.loads(r["history"])
            v = b.get("verdict")
            m = b.get("model")
            check(
                v
                in [
                    "PASS",
                    "APPROVED",
                    "CHANGES_REQUESTED",
                    "BLOCKED",
                    "FAIL",
                    "PARTIAL",
                ]
                and m
                and b.get("report", "").strip()
                and b.get("session"),
                "交卷不完整",
                422,
            )
            check(all(x["session"] != b["session"] for x in h), "必须换会话")
            if p == "contract-review" and v != "BLOCKED":
                check(
                    m != next(x["model"] for x in reversed(h) if x["phase"] == "grill"),
                    "规格评审必须换模型",
                )
            weak = p in ["review", "re-verify"] and any(
                x["model"] == m and x["phase"] in ["develop", "fix"] for x in h
            )
            learning = evolution.binding(q, r["id"], t["grade"])
            receipt = b.get("context_ack", {})
            ack = (
                bool(learning["experiment"])
                and receipt
                == {
                    "version": learning["version"],
                    "rules": [x["id"] for x in learning["rules"]],
                }
                and any(x["id"] == learning["experiment"] for x in learning["rules"])
            )
            usage = b.get("usage")
            if usage is not None:
                check(
                    isinstance(usage, dict)
                    and set(usage) <= {"input", "output", "usd"}
                    and all(
                        type(usage.get(k)) is int and 0 <= usage[k] < 10**12
                        for k in ("input", "output")
                    )
                    and type(usage.get("usd", 0)) in (int, float)
                    and 0 <= usage.get("usd", 0) < 10**8,
                    "无效用量",
                    422,
                )
            h.append(
                dict(
                    usage=usage,
                    context_ack=ack,
                    phase=p,
                    started=r["started"],
                    at=now(),
                    by=a,
                    model=m,
                    session=b["session"],
                    weak=weak,
                    verdict=v,
                    report=b["report"],
                )
            )
            i = r["id"]
            q("update runs set history=? where id=?", (json.dumps(h), i))
            if ticket is not None:
                q(
                    "insert into receipts values(?,?,?,?,?)",
                    (a, ticket, delivery.digest(b), i, len(h)),
                )
            evolution.capture(q, i, len(h), h[-1])
            audit(q, a, p + " " + v, i)
            seq = chain(t["grade"])
            if (
                p == "evidence"
                and "NOT_RUN" in b["report"]
                and v in ("APPROVED", "PASS")
            ):
                decision(q, i, "存在未验证项，要求重新核查", "evidence")
            elif v == "BLOCKED":
                decision(q, i, "执行受阻，核查后重试 " + p, p)
            elif p == "review" and v == "CHANGES_REQUESTED":
                nextphase(q, i, "fix")
            elif v not in ["PASS", "APPROVED"]:
                decision(
                    q,
                    i,
                    p + " " + v,
                    {
                        "contract-review": "grill",
                        "re-verify": "fix",
                        "product-review": "fix",
                    }.get(p, p),
                )
            elif p == "contract-review":
                decision(q, i, "确认范围并批准开发", "develop")
            elif p == "evidence":
                decision(q, i, "验收归档（不执行合并或发布）", "done")
            elif p == "review" and t["grade"] == "S":
                nextphase(q, i, "evidence")
            else:
                nextphase(q, i, seq[seq.index(p) + 1])
        elif op.startswith("decisions/") and op.endswith("/resolve"):
            d = q(
                "select * from decisions where id=? and choice is null",
                (op.split("/")[1],),
            ).fetchone()
            check(d and b.get("choice") in ["approve", "drop"])
            q("update decisions set choice=? where id=?", (b["choice"], d["id"]))
            q("insert into resolution_times values(?,?)", (d["id"], now()))
            nextphase(
                q, d["run"], d["target"] if b["choice"] == "approve" else "dropped"
            )
            if b["choice"] == "drop" or d["target"] == "done":
                project = q(
                    "select project from tasks where run=?", (d["run"],)
                ).fetchone()[0]
                evolution.assess(q, project)
            audit(q, a, op, b["choice"])
            audit(
                q,
                a,
                "决策 · "
                + ("放弃" if b["choice"] == "drop" else "批准 " + d["target"]),
                d["run"],
            )
        else:
            raise HTTPException(404)
        return True
