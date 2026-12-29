"""Opt-in paginated state projection; the unpaged legacy view is unchanged."""

import json
import re

from fastapi import HTTPException

import api_policy

TERMINAL = frozenset(("done", "dropped", "failed"))
MAX_LIMIT = 100


def query(params):
    limits, cursors = params.getlist("limit"), params.getlist("before")
    if not limits and not cursors:
        return None
    if (
        len(limits) != 1
        or not re.fullmatch(r"[1-9][0-9]{0,2}", limits[0])
        or int(limits[0]) > MAX_LIMIT
        or len(cursors) > 1
        or (
            cursors
            and (not 1 <= len(cursors[0]) <= 128 or not cursors[0].isprintable())
        )
    ):
        raise HTTPException(422, "无效历史分页参数")
    return int(limits[0]), cursors[0] if cursors else None


def page(q, limit, before):
    """Select the historical page and the transitive closure of pinned tasks."""
    terminal = tuple(TERMINAL)
    params = terminal
    boundary = ""
    if before is not None:
        cursor = q("select created,status from tasks where id=?", (before,)).fetchone()
        if cursor is None or cursor["status"] not in TERMINAL:
            raise HTTPException(409, "历史分页位置已变化，请重新读取")
        boundary = " and (created,id) < (?,?)"
        params += (cursor["created"], before)
    ids = [
        r[0]
        for r in q(
            "select id from tasks where status in (?,?,?)"
            + boundary
            + " order by created desc,id desc limit ?",
            (*params, limit + 1),
        )
    ]
    selected = ids[:limit]
    pinned = {
        r[0]
        for r in q(
            """select id from tasks where status is null or status not in (?,?,?)
           or run in (select run from decisions where choice is null)""",
            terminal,
        )
    }
    # UNION (not UNION ALL) stops at cycles and shared predecessors. One JSON
    # parameter also works when the active queue exceeds SQLite's bind limit.
    tasks = [
        dict(r)
        for r in q(
            """with recursive visible(id) as (
           select value from json_each(?)
           union
           select t.dep from visible v join tasks t on t.id=v.id where t.dep is not null
        )
        select t.* from tasks t left join queue_order o using(id)
        where t.id in (select id from visible)
        order by pos is null,pos,created desc,t.rowid""",
            (json.dumps(list(pinned.union(selected))),),
        )
    ]
    retained = {t["id"] for t in tasks}
    missing = {t["dep"] for t in tasks if t["dep"] is not None} - retained
    totals = dict(q("select status,count(*) from tasks group by status"))
    count = sum(totals.get(s, 0) for s in TERMINAL)
    return tasks, dict(
        limit=limit,
        total_terminal=count,
        selected_ids=selected,
        next_before=selected[-1] if len(ids) > limit else None,
        has_more=len(ids) > limit,
        active_count=sum(totals.values()) - count,
        pinned_ids=sorted(pinned),
        dependency_ids=sorted(retained - pinned - set(selected)),
        missing_dependency_ids=sorted(missing),
        totals=totals,
    )


def related(q, tasks):
    ids = {t["run"] for t in tasks if t["run"] is not None}
    ids.update(r[0] for r in q("select run from decisions where choice is null"))
    params = (json.dumps(list(ids)),)
    runs = [
        dict(r)
        for r in q(
            """select id,phase,worker,started from runs
           where id in (select value from json_each(?)) order by rowid""",
            params,
        )
    ]
    decisions = [
        dict(r)
        for r in q(
            """select d.*,r.at resolved from decisions d left join resolution_times r using(id)
           where d.choice is null or d.run in (select value from json_each(?))
           order by created desc,d.rowid""",
            params,
        )
    ]
    return runs, decisions


class PageUsage:
    """Request-local accounting shared with the required project diagnostics."""

    def __init__(self, runs):
        self.visible = {r["id"]: r for r in runs}
        self.by_run = {}

    def decode(self, run, raw):
        events = json.loads(raw)
        if run in self.visible:
            self.visible[run]["history"] = api_policy.stage_summaries(events)
        # Keep only accounting fields, never the unselected report bodies.
        fields = []
        for h in events:
            # Preserve the legacy failure on a missing report, even off-page.
            if not isinstance(h["report"], str):
                raise ValueError("Invalid stage report")
            fields.append((h["model"], h["verdict"], h.get("at"), h.get("usage")))
        self.by_run[run] = fields
        return events

    def totals(self, q, window):
        # Diagnostics iterate by project. Restore the original runs table order
        # for model ordering and floating-point sums, including unattached runs.
        models = {}
        quota = api_policy.Quota(window)
        for (run,) in q("select id from runs order by rowid"):
            if run not in self.by_run:
                self.decode(
                    run, q("select history from runs where id=?", (run,)).fetchone()[0]
                )
            for model, verdict, at, usage in self.by_run.pop(run):
                if model not in models:
                    models[model] = dict(
                        model=model,
                        total=0,
                        fail=0,
                        input=0,
                        output=0,
                        usd=0.0,
                        input_reports=0,
                        output_reports=0,
                        cost_reports=0,
                    )
                item = models[model]
                item["total"] += 1
                item["fail"] += verdict in ("BLOCKED", "FAIL", "PARTIAL")
                for field, count in (
                    ("input", "input_reports"),
                    ("output", "output_reports"),
                    ("usd", "cost_reports"),
                ):
                    if usage and usage.get(field) is not None:
                        item[field] += usage[field]
                        item[count] += 1
                quota.add(at, usage)
        return list(models.values()), quota.summary()
