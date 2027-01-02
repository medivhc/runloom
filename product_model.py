"""Versioned product intent. Agents propose; only owner revises accepted intent."""

import hashlib
import json

import project_access

from evolution import SENSITIVE, audit, check, clean, goal_action, now, uid


def init(q):
    q("""create table if not exists product_revisions(
        id text primary key, project text not null, parent text, digest text not null,
        document text not null, actor text not null, created text not null)""")
    q("""create table if not exists product_heads(
        project text primary key, revision text not null)""")
    q("""create table if not exists product_proposals(
        id text primary key, project text not null, base text not null,
        kind text not null, target text not null, replacement text not null,
        rationale text not null, evidence text not null, actor text not null,
        fingerprint text not null, status text not null, result text,
        reviewer text, created text not null, resolved text,
        unique(base,fingerprint))""")
    q("create index if not exists product_revisions_project on product_revisions(project)")
    q("create index if not exists product_proposals_project_base on product_proposals(project,base)")
    q("""create index if not exists product_proposals_project_result
         on product_proposals(project,kind,status,result)""")
    q("""create table if not exists product_requirements(
        project text not null, key text not null, text text not null,
        active integer not null, source_revision text,
        created text not null, updated text not null,
        primary key(project,key))""")
    q("""create table if not exists product_requirement_links(
        project text not null, requirement text not null, kind text not null,
        ref text not null, actor text not null, created text not null,
        primary key(project,requirement,kind,ref))""")
    q("""create table if not exists product_requirement_history_migrations(
        project text primary key, status text not null, updated text not null)""")
    backfill_requirement_history(q)


def text_ok(value, limit):
    return (
        isinstance(value, str) and bool(value.strip())
        and len(value) <= limit and len(value.encode("utf-8", errors="surrogatepass")) <= limit
        and all(c.isprintable() or c in ("\n", "\t", "\r") for c in value)
        and not SENSITIVE.search(value)
    )


def extract_requirements(doc):
    """Extract stable requirement anchors from bullet or plain body lines.

    Keys are content hashes of whitespace-normalized text, so rewording
    creates a new requirement while unrelated document edits keep old links.
    """
    items, seen = [], set()
    fence = None
    for raw in doc.splitlines():
        line = raw.strip()
        # An opening fence may carry a language tag. A closing fence must
        # use the same marker, at least its opening length, with no body.
        if line and line[0] in ("`", "~"):
            marker = line[0]
            count = len(line) - len(line.lstrip(marker))
            if count >= 3:
                if fence is None:
                    # A backtick fence info string cannot contain backticks.
                    # Keep inline examples from opening an unterminated block.
                    if marker == "`" and marker in line[count:]:
                        continue
                    fence = (marker, count)
                    continue
                if marker == fence[0] and count >= fence[1] and not line[count:].strip():
                    fence = None
                    continue
        if fence is not None or not line or line.startswith("#"):
            continue
        if line[:2] in ("- ", "* ", "+ "):
            line = line[2:].strip()
        elif len(line) > 2 and line[0].isdigit() and line[1:2] in (".", ")"):
            line = line[2:].strip()
        text = " ".join(line.split())
        if not text:
            continue
        key = hashlib.sha256(text.encode()).hexdigest()[:12]
        if key in seen:
            continue
        seen.add(key)
        items.append((key, text))
    return items


def requirement_key(text):
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:12]


HISTORY_REVISION_LIMIT = 2048
HISTORY_ANCHOR_LIMIT = 100_000


