import importlib.util
import json
from pathlib import Path
from fastapi.testclient import TestClient
import pytest
import coordinator
import worker


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        "lab", Path(__file__).with_name("app.py")
    )
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    client = TestClient(app.app)

    def post(path, actor="owner", code=200, **body):
        r = client.post(
            "/api/" + path,
            json=body,
            headers={"Authorization": "Bearer " + app.team[actor]},
        )
        assert r.status_code == code, (path, r.text)
        return r.json()

    return post


def cycle(post):
    return coordinator.cycle(lambda op, b=None: post(op, "coordinator", **(b or {})))


def start(post, project="core", title="boundary test"):
    post(
        "heartbeat",
        "worker",
        projects=[project],
        routes={"default": "develop", "review": "review", "evidence": "evidence"},
    )
    post("tasks", title=title, project=project, grade="S", eta=10)
    return post("claim", "worker", projects=[project])


def submit(post, j, verdict="PASS", report="evidence", ack=True):
    learn = j["learning"]
    return post(
        "result",
        "worker",
        run=j["run"],
        lease=j["lease"],
        session=str(len(j["history"])),
        model=j["phase"],
        verdict=verdict,
        report=report + ("\nTRIAGE: open=0" if j["phase"] == "review" else ""),
        context_ack=dict(
            version=learn["version"], rules=[r["id"] for r in learn["rules"]]
        )
        if ack
        else {},
    )


def complete(post, bad=False, ack=True):
    job = start(post)
    for phase in ["develop", "review", "evidence"]:
        assert job["phase"] == phase
        if bad and phase == "evidence":
            submit(post, job, report="NOT_RUN", ack=ack)
            d = post("state")["decisions"][0]
            assert d["target"] == "evidence"
            post("decisions/" + d["id"] + "/resolve", choice="approve")
            job = post("claim", "worker", projects=["core"])
        submit(post, job, ack=ack)
        if phase != "evidence":
            job = post("claim", "worker", projects=["core"])
    d = post("state")["decisions"][0]
    assert d["target"] == "done"
    post("decisions/" + d["id"] + "/resolve", choice="approve")
    return job


def approve(post, id):
    return post("evolution/resolve", id=id, action="approve", verified=True)


def test_operator_boundaries_and_goals(board):
    post = board
    for op in [
        "tasks",
        "claim",
        "state",
        "agents/pause",
        "projects/save",
        "queue/order",
        "decisions/id/resolve",
        "evolution/resolve",
    ]:
        post(op, "coordinator", 403)
    post("agent/inbox", "viewer", 403)
    post(
        "evolution/propose",
        "coordinator",
        403,
        kind="experiment",
        rule="disable-review",
    )
    assert "拒绝" in post("state")["events"][0]["event"]
    post("goals", "member", 422, goal="api_key=hidden", project="core")
    goal = post("goals", "member", goal="仅测试登录；然后修正文案", project="core")
    cycle(post)
    cycle(post)
    assert not post("queue")
    post("goals/resolve", "coordinator", 403, id=goal, action="approve")
    post("goals/resolve", id=goal, action="approve")
    post("goals/resolve", "owner", 409, id=goal, action="approve")
    q = post("queue")
    assert len(q) == 2 and q[1]["dep"] == q[0]["id"]
    assert post("agent/inbox", "coordinator")["queue"][1]["held"] == "dependency"


def test_reference_feedback_and_followup(board):
    post = board
    run = complete(post, True)["run"]
    post(
        "evolution/propose",
        "coordinator",
        422,
        kind="knowledge",
        run=run,
        n=100,
        summary="no proof",
    )
    post(
        "evolution/propose",
        "coordinator",
        422,
        kind="knowledge",
        run=run,
        n=1,
        summary="bearer secret",
    )
    cycle(post)
    cycle(post)
    ideas = post("state")["evolution"]["proposals"]
    assert len(ideas) == 2
    entry = next(x["id"] for x in ideas if x["kind"] == "knowledge")
    post("evolution/resolve", "owner", 422, id=entry, action="approve")
    approve(post, entry)
    foreign = start(post, "other")
    assert not foreign["learning"]["knowledge"]
    submit(post, foreign, verdict="BLOCKED")
    job = start(post)
    assert entry in worker.learning_text(job["learning"])
    post(
        "evolution/feedback",
        "member",
        409,
        entry=entry,
        run=foreign["run"],
        feedback="wrong",
    )
    post(
        "evolution/feedback",
        "coordinator",
        entry=entry,
        run=job["run"],
        feedback="wrong",
    )
    submit(post, job, verdict="BLOCKED")
    assert not start(post)["learning"]["knowledge"]
    approve(post, next(x["id"] for x in ideas if x["kind"] == "task"))
    assert post("queue")[0]["grade"] == "M"


