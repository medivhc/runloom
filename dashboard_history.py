"""Opt-in paginated state projection; the unpaged legacy view is unchanged."""

from collections import Counter
import re

from fastapi import HTTPException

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
        or (cursors and (not 1 <= len(cursors[0]) <= 128 or not cursors[0].isprintable()))
    ):
        raise HTTPException(422, "无效历史分页参数")
    return int(limits[0]), cursors[0] if cursors else None


def model_usage(runs):
    """Global totals, independent of selected history; missing is not zero."""
    models = {}
    for run in runs:
        for event in run["history"]:
            model = event["model"]
            item = models.setdefault(model, dict(
                model=model, total=0, fail=0, input=0, output=0, usd=0.0,
                input_reports=0, output_reports=0, cost_reports=0,
            ))
            item["total"] += 1
            item["fail"] += event["verdict"] in ("BLOCKED", "FAIL", "PARTIAL")
            usage = event.get("usage") or {}
            for field, count in (("input", "input_reports"), ("output", "output_reports"), ("usd", "cost_reports")):
                if usage.get(field) is not None:
                    item[field] += usage[field]
                    item[count] += 1
    return list(models.values())


def project(tasks, runs, decisions, limit, before):
    """Select historical rows with a stable created/id cursor, plus pinned context."""
    by_id = {t["id"]: t for t in tasks}
    terminal = [t for t in tasks if t["status"] in TERMINAL]
    active = {t["id"] for t in tasks if t["status"] not in TERMINAL}
    def key(task):
        return task["created"], task["id"]

    terminal.sort(key=key, reverse=True)
    if before is not None:
        cursor = by_id.get(before)
        if cursor is None or cursor["status"] not in TERMINAL:
            raise HTTPException(409, "历史分页位置已变化，请重新读取")
        eligible = [t for t in terminal if key(t) < key(cursor)]
    else:
        eligible = terminal
    page = eligible[:limit]
    selected_ids = {t["id"] for t in page}
    pending_runs = {d["run"] for d in decisions if d["choice"] is None}
    pinned = active | {t["id"] for t in tasks if t["run"] in pending_runs}
    retained = selected_ids | pinned
    # A visible queued item, a historical row, or a pending decision must never
    # silently lose its dependency even when the dependency is outside the page.
    missing = set()
    stack = list(retained)
    while stack:
        dep = by_id[stack.pop()]["dep"]
        if dep is None or dep in retained:
            continue
        if dep not in by_id:
            missing.add(dep)
            continue
        retained.add(dep)
        stack.append(dep)
    visible_tasks = [t for t in tasks if t["id"] in retained]
    visible_runs = pending_runs | {t["run"] for t in visible_tasks if t["run"] is not None}
    has_more = len(eligible) > limit
    return (
        visible_tasks,
        [r for r in runs if r["id"] in visible_runs],
        [d for d in decisions if d["choice"] is None or d["run"] in visible_runs],
        dict(
            limit=limit,
            total_terminal=len(terminal),
            selected_ids=[t["id"] for t in page],
            next_before=page[-1]["id"] if has_more else None,
            has_more=has_more,
            active_count=len(active),
            pinned_ids=sorted(pinned),
            dependency_ids=sorted(retained - pinned - selected_ids),
            missing_dependency_ids=sorted(missing),
            totals=dict(Counter(t["status"] for t in tasks)),
            model_usage=model_usage(runs),
        ),
    )
