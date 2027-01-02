"""Project-scoped visibility and operation permissions.

Legacy single-team deployments keep one global owner/member/viewer token that
covers every project. Once an owner assigns any project role to an identity,
that identity is restricted to the assigned projects and roles only. Global
owners (team identity prefix ``owner``) and machine identities are never
scoped.
"""

from fastapi import HTTPException

ROLES = ("owner", "member", "viewer")
GLOBAL = {"owner", "worker", "coordinator", "collector"}


def init(q):
    q(
        """create table if not exists project_access(
        actor text not null, project text not null, role text not null
            check(role in ('owner','member','viewer')),
        primary key(actor, project))"""
    )
    q("create table if not exists scoped_identities(actor text primary key)")


def _base(actor):
    return actor.split(":", 1)[0]


def mappings(q, actor):
    rows = q(
        "select project,role from project_access where actor=? order by project",
        (actor,),
    )
    return {r["project"]: r["role"] for r in rows}


def _scoped(q, actor):
    return bool(
        q("select 1 from scoped_identities where actor=?", (actor,)).fetchone()
    )


def allowed(q, actor):
    """Return the set of visible projects, or None when the identity is global."""
    if _base(actor) in GLOBAL:
        return None
    if not _scoped(q, actor):
        return None
    return set(mappings(q, actor))


def role(q, actor, project):
    base = _base(actor)
    if base == "owner":
        return "owner"
    if base in ("worker", "coordinator", "collector"):
        return base
    if not _scoped(q, actor):
        return base if base in ROLES else None
    return mappings(q, actor).get(project)


def require(q, actor, project, roles, message="无权访问该项目"):
    if role(q, actor, project) not in roles:
        raise HTTPException(403, message)


def run_project(q, run):
    row = q(
        "select t.project from runs r join tasks t on t.run=r.id where r.id=?",
        (run,),
    ).fetchone()
    return row["project"] if row else None


def require_run(q, actor, run, roles=ROLES, message="无权访问该项目"):
    project = run_project(q, run)
    if project is None or role(q, actor, project) not in roles:
        raise HTTPException(403, message)
    return project


def assign(q, target, project, role):
    q("insert or ignore into scoped_identities(actor) values(?)", (target,))
    if role is None:
        q(
            "delete from project_access where actor=? and project=?",
            (target, project),
        )
    else:
        q(
            """insert into project_access(actor,project,role) values(?,?,?)
            on conflict(actor,project) do update set role=excluded.role""",
            (target, project, role),
        )


def listing(q):
    return [
        dict(actor=r["actor"], project=r["project"], role=r["role"])
        for r in q(
            "select actor,project,role from project_access order by project,actor"
        )
    ]
