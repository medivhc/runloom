import sqlite3, json, os, secrets, time, uuid
from contextlib import contextmanager
from pathlib import Path
from fastapi import Request, FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from datetime import datetime, timezone

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
root = Path(os.getenv("DATA", "data"))
root.mkdir(mode=0o700, exist_ok=True)
config = root / "team.json"
if not config.exists():
    config.touch(mode=0o600)
    config.write_text(
        json.dumps(
            {
                r: secrets.token_urlsafe(32)
                for r in ["owner", "member", "viewer", "worker"]
            },
            indent=2,
        )
    )
team = json.loads(config.read_text())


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
    q("create table if not exists sources(name primary key,at,payload)")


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
    check(request.method != "GET" or op in ("state", "queue"), "需要写请求", 405)
    with db() as q:
        ts = tasks(q)
        if op == "state" or op == "queue":
            check(role in ("owner", "member", "viewer"), "无权限", 403)
            if op == "queue":
                return [t for t in ts if t["status"] == "queued"]
            rs = rows(q, "select id,phase,worker,started,history from runs")
            for r in rs:
                r["history"] = json.loads(r["history"])
            return dict(
                actor=a,
                agents=agent_view(q),
                tasks=ts,
                runs=rs,
                decisions=rows(q, "select * from decisions order by created desc"),
                events=rows(q, "select * from audit order by rowid desc limit 100"),
                sources=rows(
                    q,
                    "select name,at,case when name='ingest/nexus-next-web' then json_extract(payload,'$.summary') end as summary from sources",
                ),
            )
        check(
            role == "owner"
            or role == "member"
            and op == "tasks"
            or role == "worker"
            and op in ["claim", "result", "heartbeat"]
            or role == "collector"
            and op.startswith("ingest/"),
            "无权限",
            403,
        )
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
        elif op == "claim":
            check(role == "worker", "需要执行机身份", 403)
            if q("select 1 from agents where name=? and paused=1", (a,)).fetchone():
                return
            if q(
                "select 1 from runs where worker=? and lease is not null", (a,)
            ).fetchone():
                return
            for t in ts:
                if t["status"] == "running":
                    r = q("select * from runs where id=?", (t["run"],)).fetchone()
                    if (
                        r["worker"] == a
                        and not r["lease"]
                        and t["project"] in b.get("projects", [])
                    ):
                        break
            else:
                if q(
                    "select 1 from tasks join runs on tasks.run=runs.id where worker=? and status='running'",
                    (a,),
                ).fetchone():
                    return
                skips = []
                for t in ts:
                    if t["status"] != "queued":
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
            )
        elif op == "recover":
            r = q(
                "select * from runs where id=? and lease is not null", (b.get("id"),)
            ).fetchone()
            check(r and r["started"] == b.get("started") and b.get("confirmed") is True)
            decision(q, r["id"], "人工中止已确认，重新派发 " + r["phase"], r["phase"])
            audit(q, a, "撤销领取凭证", r["id"])
        elif op == "result":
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
            h.append(
                dict(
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
            nextphase(
                q, d["run"], d["target"] if b["choice"] == "approve" else "dropped"
            )
            audit(q, a, op, b["choice"])
        else:
            raise HTTPException(404)
        return True