def _history_snapshot(q, project, current):
    """Recover only anchors and uniquely approved goals in the verified lineage."""
    approved_count = q(
        """select count(*) from product_proposals
           where project=? and kind='goal' and status='approved'""", (project,),
    ).fetchone()[0]
    if approved_count > HISTORY_ANCHOR_LIMIT:
        return "history_limit", {}, []
    proposals = q(
        """with unique_goals as (
               select result from product_proposals
               where project=? and kind='goal' and status='approved'
               group by result having count(*)=1
           )
           select p.base,p.target,p.result,p.reviewer,p.resolved
           from product_proposals p join unique_goals u on u.result=p.result
             join goals g on g.id=p.result and g.project=p.project
           where p.project=? and p.kind='goal' and p.status='approved'
             and p.reviewer is not null and p.resolved is not null""",
        (project, project),
    ).fetchall()
    by_revision = {}
    for proposal in proposals:
        by_revision.setdefault(proposal["base"], []).append(proposal)
    rows, links, seen = {}, [], set()
    revision_id = current
    while revision_id is not None:
        if revision_id in seen:
            return "invalid_history", {}, []
        if len(seen) >= HISTORY_REVISION_LIMIT:
            return "history_limit", {}, []
        seen.add(revision_id)
        row = q(
            """select id,parent,document,digest,created from product_revisions
               where project=? and id=?""", (project, revision_id),
        ).fetchone()
        if not row or not text_ok(row["document"], 65536):
            return "invalid_history", {}, []
        try:
            digest = hashlib.sha256(row["document"].encode()).hexdigest()
        except UnicodeError:
            return "invalid_history", {}, []
        if digest != row["digest"]:
            return "invalid_history", {}, []
        anchors = dict(extract_requirements(row["document"]))
        for key, text in anchors.items():
            if key not in rows:
                if len(rows) >= HISTORY_ANCHOR_LIMIT:
                    return "history_limit", {}, []
                rows[key] = [
                    project, key, text, int(revision_id == current),
                    revision_id, row["created"], row["created"],
                ]
            elif rows[key][2] != text:
                return "invalid_history", {}, []
            else:
                # Traversing backward retains the latest exact source revision,
                # and recovers the earliest known creation time.
                rows[key][5] = row["created"]
        for proposal in by_revision.get(revision_id, ()):
            target = proposal["target"]
            if not isinstance(target, str) or not proposal["reviewer"] or not proposal["resolved"]:
                continue
            key = requirement_key(target)
            if anchors.get(key) == " ".join(target.split()):
                links.append((project, key, "goal", proposal["result"],
                              proposal["reviewer"], proposal["resolved"]))
        revision_id = row["parent"]
    return "complete", rows, links


def backfill_requirement_history(q):
    """One transaction at startup; no writes during coverage queries."""
    heads = q(
        """select h.project,h.revision from product_heads h
           left join product_requirement_history_migrations m
             on m.project=h.project
           where m.status is null or m.status!='complete'"""
    ).fetchall()
    for head_row in heads:
        project = head_row["project"]
        status, rows, links = _history_snapshot(q, project, head_row["revision"])
        if status == "complete":
            for row in rows.values():
                q("insert or ignore into product_requirements values(?,?,?,?,?,?,?)", row)
            for link in links:
                q("insert or ignore into product_requirement_links values(?,?,?,?,?,?)", link)
        q("""insert into product_requirement_history_migrations values(?,?,?)
             on conflict(project) do update set status=excluded.status,updated=excluded.updated""",
          (project, status, now()))


def _sync_requirements(q, project, revision, doc):
    stamp = now()
    current = dict(extract_requirements(doc))
    for key, text in current.items():
        row = q(
            "select key from product_requirements where project=? and key=?",
            (project, key),
        ).fetchone()
        if row:
            q(
                """update product_requirements set text=?,active=1,
                   source_revision=?,updated=? where project=? and key=?""",
                (text, revision, stamp, project, key),
            )
        else:
            q(
                "insert into product_requirements values(?,?,?,?,?,?,?)",
                (project, key, text, 1, revision, stamp, stamp),
            )
    for row in q(
        "select key from product_requirements where project=? and active=1",
        (project,),
    ).fetchall():
        if row["key"] not in current:
            q(
                "update product_requirements set active=0,updated=? where project=? and key=?",
                (stamp, project, row["key"]),
            )


def head(q, project):
    row = q("select revision from product_heads where project=?", (project,)).fetchone()
    return row["revision"] if row else None


def revision(q, project, key):
    row = q("select * from product_revisions where project=? and id=?", (project, key)).fetchone()
    check(row, "产品文档版本不存在", 404)
    return dict(row)


def revise(q, actor, project, base, doc):
    check(text_ok(doc, 65536), "文档须为非空文本、不含凭据，最多 64 KiB", 422)
    check(head(q, project) == base, "产品文档已变化，请读取当前版本", 409)
    if base and revision(q, project, base)["document"] == doc:
        return base
    key = uid()
    q("insert into product_revisions values(?,?,?,?,?,?,?)",
      (key, project, base, hashlib.sha256(doc.encode()).hexdigest(), doc, actor, now()))
    q("insert into product_heads values(?,?) on conflict(project) do update set revision=excluded.revision",
      (project, key))
    _sync_requirements(q, project, key, doc)
    if base is None:
        q("insert or ignore into product_requirement_history_migrations values(?,?,?)",
          (project, "complete", now()))
    audit(q, actor, "产品文档版本", key)
    return key