@pytest.mark.parametrize("bad,expected", [(True, "reverted"), (False, "retained")])
def test_real_experiment(board, bad, expected):
    post = board
    complete(post, True)
    complete(post, True)
    cycle(post)

    def experiment():
        return next(
            x
            for x in post("state")["evolution"]["proposals"]
            if x["kind"] == "experiment"
        )

    i = experiment()["id"]
    approve(post, i)
    missed = complete(post, bad=True, ack=False)
    assert not experiment()["observed"]
    excluded = experiment()["excluded"]
    assert excluded == [
        dict(
            run=missed["run"],
            bad=True,
            missing=["develop", "review", "evidence", "evidence"],
        )
    ]
    for _ in range(3):
        assert experiment()["status"] == "trial"
        job = complete(post, bad)
        assert job["learning"]["rules"][0]["id"] == i
    assert experiment()["status"] == expected
    assert experiment()["excluded"] == excluded
    pinned = start(post)
    assert bool(pinned["learning"]["rules"]) == (expected == "retained")
    if expected == "retained":
        post("evolution/resolve", id=i, action="revert")
        submit(post, pinned)
        assert not post("claim", "worker", projects=["core"])["learning"]["rules"]


def test_mcp_allowlist():
    msg = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "approve"},
    }
    assert "error" in coordinator.rpc(msg)
    msg["params"]["name"] = "inbox"
    assert "agent/inbox" in str(coordinator.rpc(msg, lambda path, b: path))


def test_snapshot(board, monkeypatch):
    import os
    import sqlite3
    from export_knowledge import snapshot

    complete(board, True)
    cycle(board)
    db = sqlite3.connect(Path(os.environ["DATA"]) / "state.db")
    assert not snapshot(db, "core")["entries"]
    entry = next(
        x["id"]
        for x in board("state")["evolution"]["proposals"]
        if x["kind"] == "knowledge"
    )
    approve(board, entry)
    assert snapshot(db, "core")["entries"][0]["id"] == entry
    assert not snapshot(db, "other")["entries"]
    db.execute("update proposals set proof='1:develop:wrong'")
    with pytest.raises(ValueError):
        snapshot(db, "core")
    db.close()


def test_agent_schema_and_title():
    import evolution

    assert evolution.subject("R139 · 测试。" + "长" * 100) == "R139 · 测试"
    tools = coordinator.rpc({"method": "tools/list", "id": 1})["result"]["tools"]
    steps = next(
        t["inputSchema"]["properties"]["steps"]
        for t in tools
        if "steps" in t["inputSchema"]["properties"]
    )
    assert steps["items"]["required"] == ["title", "grade", "eta"]


