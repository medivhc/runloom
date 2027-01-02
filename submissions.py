"""Bind each submitted report to its lease, registered route and decision gates."""

import json
from collections.abc import Callable
from fastapi.responses import JSONResponse

import delivery
import evolution
import review_scorecard
from verdicts import ACCEPTED, requires_triage, triage_open, valid


def init(q: Callable) -> None:
    q("create table if not exists claim_routes(run text primary key,model text)")


def route(q: Callable, actor: str, phase: str) -> str | None:
    row = q("select routes from agents where name=?", (actor,)).fetchone()
    routes = json.loads(row[0]) if row else {}
    return routes.get(phase, routes.get("default"))


def bind(q: Callable, actor: str, run: str, phase: str, trusted_routes) -> str | None:
    reported = route(q, actor, phase)
    model = trusted_routes.expected(actor, phase) if trusted_routes.enforced else reported
    q("insert or replace into claim_routes values(?,?)", (run, model))
    return model


def owner_recheck(q, run, phase):
    # Durable even if the worker restarts or re-verification is retried.
    return phase == "re-verify" and q(
        "select 1 from decisions where run=? and choice='request_fix' limit 1", (run,)
    ).fetchone() is not None


def fix_candidates(q, decision_id=None):
    """Only offer a return from a passing review that would otherwise advance."""
    eligible = set()
    for key, phase, raw in q(
        """select d.id,r.phase,json_extract(r.history,'$[#-1]') from decisions d
           join runs r on r.id=d.run join tasks t on t.id=r.task and t.run=r.id
           where d.choice is null and t.status='awaiting_decision' and r.lease is null
             and (? is null or d.id=?)
             and ((r.phase='review' and d.target in ('evidence','re-verify'))
               or (r.phase='re-verify' and d.target in ('evidence','product-review')))""",
        (decision_id, decision_id),
    ):
        last = json.loads(raw) if raw else {}
        opened = last.get("triage_open")
        if (
            last.get("phase") == phase
            and last.get("verdict") in ACCEPTED
            and type(opened) is int
            and opened > 0
        ):
            eligible.add(key)
    return eligible


def submit(
    q: Callable,
    a: str,
    b: dict,
    ts: list,
    *,
    check: Callable,
    now: Callable,
    audit: Callable,
    decision: Callable,
    nextphase: Callable,
    chain: Callable,
    trusted_routes,
) -> bool | str | JSONResponse:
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
        valid(v)
        and isinstance(m, str)
        and m.strip()
        and isinstance(b.get("report"), str)
        and b["report"].strip()
        and isinstance(b.get("session"), str)
        and b["session"].strip(),
        "交卷不完整",
        422,
    )
    pinned = q("select model from claim_routes where run=?", (r["id"],)).fetchone()
    if (
        not pinned
        or pinned[0] != m
        or route(q, a, p) != m
        or (trusted_routes.enforced and trusted_routes.expected(a, p) != m)
    ):
        # Returning instead of raising preserves the audit record in this transaction.
        audit(q, a, "拒绝交卷 · 模型路由不符 " + p, r["id"])
        return JSONResponse(
            {"detail": "交卷模型与领取时或当前心跳路由不符"}, status_code=409
        )
    required = requires_triage(p, b["report"], rework=owner_recheck(q, r["id"], p))
    opened = triage_open(b["report"]) if required else None
    check(
        not required or opened is not None,
        "须填写唯一一行 TRIAGE: open=N，计数须与段内开放条目一致",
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
    card = None
    if "review_score_status" in b:
        check(p in review_scorecard.PHASES and b["review_score_status"] == "invalid"
              and "review_scores" not in b, "评分状态无效", 422)
    if "review_scores" in b:
        check(p in review_scorecard.PHASES, "评分只允许评审阶段", 422)
        try:
            card = review_scorecard.validate(b["review_scores"])
        except ValueError:
            check(False, "评审评分结构无效", 422)
        check(review_scorecard.safe_text(card, evolution.clean), "评分证据格式或内容无效", 422)
    h.append(
        dict(
            usage=usage,
            context_ack=ack,
            phase=p,
            started=r["started"],
            at=now(),
            by=a,
            model=m,
            route_authority=trusted_routes.mode,
            session=b["session"],
            weak=weak,
            triage_open=opened,
            verdict=v,
            report=b["report"],
        )
    )
    if card is not None:
        h[-1]["review_scores"] = card
        h[-1]["review_scores_digest"] = review_scorecard.digest(card)
    elif b.get("review_score_status") == "invalid":
        h[-1]["review_score_status"] = "invalid"
    i = r["id"]
    q("update runs set history=? where id=?", (json.dumps(h), i))
    if ticket is not None:
        q(
            "insert into receipts values(?,?,?,?,?)",
            (a, ticket, delivery.digest(b), i, len(h)),
        )
    signal = evolution.capture(q, i, len(h), h[-1])
    audit(q, a, p + " " + v, i)
    advance(
        q, i, p, t["grade"], v, signal, weak, opened, decision, nextphase, chain
    )
    return True


def advance(
    q: Callable,
    run: str,
    phase: str,
    grade: str,
    verdict: str,
    signal: str,
    weak: bool,
    opened: int | None,
    decision: Callable,
    nextphase: Callable,
    chain: Callable,
) -> None:
    reasons = []
    if weak:
        reasons.append("同模型评审，须负责人确认放行")
    if opened:
        reasons.append(f"TRIAGE 有 {opened} 个开放项，须负责人确认处置")
    if verdict == "BLOCKED":
        target = phase
        reasons.append("执行受阻，核查后重试 " + phase)
    elif phase == "review" and verdict == "CHANGES_REQUESTED":
        target = "fix"
    elif verdict not in ACCEPTED:
        target = {
            "contract-review": "grill",
            "re-verify": "fix",
            "product-review": "fix",
        }.get(phase, phase)
        reasons.append(phase + " " + verdict)
    elif phase == "review":
        target = "evidence" if grade == "S" else "re-verify"
    elif phase == "contract-review":
        target = "develop"
        reasons.append("确认范围并批准开发")
    elif phase == "evidence":
        if signal == "NOT_RUN":
            target = "evidence"
            reasons.append("存在未验证项，要求重新核查")
        else:
            target = "done"
            reasons.append("验收归档（不执行合并或发布）")
    else:
        sequence = chain(grade)
        target = sequence[sequence.index(phase) + 1]
    if reasons:
        decision(q, run, "；".join(reasons), target)
    else:
        nextphase(q, run, target)
