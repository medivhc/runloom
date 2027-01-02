"""Cross-subproject coordination for a shared product vision.

The owner configures the parent objective, subproject contracts, dependency
edges, shared resources and integration evidence. The coordinator and team can
read the same graph; the view computes blocked work, bottlenecks and an
editable ROI ranking without starting tasks or calling a model.
"""

import math

import project_access
from evolution import audit, check, clean, now, uid


def init(q):
    q(
        """create table if not exists programs(
        id text primary key, name text not null, objective text not null,
        constraints text not null, status text not null, actor text not null,
        created text not null, updated text not null)"""
    )
    q(
        """create table if not exists program_projects(
        program text not null, project text not null, requirement text not null,
        capability text not null, expected_value integer not null,
        estimated_cost integer not null, priority integer not null,
        status text not null, updated text not null,
        primary key(program, project))"""
    )
    q(
        """create table if not exists program_dependencies(
        program text not null, from_project text not null, to_project text not null,
        requirement text not null, status text not null, evidence_id text,
        updated text not null, primary key(program, from_project, to_project))"""
    )
    q(
        """create table if not exists program_resources(
        program text not null, name text not null, capacity real not null,
        unit text not null, primary key(program, name))"""
    )
    q(
        """create table if not exists program_allocations(
        program text not null, resource text not null, project text not null,
        amount real not null, primary key(program, resource, project))"""
    )
    q(
        """create table if not exists program_evidence(
        id text primary key, program text not null, project text not null,
        kind text not null, ref text not null, summary text not null,
        actor text not null, created text not null)"""
    )
    q(
        "create index if not exists program_evidence_program on program_evidence(program)"
    )


def _number(value, upper=1e9):
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and 0 <= value <= upper
    )


def _program(q, key):
    row = q("select * from programs where id=?", (key,)).fetchone()
    check(row, "项目群不存在", 404)
    return dict(row)


def _project(q, program, name):
    row = q(
        "select * from program_projects where program=? and project=?",
        (program, name),
    ).fetchone()
    check(row, "子项目未加入该项目群", 422)
    return dict(row)


def _visible(actor, scope, *projects):
    return scope is None or all(p in scope for p in projects)


def _cycle(edges):
    adjacency = {}
    for edge in edges:
        adjacency.setdefault(edge["from_project"], []).append(edge["to_project"])
    state = {}

    def visit(node):
        if state.get(node) == 1:
            return True
        if state.get(node) == 2:
            return False
        state[node] = 1
        for nxt in adjacency.get(node, []):
            if visit(nxt):
                return True
        state[node] = 2
        return False

    return any(visit(node) for node in list(adjacency))