def test_go_planner_project_default_and_consent(board, monkeypatch):
    import go_review

    seen = []

    def fake(prompt, key):
        seen.append(prompt)
        return json.dumps(
            [dict(title="验证权限", acceptance="拒绝未授权请求", grade="S", eta=15)]
        ), "test"

    monkeypatch.setattr(go_review, "run", fake)
    monkeypatch.setenv("RUNLOOM_GO_KEY", "dummy")
    board("goals", "member", 403, goal="禁止外发", project="core", external=True)
    board("goals", goal="内部目标", project="core")
    board(
        "projects/save", "member", 403, name="core", paused=False, go_plan=True, version=0
    )
    board("projects/save", name="core", paused=False, go_plan="yes", version=0, code=422)
    board("projects/save", name="core", paused=False, go_plan=True, version=0)
    assert next(p for p in board("state")["projects"] if p["name"] == "core")[
        "go_plan"
    ] is True
    # 未传 go_plan 的旧客户端保存其他字段时保留已配置的项目默认。
    board("projects/save", name="core", paused=True, version=1)
    assert next(p for p in board("state")["projects"] if p["name"] == "core")[
        "go_plan"
    ] is True
    board("projects/save", name="core", paused=False, version=2)
    i = board("goals", "member", goal="旧目标", project="core")
    old = next(
        g for g in board("agent/inbox", "coordinator")["goals"] if g["id"] == i
    )
    assert old["external"] == 1
    board("goals/resolve", id=i, action="revise", goal="权限测试")
    board(
        "agent/plan",
        "coordinator",
        409,
        id=i,
        revision=old["revision"],
        steps=coordinator.draft(old["goal"]),
    )
    board("goals", goal="其他项目", project="other", external=True)
    board("goals", goal="仅规则", project="other")
    board("goals", goal="显式规则", project="core", external=False)
    summary = cycle(board)
    assert len(seen) == 2 and "权限测试" in seen[0] and "dummy" not in seen[0]
    goals = {g["goal"]: g for g in board("state")["evolution"]["goals"]}
    assert goals["权限测试"]["operator"].endswith("OpenCode Go")
    assert goals["其他项目"]["operator"].endswith("OpenCode Go")
    assert goals["内部目标"]["operator"].endswith("规则")
    assert goals["仅规则"]["operator"].endswith("规则")
    assert goals["显式规则"]["operator"].endswith("规则")
    step = json.loads(goals["权限测试"]["plan"])[0]
    assert step["grade"] == "L" and "拒绝未授权请求" in step["title"]
    assert not board("queue")
    # 关闭项目默认后，新目标回到规则；已提交目标保持原授权。
    board("projects/save", name="core", paused=False, go_plan=False, version=3)
    board("goals", "member", goal="关闭后目标", project="core")
    cycle(board)
    assert len(seen) == 2
    goals = {g["goal"]: g for g in board("state")["evolution"]["goals"]}
    assert goals["关闭后目标"]["operator"].endswith("规则")
    assert summary["go_ready"] is True


def test_external_goal_without_credential_falls_back(board, monkeypatch):
    import go_review

    for name in ("RUNLOOM_GO_KEY", "OPENCODE_GO", "OPNECODE_GO"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        go_review, "run", lambda *_: pytest.fail("unexpected model request")
    )
    board("projects/save", name="core", paused=False, go_plan=True, version=0)
    board("goals", goal="无凭据", project="core")
    summary = cycle(board)
    g = board("state")["evolution"]["goals"][0]
    assert g["operator"].endswith("规则回退") and g["status"] == "pending"
    assert summary["go_ready"] is False
    assert board("agent/report", "coordinator", go_ready=True)["go_ready"] is True


@pytest.mark.parametrize(
    "answer",
    ["[]", "not json", '[{"title":"test","grade":"S","eta":true,"acceptance":"ok"}]'],
)
def test_bad_model_output_falls_back(board, monkeypatch, answer):
    import go_review

    monkeypatch.setattr(go_review, "run", lambda *_: (answer, "test"))
    monkeypatch.setenv("RUNLOOM_GO_KEY", "dummy")
    board("projects/save", name="core", paused=False, go_plan=True, version=0)
    board("goals", goal="登录测试", project="core")
    cycle(board)
    g = board("state")["evolution"]["goals"][0]
    assert g["operator"].endswith("规则回退") and g["status"] == "pending"
    assert not board("queue")


def test_single_test_goal_keeps_one_execution(monkeypatch):
    import go_review

    monkeypatch.setenv("RUNLOOM_GO_KEY", "dummy")
    items = [
        dict(title=t, acceptance="检查结果", grade="S", eta=10)
        for t in ["定位", "新增测试", "验证"]
    ]
    monkeypatch.setattr(go_review, "run", lambda *_: (json.dumps(items), "session"))
    steps = coordinator.model_steps("仅增加回归测试，生产代码不变")
    assert len(steps) == 1 and steps[0]["eta"] == 30
    assert all(i["title"] in steps[0]["title"] for i in items)


