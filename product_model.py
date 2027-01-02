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


def text_ok(value, limit):
    return (
        isinstance(value, str) and bool(value.strip())
        and len(value) <= limit and len(value.encode("utf-8", errors="surrogatepass")) <= limit
        and all(c.isprintable() or c in ("\n", "\t", "\r") for c in value)
        and not SENSITIVE.search(value)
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
            else:
                result = revise(q, actor, project, current, new)
        q("update product_proposals set status=?,result=?,reviewer=?,resolved=? where id=?",
          ("approved" if action == "approve" else "rejected", result, actor, now(), key))
        audit(q, actor, "确认产品进化" if action == "approve" else "拒绝产品进化", key)
        return dict(id=key, result=result)
    check(False, "未知产品接口", 404)