def _handle_program(q, actor, op, b):
    role = actor.split(":", 1)[0]
    if op == "program/list":
        check(role in ("owner", "coordinator", "member", "viewer"), "无权限", 403)
        scope = project_access.allowed(q, actor)
        result = []
        for item in q("select * from programs order by updated desc"):
            linked = [r["project"] for r in q(
                "select project from program_projects where program=?", (item["id"],)
            )]
            if scope is not None and not any(p in scope for p in linked):
                continue
            result.append(dict(
                id=item["id"], name=item["name"], status=item["status"],
                objective=item["objective"],
                projects=sum(1 for p in linked if scope is None or p in scope),
                updated=item["updated"],
            ))
        return dict(programs=result)
    if op == "program/save":
        check(role == "owner", "仅负责人可调整项目群", 403)
        name, objective = b.get("name"), b.get("objective")
        constraints = b.get("constraints", "")
        status = b.get("status", "active")
        check(clean(name, 120) and clean(objective, 1000), "项目群名称或目标无效", 422)
        check(isinstance(constraints, str) and len(constraints) <= 2000 and (
            constraints == "" or clean(constraints, 2000)
        ), "约束无效", 422)
        check(status in ("active", "paused", "archived"), "状态无效", 422)
        key = b.get("id")
        stamp = now()
        if key:
            check(clean(key, 80), "项目群编号无效", 422)
            _program(q, key)
            q(
                """update programs set name=?,objective=?,constraints=?,status=?,updated=?
                   where id=?""",
                (name, objective, constraints, status, stamp, key),
            )
        else:
            key = uid()
            q(
                "insert into programs values(?,?,?,?,?,?,?,?)",
                (key, name, objective, constraints, status, actor, stamp, stamp),
            )
        audit(q, actor, "保存项目群", key)
        return key
    key = b.get("id")
    check(clean(key, 80), "项目群编号无效", 422)
    program = _program(q, key)
    scope = project_access.allowed(q, actor)
    if op in ("program/project", "program/dependency", "program/resource", "program/evidence"):
        check(role == "owner", "仅负责人可调整项目群", 403)
    elif op == "program/view":
        check(role in ("owner", "coordinator", "member", "viewer"), "无权限", 403)
    else:
        check(False, "未知项目群接口", 404)

    if op == "program/project":
        name = b.get("project")
        capability = b.get("capability", "")
        requirement = b.get("requirement")
        expected = b.get("expected_value")
        cost = b.get("estimated_cost")
        priority = b.get("priority")
        status = b.get("status", "planned")
        check(clean(name, 80), "子项目标识无效", 422)
        check(clean(requirement, 1000), "子项目验收/接口要求无效", 422)
        check(capability == "" or clean(capability, 1000), "当前能力说明无效", 422)
        check(type(expected) is int and 0 <= expected <= 100, "预期价值须为 0–100 整数", 422)
        check(type(cost) is int and 1 <= cost <= 100000, "预估成本须为正整数", 422)
        check(type(priority) is int and 1 <= priority <= 5, "优先级须为 1–5", 422)
        check(status in ("planned", "active", "done", "paused"), "子项目状态无效", 422)
        q(
            """insert into program_projects values(?,?,?,?,?,?,?,?,?)
               on conflict(program,project) do update set
               requirement=excluded.requirement, capability=excluded.capability,
               expected_value=excluded.expected_value, estimated_cost=excluded.estimated_cost,
               priority=excluded.priority, status=excluded.status, updated=excluded.updated""",
            (key, name, requirement, capability, expected, cost, priority, status, now()),
        )
        audit(q, actor, "更新子项目", key + "/" + name)
        return True
    if op == "program/evidence":
        project, kind = b.get("project"), b.get("kind")
        ref, summary = b.get("ref"), b.get("summary")
        _project(q, key, project)
        check(kind in ("integration", "test", "review", "decision"), "证据类型无效", 422)
        check(clean(ref, 500) and clean(summary, 1000), "证据引用或摘要无效", 422)
        ev = uid()
        q(
            "insert into program_evidence values(?,?,?,?,?,?,?,?)",
            (ev, key, project, kind, ref, summary, actor, now()),
        )
        audit(q, actor, "登记集成证据", ev)
        return ev
    if op == "program/dependency":
        source, target = b.get("from_project"), b.get("to_project")
        requirement, status, evidence_id = b.get("requirement"), b.get("status", "open"), b.get("evidence_id")
        check(isinstance(source, str) and isinstance(target, str) and source != target,
              "依赖两端须为不同子项目", 422)
        _project(q, key, source)
        _project(q, key, target)
        check(clean(requirement, 1000), "依赖要求无效", 422)
        check(status in ("open", "met", "blocked"), "依赖状态无效", 422)
        if status == "met":
            ev = q(
                "select * from program_evidence where id=? and program=?",
                (evidence_id, key),
            ).fetchone()
            check(ev and ev["project"] in (source, target), "标记已满足须引用本项目群内的集成证据", 422)
        else:
            evidence_id = None
        q(
            """insert into program_dependencies values(?,?,?,?,?,?,?)
               on conflict(program,from_project,to_project) do update set
               requirement=excluded.requirement, status=excluded.status,
               evidence_id=excluded.evidence_id, updated=excluded.updated""",
            (key, source, target, requirement, status, evidence_id, now()),
        )
        edges = [dict(r) for r in q(
            "select from_project,to_project from program_dependencies where program=?",
            (key,),
        )]
        check(not _cycle(edges), "依赖关系不能形成环", 422)
        audit(q, actor, "更新子项目依赖", source + " -> " + target + " · " + status)
        return True
    if op == "program/resource":
        name, unit, capacity = b.get("name"), b.get("unit"), b.get("capacity")
        allocations = b.get("allocations", [])
        check(clean(name, 80) and clean(unit, 40), "资源名称或单位无效", 422)
        check(_number(capacity), "资源容量无效", 422)
        check(isinstance(allocations, list) and len(allocations) <= 200, "资源分配无效", 422)
        seen = set()
        clean_allocations = []
        for item in allocations:
            check(isinstance(item, dict) and set(item) == {"project", "amount"},
                  "资源分配须包含 project 与 amount", 422)
            project, amount = item["project"], item["amount"]
            check(clean(project, 80) and project not in seen, "资源分配子项目重复或无效", 422)
            seen.add(project)
            _project(q, key, project)
            check(_number(amount), "资源分配量无效", 422)
            clean_allocations.append((project, float(amount)))
        q(
            """insert into program_resources values(?,?,?,?)
               on conflict(program,name) do update set capacity=excluded.capacity,unit=excluded.unit""",
            (key, name, float(capacity), unit),
        )
        q("delete from program_allocations where program=? and resource=?", (key, name))
        for project, amount in clean_allocations:
            q(
                "insert into program_allocations values(?,?,?,?)",
                (key, name, project, amount),
            )
        audit(q, actor, "更新共享资源", key + "/" + name)
        return True

    # program/view: compute the shared picture from live ledgers and the graph.
    raw_projects = [dict(r) for r in q(
        "select * from program_projects where program=? order by priority desc, project",
        (key,),
    )]
    projects = [p for p in raw_projects if scope is None or p["project"] in scope]
    check(scope is None or projects, "项目群不存在", 404)
    names = [p["project"] for p in projects]
    name_set = set(names)
    marks = ",".join("?" for _ in names) or "''"
    task_counts = {}
    open_decisions = {}
    open_goals = {}
    product_heads = {}
    if names:
        for r in q(
            f"select project,status,count(*) n from tasks where project in ({marks}) group by project,status",
            tuple(names),
        ):
            task_counts.setdefault(r["project"], {})[r["status"]] = r["n"]
        for r in q(
            f"""select t.project,count(*) n from decisions d join runs r on r.id=d.run
                join tasks t on t.id=r.task where d.choice is null and t.project in ({marks})
                group by t.project""",
            tuple(names),
        ):
            open_decisions[r["project"]] = r["n"]
        for r in q(
            f"""select project,count(*) n from goals
                where status in ('open','pending','queued') and project in ({marks}) group by project""",
            tuple(names),
        ):
            open_goals[r["project"]] = r["n"]
        for r in q(
            f"""select h.project,r.id revision,r.digest from product_heads h
                join product_revisions r on r.id=h.revision where h.project in ({marks})""",
            tuple(names),
        ):
            product_heads[r["project"]] = dict(revision=r["revision"], digest=r["digest"])
    edges = [dict(r) for r in q(
        "select * from program_dependencies where program=? order by rowid", (key,)
    ) if scope is None or (r["from_project"] in name_set and r["to_project"] in name_set)]
    paused = {
        r["name"] for r in q(
            "select name from projects where paused=1"
        ) if r["name"] in name_set
    }

    def closure(project, seen=None):
        seen = set() if seen is None else seen
        out = []
        for edge in edges:
            if edge["from_project"] == project and edge["status"] != "met":
                pair = (edge["from_project"], edge["to_project"])
                if pair not in out:
                    out.append(pair)
                if edge["to_project"] not in seen:
                    seen.add(edge["to_project"])
                    for item in closure(edge["to_project"], seen):
                        if item not in out:
                            out.append(item)
        return out

    blocked_map = {name: closure(name) for name in names}
    unlocks = {name: 0 for name in names}
    for source, pairs in blocked_map.items():
        for target in {pair[1] for pair in pairs}:
            if target in unlocks and target != source:
                unlocks[target] += 1

    enriched = []
    for p in projects:
        name = p["project"]
        counts = task_counts.get(name, {})
        blocked = blocked_map[name]
        enriched.append(dict(
            **p,
            tasks=counts,
            open_decisions=open_decisions.get(name, 0),
            open_goals=open_goals.get(name, 0),
            product=product_heads.get(name),
            blocked=bool(blocked),
            blocked_by=[dict(from_project=a, to_project=b) for a, b in blocked],
            unlocks=unlocks.get(name, 0),
            paused=name in paused,
            roi_estimate=round(p["expected_value"] / p["estimated_cost"], 3),
        ))

    resources = []
    for r in q("select * from program_resources where program=? order by name", (key,)):
        allocs = [dict(a) for a in q(
            "select project,amount from program_allocations where program=? and resource=? order by project",
            (key, r["name"]),
        ) if scope is None or a["project"] in name_set]
        used = sum(a["amount"] for a in allocs)
        resources.append(dict(
            name=r["name"], capacity=r["capacity"], unit=r["unit"], used=round(used, 6),
            overcommitted=used > r["capacity"] + 1e-9,
            allocations=allocs,
        ))
    evidence = [dict(r) for r in q(
        "select * from program_evidence where program=? order by created desc", (key,)
    ) if scope is None or r["project"] in name_set]
    ev_map = {e["id"]: e for e in evidence}
    dependencies = [
        dict(e, evidence=ev_map.get(e["evidence_id"])) for e in edges
    ]

    bottlenecks = []
    for edge in edges:
        if edge["status"] == "met":
            continue
        blocks = sum(
            1 for pairs in blocked_map.values()
            if (edge["from_project"], edge["to_project"]) in pairs
        )
        bottlenecks.append(dict(
            kind="dependency", from_project=edge["from_project"],
            to_project=edge["to_project"], status=edge["status"],
            requirement=edge["requirement"], blocks=blocks,
        ))
    for resource in resources:
        if resource["overcommitted"]:
            bottlenecks.append(dict(
                kind="resource", resource=resource["name"], unit=resource["unit"],
                capacity=resource["capacity"], used=resource["used"],
                excess=round(resource["used"] - resource["capacity"], 6),
            ))
    for p in enriched:
        if p["open_decisions"]:
            bottlenecks.append(dict(
                kind="decision", project=p["project"], open=p["open_decisions"],
            ))
        if p["paused"]:
            bottlenecks.append(dict(kind="paused", project=p["project"]))
    bottlenecks.sort(key=lambda x: -x.get("blocks", 0))

    ready = [
        p for p in enriched
        if not p["blocked"] and p["status"] in ("planned", "active") and not p["paused"]
    ]
    ranking = sorted(
        ready,
        key=lambda p: (-p["unlocks"], -p["roi_estimate"], -p["priority"], p["project"]),
    )
    # A subset cannot prove global readiness or capacity. Retain visible facts,
    # but do not hand a scoped reader a globally actionable plan.
    recommended = None
    recommendation_status = "available"
    resource_conflict = next(
        (b for b in bottlenecks if b["kind"] == "resource"), None
    )
    if scope is not None:
        ranking = []
        recommendation_status = "partial_view"
    elif program["status"] != "active":
        recommendation_status = "program_inactive"
    elif resource_conflict:
        # ROI describes estimated value, not permission to exceed capacity.
        recommended = dict(
            **resource_conflict,
            reason="共享资源超配，先调整分配再安排执行",
            estimate=True,
        )
        recommendation_status = "resource_conflict"
    elif ranking:
        top = ranking[0]
        recommended = dict(
            kind="project", project=top["project"], reason="可执行且解除阻塞/预估收益优先",
            estimate=True,
        )
    elif bottlenecks:
        top = bottlenecks[0]
        recommended = dict(
            kind=top["kind"], reason="无就绪子项目，优先处理首个瓶颈", estimate=True,
            **{k: v for k, v in top.items() if k not in ("kind",)},
        )
    if recommended is None and recommendation_status == "available":
        recommendation_status = "no_ready_work"
    return dict(
        program=dict(program),
        projects=enriched,
        dependencies=dependencies,
        resources=resources,
        evidence=evidence,
        bottlenecks=bottlenecks,
        ranking=[dict(project=p["project"], unlocks=p["unlocks"],
                      roi_estimate=p["roi_estimate"], priority=p["priority"]) for p in ranking],
        recommended=recommended,
        recommendation_status=recommendation_status,
        estimate_note="ROI 为负责人填写的预期价值/成本估计，可修订，不代表已验证收益",
        partial=scope is not None,
    )


def handle(q, actor, op, b):
    return _handle_program(q, actor, op or "", b)