def patched(doc, kind, target, replacement):
    if kind == "add":
        check(target == "" and text_ok(replacement, 8192), "新增内容无效", 422)
        return doc + "\n\n" + replacement
    check(text_ok(target, 8192) and doc.count(target) == 1, "原文必须唯一匹配", 409)
    if kind == "goal":
        check(clean(replacement, 600) and len(replacement) <= 600, "可验证目标必须为非空单行文字", 422)
        return doc
    if kind == "remove":
        check(replacement == "", "删除不能同时替换", 422)
    else:
        check(text_ok(replacement, 8192) and target != replacement, "新内容无效", 422)
    return doc.replace(target, replacement, 1)


def _goal_evidence(q, goal):
    plan = json.loads(goal["plan"] or "[]")
    tasks = []
    done = verified = 0
    for step in plan:
        task_id = step.get("task")
        if not task_id:
            continue
        task = q(
            "select id,title,status,run from tasks where id=?", (task_id,)
        ).fetchone()
        if not task:
            continue
        tasks.append(dict(
            id=task["id"], title=task["title"], status=task["status"],
        ))
        if task["status"] == "done" and task["run"]:
            done += 1
            run = q("select history from runs where id=?", (task["run"],)).fetchone()
            history = json.loads(run["history"] or "[]") if run else []
            if history:
                last = history[-1]
                capture = q(
                    "select phase,signal,digest from captures where run=? and n=?",
                    (task["run"], len(history)),
                ).fetchone()
                if (
                    capture and capture["phase"] == "evidence"
                    and last.get("phase") == "evidence"
                    and capture["signal"] in ("PASS", "LESSON")
                    and hashlib.sha256(last.get("report", "").encode()).hexdigest()
                    == capture["digest"]
                ):
                    verified += 1
    return dict(
        status=goal["status"], tasks=tasks, total=len(tasks), done=done,
        verified=verified,
        accepted=goal["status"] == "accepted"
        and bool(plan) and len(tasks) == len(plan) == done == verified
        and bool(q("select 1 from goal_acceptance where goal=?", (goal["id"],)).fetchone()),
    )


def coverage(q, project, actor):
    role = project_access.role(q, actor, project)
    check(role in ("owner", "member", "coordinator"), "无权访问该项目", 403)
    current = head(q, project)
    doc = revision(q, project, current)["document"] if current else ""
    extracted = dict(extract_requirements(doc))
    rows = [dict(r) for r in q(
        "select * from product_requirements where project=? order by rowid",
        (project,),
    )]
    known = {r["key"] for r in rows}
    for key, text in extracted.items():
        if key not in known:
            rows.append(dict(
                project=project, key=key, text=text, active=1,
                source_revision=current, created=None, updated=None,
            ))
    requirements = []
    stale_goals, stale_tasks = {}, {}
    summary = dict(
        total=0, active=0, accepted=0, in_progress=0,
        uncovered=0, stale=0, retired=0,
    )
    for row in rows:
        active = row["active"] == 1 and row["key"] in extracted
        links = []
        for link in q(
            """select kind,ref from product_requirement_links
               where project=? and requirement=? order by rowid""",
            (project, row["key"]),
        ):
            item = dict(kind=link["kind"], ref=link["ref"])
            if link["kind"] == "goal":
                goal = q(
                    """select id,project,goal,status,plan,created from goals
                       where id=?""",
                    (link["ref"],),
                ).fetchone()
                if goal and goal["project"] == project:
                    summary_goal = _goal_evidence(q, goal)
                    item["goal"] = summary_goal
                    item["status"] = goal["status"]
                    # A manual link is context, not proof that a different
                    # approved goal delivered this exact requirement.
                    approved = q(
                        """select target,reviewer,resolved from product_proposals where project=?
                           and kind='goal' and status='approved' and result=?""",
                        (project, goal["id"]),
                    ).fetchall()
                    item["binding"] = "approved_proposal" if (
                        len(approved) == 1 and approved[0]["reviewer"] and approved[0]["resolved"]
                        and isinstance(approved[0]["target"], str)
                        and requirement_key(approved[0]["target"]) == row["key"]
                        and " ".join(approved[0]["target"].split()) == row["text"]
                    ) else "manual_reference"
                    if (
                        not active
                        and goal["status"] not in ("accepted", "rejected", "dropped")
                    ):
                        stale_goals[goal["id"]] = dict(
                            id=goal["id"], goal=goal["goal"], status=goal["status"],
                            requirement=row["key"], text=row["text"],
                        )
                    for task in summary_goal["tasks"]:
                        if not active and task["status"] not in ("done", "dropped"):
                            stale_tasks[task["id"]] = dict(
                                id=task["id"], title=task["title"],
                                status=task["status"], goal=goal["id"],
                                requirement=row["key"], text=row["text"],
                            )
            links.append(item)
        goals = [x["goal"] for x in links if x.get("goal")]
        if not active:
            state = "stale" if goals else "retired"
        elif any(x["goal"]["accepted"] for x in links
                 if x.get("binding") == "approved_proposal"):
            state = "accepted"
        elif any(x["goal"]["status"] not in ("rejected", "dropped", "accepted")
                 for x in links if x.get("binding") == "approved_proposal"):
            state = "in_progress"
        else:
            state = "uncovered"
        summary["total"] += 1
        if active:
            summary["active"] += 1
        summary[state] += 1
        requirements.append(dict(
            key=row["key"], text=row["text"], active=active,
            state=state, links=links,
        ))
    migration = q(
        "select status from product_requirement_history_migrations where project=?", (project,)
    ).fetchone()
    return dict(
        project=project, revision=current,
        history_status=migration["status"] if migration else "not_initialized",
        summary=summary, requirements=requirements,
        stale_tasks=list(stale_tasks.values()),
        stale_goals=list(stale_goals.values()),
    )