def test_scoped_web_queue(board):
    board("heartbeat", "worker", projects=["nexus-next"], routes={"default": "develop"})

    def enqueue(title="secondsLeft 测试", grade="S", dep=None):
        return board(
            "tasks",
            "member",
            title=title,
            grade=grade,
            eta=10,
            project="nexus-next",
            dep=dep,
        )

    def claim():
        return board("claim/web", "worker", projects=["nexus-next"])

    for i in [
        enqueue("其他测试"),
        enqueue(grade="M"),
    ]:
        board("web/grant", "owner", 409, id=i, allow=True)
    board(
        "tasks",
        "member",
        422,
        title="secondsLeft 测试 token=unsafe",
        project="nexus-next",
        grade="S",
        eta=10,
    )
    first = enqueue()
    second = enqueue(dep=first)
    board("web/grant", "member", 403, id=first, allow=True)
    board("web/grant", id=second, allow=True)
    assert not claim()
    board("web/grant", id=first, allow=True)
    board("web/grant", id=first, allow=False)
    assert not claim()
    board("web/grant", id=first, allow=True)
    job = claim()
    assert job["task"]["id"] == first
    board("web/grant", "owner", 409, id=first, allow=False)
    submit(board, job)
    assert claim()["phase"] == "review"


def test_pilot_blocks_legacy_claim(board, monkeypatch):
    monkeypatch.setenv("RUNLOOM_WEB_ONLY", "1")
    board("claim", "worker", 403, projects=["nexus-next"])
    from web_policy import policy

    board("claim/web", "worker", 409, projects=["nexus-next"])
    assert not board(
        "claim/web", "worker", projects=["nexus-next"], policy=policy["key"]
    )


def test_pin_web_skip_reason(board):
    board("heartbeat", "worker", projects=["nexus-next"], routes={"default": "develop"})

    def enqueue(s):
        return board(
            "tasks",
            title="secondsLeft 测试 " + s,
            project="nexus-next",
            grade="S",
            eta=5,
        )

    a, b = enqueue("A"), enqueue("B")
    board("queue/" + b + "/pin-next", before=[a, b])
    board("web/grant", id=a, allow=True)
    job = board("claim/web", "worker", projects=["nexus-next"])
    assert job["task"]["id"] == a
    detail = next(
        x["detail"] for x in board("state")["events"] if x["event"] == "按队列派发"
    )
    assert b + " 未授权公开测试" in detail and detail.endswith(a)


def test_integrity(board, tmp_path):
    import ledger
    import sqlite3

    job = start(board)
    submit(board, job)
    folder = tmp_path / job["run"]
    folder.mkdir()
    (folder / "TASK.md").write_text("test")
    file = folder / "1-develop-report.md"
    file.write_text("evidence")
    db = tmp_path / "state.db"
    assert ledger.verify(db, tmp_path)["ok"]
    file.write_text("changed")
    assert "file mismatch" in str(ledger.verify(db, tmp_path)["errors"])
    file.unlink()
    assert not ledger.verify(db, tmp_path)["ok"]
    with sqlite3.connect(db) as conn:
        conn.execute("update tasks set grade='unexpected'")
    assert "grade/status" in str(ledger.verify(db, tmp_path)["errors"])


def test_batch_once(board, monkeypatch):
    import time

    def add(title, dep=None):
        return board("tasks", title=title, project="core", grade="S", eta=5, dep=dep)

    a = add("A")
    b = add("B", a)
    ids = [a, b]
    board("batch/preview", "member", 403, ids=ids)
    board("batch/preview", "owner", 409, ids=[a])
    ticket = board("batch/preview", ids=ids)["ticket"]
    board("batch/confirm", "owner", 409, ticket=ticket, confirm=True)
    t = time.time()
    monkeypatch.setattr(time, "time", lambda: t + 15)
    board("batch/confirm", "member", 403, ticket=ticket, confirm=True)
    board("batch/confirm", "owner", 422, ticket=ticket, ids=[a], confirm=True)
    assert len(board("queue")) == 2
    board("batch/confirm", ticket=ticket, confirm=True)
    assert not board("queue")
    board("batch/confirm", "owner", 409, ticket=ticket, confirm=True)
    assert all(t["status"] == "dropped" for t in board("state")["tasks"])


