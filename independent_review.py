"""Independent reviewer records kept by the server, separate from the worker."""

import hashlib
from fastapi import HTTPException

import delivery
import project_access
import redaction

VERDICTS = {"PASS", "PARTIAL", "FAIL", "CHANGES_REQUESTED", "BLOCKED"}


def init(q):
    q(
        """create table if not exists independent_reviews(
        id text primary key, run text not null, phase text not null,
        reviewer text not null, model text not null, verdict text not null,
        report text not null, digest text not null, created text not null)"""
    )
    q(
        """create table if not exists review_policy(
        project text primary key, required integer not null)"""
    )


def require_enabled(q, project):
    return bool(
        q(
            "select 1 from review_policy where project=? and required=1",
            (project,),
        ).fetchone()
    )


def set_policy(q, actor, b, now, audit, check):
    check(actor.split(":", 1)[0] == "owner", "仅负责人可配置独立评审", 403)
    project = b.get("project")
    required = b.get("required")
    check(
        isinstance(project, str)
        and 0 < len(project.strip()) <= 80
        and project.strip() == project
        and type(required) is bool,
        "项目或独立评审开关无效",
        422,
    )
    exists = q("select 1 from projects where name=?", (project,)).fetchone() or q(
        "select 1 from tasks where project=? limit 1", (project,)
    ).fetchone()
    check(exists, "项目不存在", 422)
    q(
        "insert into review_policy(project,required) values(?,?) "
        "on conflict(project) do update set required=excluded.required",
        (project, int(required)),
    )
    audit(q, actor, "独立评审开关", project + "=" + ("on" if required else "off"))
    return True


def submit(q, actor, b, now, audit, check):
    check(actor.split(":", 1)[0] == "reviewer", "需要独立评审身份", 403)
    run = b.get("run")
    phase = b.get("phase")
    verdict = b.get("verdict")
    report = b.get("report")
    model = b.get("model")
    check(isinstance(run, str) and run, "运行编号无效", 422)
    row = q(
        "select r.phase,r.worker,t.project from runs r join tasks t on t.run=r.id where r.id=?",
        (run,),
    ).fetchone()
    check(row, "运行不存在", 404)
    check(actor.split(":", 1)[0] == "reviewer", "需要独立评审身份", 403)
    check(phase == row["phase"], "评审阶段与当前运行不一致，请刷新", 409)
    check(
        isinstance(model, str)
        and 0 < len(model.strip()) <= 100
        and model.isprintable()
        and verdict in VERDICTS,
        "评审结论或模型无效",
        422,
    )
    check(actor != row["worker"], "评审身份必须独立于执行机", 403)
    problem = delivery.report_error(report)
    if problem:
        raise HTTPException(*problem)
    report = redaction.redact(report)
    check(report.strip(), "评审报告不能为空", 422)
    digest = hashlib.sha256(report.encode("utf-8")).hexdigest()
    existing = q(
        "select id from independent_reviews where run=? and phase=? and reviewer=? and digest=?",
        (run, phase, actor, digest),
    ).fetchone()
    if existing:
        return dict(id=existing["id"], digest=digest)
    key = hashlib.sha256(
        (run + ":" + phase + ":" + actor + ":" + digest).encode()
    ).hexdigest()[:12]
    q(
        "insert into independent_reviews values(?,?,?,?,?,?,?,?,?)",
        (key, run, phase, actor, model.strip(), verdict, report, digest, now),
    )
    audit(q, actor, "独立评审 · " + verdict, key)
    return dict(id=key, digest=digest)


def history(q, run):
    return [
        dict(r)
        for r in q(
            "select id,run,phase,reviewer,model,verdict,report,digest,created from independent_reviews where run=? order by created",
            (run,),
        )
    ]


def report(q, run, review_id):
    row = q(
        "select * from independent_reviews where run=? and id=?",
        (run, review_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "评审记录不存在")
    return dict(row)


def has_accepted(q, run, phase):
    return bool(
        q(
            "select 1 from independent_reviews where run=? and phase=? and verdict in ('PASS','PARTIAL') limit 1",
            (run, phase),
        ).fetchone()
    )