def handle(q, actor, op, b):
    base_role = actor.split(":")[0]
    check(base_role in ("owner", "member", "coordinator", "viewer"), "无权限", 403)
    if op == "product/list":
        # Keyset pagination stays bounded and does not require a configured repo.
        after = b.get("after", "")
        check(set(b) <= {"after"} and isinstance(after, str)
              and (after == "" or (clean(after, 80) and len(after) <= 80)),
              "产品列表游标无效", 422)
        scope = project_access.allowed(q, actor)
        # Global viewers retain the previous deny policy; project-scoped roles
        # may be granted product access explicitly as member or owner.
        if scope is None:
            check(base_role in ("owner", "member", "coordinator"), "无权限", 403)
        rows = [dict(r) for r in q(
            """select h.project, r.id revision, r.digest, r.created,
                      (select count(*) from product_proposals p
                       where p.project=h.project and p.base=h.revision and p.status='pending')
                       pending
               from product_heads h join product_revisions r on r.id=h.revision
               where h.project>? and (? or exists (
                   select 1 from project_access a where a.actor=? and a.project=h.project
                   and a.role in ('owner','member')))
               order by h.project limit 51""", (after, scope is None, actor))]
        return dict(items=rows[:50], next=rows[49]["project"] if len(rows) > 50 else None)
    project = b.get("project")
    check(clean(project, 80) and len(project) <= 80, "项目标识无效", 422)
    project = project.strip()
    role = project_access.role(q, actor, project)
    check(role in ("owner", "member", "coordinator"), "无权访问该项目", 403)
    current = head(q, project)
    if op == "product/view":
        key = b.get("revision", current)
        check(key is None or (isinstance(key, str) and len(key) == 12), "版本标识无效", 422)
        if key is None:
            check(current is None, "须指定有效版本", 422)
            return dict(current=None, revision=None, history=[], proposals=[])
        doc = revision(q, project, key)
        history = [dict(r) for r in q(
            "select id,parent,digest,actor,created from product_revisions where project=? order by rowid desc limit 20", (project,))]
        proposals = [dict(r) for r in q(
            """select p.*,g.status goal_status from product_proposals p
               left join goals g on p.kind='goal' and g.id=p.result
               where p.project=? and p.base=? order by p.rowid desc limit 100""",
            (project, key))]
        return dict(current=current, revision=doc, history=history, proposals=proposals)
    if op == "product/coverage":
        check(set(b) <= {"project"}, "覆盖查询不接受额外字段", 422)
        return coverage(q, project, actor)
    if op == "product/link":
        check(role in ("owner", "member"), "仅负责人或成员可关联目标", 403)
        req, goal_id = b.get("requirement"), b.get("goal")
        check(isinstance(req, str) and isinstance(goal_id, str), "关联参数无效", 422)
        req_row = q(
            "select key from product_requirements where project=? and key=?",
            (project, req),
        ).fetchone()
        if not req_row and current:
            doc = revision(q, project, current)["document"]
            matched = next(
                ((k, t) for k, t in extract_requirements(doc) if k == req), None
            )
            if matched:
                stamp = now()
                q(
                    "insert or ignore into product_requirements values(?,?,?,?,?,?,?)",
                    (project, req, matched[1], 1, current, stamp, stamp),
                )
                req_row = req
        check(req_row, "需求锚点不存在", 422)
        goal = q("select id,project from goals where id=?", (goal_id,)).fetchone()
        check(goal and goal["project"] == project, "目标不属于该项目", 409)
        q(
            "insert or ignore into product_requirement_links values(?,?,?,?,?,?)",
            (project, req, "goal", goal_id, actor, now()),
        )
        audit(q, actor, "关联需求与目标", req + "/" + goal_id)
        return True
    if op == "product/revise":
        check(role == "owner", "仅负责人可修改产品意图", 403)
        check("base" in b and (b["base"] is None or isinstance(b["base"], str)), "须指定基础版本", 422)
        return revise(q, actor, project, b["base"], b.get("document"))
    if op == "product/propose":
        base = b.get("base")
        check(isinstance(base, str) and base == current, "产品文档已变化，请读取当前版本", 409)
        doc = revision(q, project, base)["document"]
        kind, target, replacement = b.get("kind"), b.get("target", ""), b.get("replacement", "")
        rationale, evidence = b.get("rationale"), b.get("evidence")
        check(kind in ("add", "change", "remove", "goal")
              and isinstance(target, str) and isinstance(replacement, str)
              and text_ok(rationale, 2000) and text_ok(evidence, 2000), "提议内容无效", 422)
        proposed = patched(doc, kind, target, replacement)
        check(text_ok(proposed, 65536), "候选文档无效或超过限制", 422)
        fingerprint = hashlib.sha256(json.dumps(
            [kind, target, replacement, rationale, evidence], ensure_ascii=True,
            separators=(",", ":")).encode()).hexdigest()
        prior = q("select id from product_proposals where base=? and fingerprint=?",
                  (base, fingerprint)).fetchone()
        if prior:
            return prior["id"]
        key = uid()
        q("insert into product_proposals values(?,?,?,?,?,?,?,?,?,?,'pending',null,null,?,null)",
          (key, project, base, kind, target, replacement, rationale, evidence, actor, fingerprint, now()))
        audit(q, actor, "提出产品进化", key)
        return key
    if op == "product/resolve":
        check(role == "owner", "仅负责人可确认产品方向", 403)
        key, action = b.get("id"), b.get("action")
        check(isinstance(key, str) and action in ("approve", "reject"), "提议或决定无效", 422)
        row = q("select * from product_proposals where id=? and project=?", (key, project)).fetchone()
        check(row, "产品提议不存在", 404)
        check(row["status"] == "pending", "提议已处理", 409)
        result = None
        if action == "approve":
            check(row["base"] == current, "产品文档已变化，不能批准旧提议", 409)
            doc = revision(q, project, current)["document"]
            new = patched(doc, row["kind"], row["target"], row["replacement"])
            if row["kind"] == "goal":
                # Keep the accepted intent immutable; this only creates the
                # existing open goal, never an approved plan or runnable task.
                source = " ".join(row["target"].split())[:220]
                result = goal_action(q, actor, "goals", dict(
                    project=project,
                    external=False,
                    goal=f"产品版本 {current} · 原文：{source} · 验收目标：{row['replacement']}",
                ))
                req_key = requirement_key(row["target"])
                text = " ".join(row["target"].split())
                active = int(any(k == req_key for k, _ in extract_requirements(doc)))
                stamp = now()
                known_req = q(
                    "select key from product_requirements where project=? and key=?",
                    (project, req_key),
                ).fetchone()
                if known_req:
                    q(
                        """update product_requirements set active=?,updated=?
                           where project=? and key=?""",
                        (active, stamp, project, req_key),
                    )
                else:
                    q(
                        "insert into product_requirements values(?,?,?,?,?,?,?)",
                        (project, req_key, text, active, current, stamp, stamp),
                    )
                q(
                    """insert or ignore into product_requirement_links
                       values(?,?,?,?,?,?)""",
                    (project, req_key, "goal", result, actor, stamp),
                )
            else:
                result = revise(q, actor, project, current, new)
        q("update product_proposals set status=?,result=?,reviewer=?,resolved=? where id=?",
          ("approved" if action == "approve" else "rejected", result, actor, now(), key))
        audit(q, actor, "确认产品进化" if action == "approve" else "拒绝产品进化", key)
        return dict(id=key, result=result)
    check(False, "未知产品接口", 404)