def test_watchdog_and_metrics(board, tmp_path):
    import sqlite3
    import monitoring

    metrics = monitoring.snapshot()
    info = dict(projects=["core"], routes={"default": "develop"})
    board("heartbeat", "worker", 422, metrics=dict(metrics, secret="x"), **info)
    board("heartbeat", "worker", metrics=metrics, **info)
    assert board("state")["agents"][0]["metrics"] == metrics
    job = start(board)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update agents set seen=seen-60")
    cycle(board)
    cycle(board)
    state = board("state")
    assert state["watches"][0]["run"] == job["run"]
    assert sum("心跳中断" in x["event"] for x in state["events"]) == 1
    assert not board("claim", "worker", projects=["core"])
    board("heartbeat", "worker", metrics=metrics, **info)
    cycle(board)
    assert not board("state")["watches"]
    submit(board, job)


def test_configured_web_profile(board, monkeypatch):
    from web_policy import policy, scope

    old = policy.copy()
    monkeypatch.setenv("RUNLOOM_WEB_ONLY", "1")
    monkeypatch.setenv("RUNLOOM_WEB_PROJECT", "alternate")
    monkeypatch.setenv("RUNLOOM_WEB_MODULE", "time")
    monkeypatch.setenv("RUNLOOM_WEB_FUNCTION", "remaining")
    for k, v in scope().items():
        monkeypatch.setitem(policy, k, v)
    board("heartbeat", "worker", projects=["alternate"], routes={"default": "develop"})
    i = board("tasks", title="remaining 测试", project="alternate", grade="S", eta=5)
    board("web/grant", "owner", 409, id=i, allow=True, policy=old["key"])
    board("web/grant", id=i, allow=True, policy=policy["key"])
    board("claim/web", "worker", 409, projects=["alternate"], policy=old["key"])
    assert (
        board("claim/web", "worker", projects=["alternate"], policy=policy["key"])[
            "task"
        ]["id"]
        == i
    )


def test_cycle_limits_repeated_suggestions():
    captures = [
        dict(run="one", project="core", n=i, phase=phase, signal=sig)
        for i, (phase, sig) in enumerate(
            [
                ("develop", "BLOCKED"),
                ("review", "CHANGES_REQUESTED"),
                ("evidence", "NOT_RUN"),
            ],
            1,
        )
    ]
    ideas = list(coordinator.suggestions(dict(proposals=[], captures=captures)))
    assert sorted(x["kind"] for x in ideas) == ["knowledge", "task"]


def test_telemetry_counts_distinct_runs(board):
    complete(board, True)
    complete(board, True)
    stats = board("state")["evolution"]["diagnostics"][0]
    assert (stats["runs"], stats["stages"], stats["not_run"]) == (2, 8, 2)
    assert stats["pending"] == 0 and stats["decisions"] == 4
    assert len(stats["repeated"][0]["runs"]) == 2
    assert all(m["usd"] is None for m in stats["models"].values())


def test_knowledge_release(board, tmp_path):
    import knowledge_release
    import sqlite3

    complete(board, True)
    cycle(board)
    key = next(
        x["id"]
        for x in board("state")["evolution"]["proposals"]
        if x["kind"] == "knowledge"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    worker.git(repo, "init", "-q")
    db = sqlite3.connect(tmp_path / "state.db")
    with pytest.raises(ValueError, match="No reviewed"):
        knowledge_release.prepare(db, "core", repo)
    board(
        "evolution/resolve",
        "owner",
        422,
        id=key,
        action="approve",
        verified=True,
        category="question",
        confidence="verified",
    )
    board(
        "evolution/resolve",
        id=key,
        action="approve",
        verified=True,
        category="question",
        confidence="hypothesized",
    )
    target = knowledge_release.prepare(db, "core", repo)
    entry = json.loads(target.read_text())["entries"][0]
    assert (
        entry["provenance"]["reviewed_by"] == "owner" and entry["evidence"][0]["sha256"]
    )
    assert entry["confidence"] == "hypothesized"
    with pytest.raises(ValueError, match="outstanding"):
        knowledge_release.prepare(db, "core", repo)
    worker.git(repo, "add", "docs")
    worker.git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "reviewed fixture",
    )
    job = start(board)
    assert key in worker.learning_text(
        job["learning"]
    ) and "hypothesized" in worker.learning_text(job["learning"])
    board("evolution/feedback", "member", entry=key, run=job["run"], feedback="wrong")
    data = json.loads(knowledge_release.prepare(db, "core", repo).read_text())
    assert data["entries"] == [dict(id=key, status="stale")]
    db.close()


def test_revert_freezes_exclusions_before_late_archive(board):
    complete(board, True)
    complete(board, True)
    cycle(board)

    def experiment():
        return next(
            p
            for p in board("state")["evolution"]["proposals"]
            if p["kind"] == "experiment"
        )

    key = experiment()["id"]
    approve(board, key)
    first = complete(board, ack=False)
    job = start(board)
    board("evolution/resolve", id=key, action="revert")
    for phase in ("develop", "review", "evidence"):
        assert job["phase"] == phase
        submit(board, job, ack=False)
        if phase != "evidence":
            job = board("claim", "worker", projects=["core"])
            assert not job["learning"]["rules"]
    decision = board("state")["decisions"][0]
    assert decision["target"] == "done"
    board("decisions/" + decision["id"] + "/resolve", choice="approve")
    final = experiment()
    assert final["status"] == "reverted"
    assert not final["observed"]
    assert [x["run"] for x in final["excluded"]] == [first["run"]]


def test_legacy_evidence_grant_is_single_use(board, monkeypatch, tmp_path):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from web_policy import policy

    job = start(board, "nexus-next", "secondsLeft 测试")
    for phase in ("develop", "review"):
        assert job["phase"] == phase
        submit(board, job)
        job = board("claim", "worker", projects=["nexus-next"])
    submit(board, job, report="NOT_RUN")
    d = board("state")["decisions"][0]
    args = dict(id=job["task"]["id"], policy=policy["key"], retry=d["id"], allow=True)
    board("web/grant", "owner", 409, **args)
    board("decisions/" + d["id"] + "/resolve", choice="approve")

    def claim():
        return board("claim/web", "worker", projects=["nexus-next"])

    assert not claim()
    board("web/grant", "member", 403, **args)
    for bad in (dict(retry=None), dict(policy="old"), dict(retry="old")):
        board("web/grant", "owner", 409, **(args | bad))
    board("web/grant", **args)
    board("web/grant", **(args | dict(allow=False)))
    assert not claim()
    board("web/grant", **args)
    with monkeypatch.context() as changed:
        changed.setitem(policy, "key", "changed-policy")
        assert not claim()
    # Stale polls must not spend the owner's single-use evidence permission.
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update agents set seen=seen-10000")
    assert claim() is None
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert db.execute("select used from web_retries where decision=?", (d["id"],)).fetchone() == (0,)
    board(
        "heartbeat",
        "worker",
        projects=["nexus-next"],
        routes={"default": "develop", "review": "review", "evidence": "evidence"},
    )
    barrier = Barrier(6)

    def race():
        barrier.wait(timeout=10)
        return claim()

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(race) for _ in range(6)]
        winners = [result for future in futures if (result := future.result())]
    assert len(winners) == 1
    retry = winners[0]
    assert retry["phase"] == "evidence" and retry["run"] == job["run"]
    board("web/grant", "owner", 409, **args)
    submit(board, retry, report="NOT_RUN")
    next_d = next(x for x in board("state")["decisions"] if not x["choice"])
    board("decisions/" + next_d["id"] + "/resolve", choice="approve")
    assert not claim()
    board("web/grant", "owner", 409, **args)
