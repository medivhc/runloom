"""Compare the queue preview to the coordinator on the same isolated ledger."""

import json
from pathlib import Path
import shutil
import sqlite3
import subprocess

import pytest

from test_access import api


def check_preview(post, expected, *messages, absent=()):
    state = post("state?limit=1", "viewer", method="GET")
    assert post("agent/report", "coordinator")["next"] == expected
    script = """
    const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
    const {state,expected,messages,absent} = JSON.parse(fs.readFileSync(0, 'utf8'));
    const selected = [];
    const ctx = {state, Q: state.tasks.filter(t=>t.status==='queued'), R:[], D:[],
      $:()=>({hidden:true}), row:t=>{ selected.push(t.id); return t.title; },
      wait:t=>t.dep && state.tasks.find(p=>p.id===t.dep)?.status!=='done',
      icon:()=>'', esc:String, workerLabel:String, fmt:String, owner:false, page:0};
    vm.runInNewContext(fs.readFileSync('static/overview.js','utf8'), ctx);
    for (const key of ['fleetSummary','decisionRecovery','quotaPanel','projectCheck','metrics'])
      ctx[key]=()=>'';
    const before = JSON.stringify(state);
    const html = ctx.overview();
    assert.deepEqual(selected,expected ? [expected] : []);
    for (const text of messages) assert.ok(html.includes(text), html);
    for (const text of absent) assert.ok(!html.includes(text), html);
    assert.doesNotMatch(html,/创建任务/);
    assert.equal(JSON.stringify(state),before);
    """
    subprocess.run(
        ["node", "-e", script],
        cwd=Path(__file__).parent,
        check=True,
        text=True,
        input=json.dumps(
            dict(state=state, expected=expected, messages=messages, absent=absent)
        ),
    )


@pytest.mark.skipif(
    not shutil.which("node"), reason="Node required for offline rendering"
)
def test_paused_head_is_skipped_and_resume_restores_order(api):
    post, _, _ = api
    first, second = [
        post("tasks", title="same", project=name, grade="S", eta=1)
        for name in ("alpha", "beta")
    ]
    before = post("queue")
    post("projects/save", name="alpha", paused=True, version=0)
    check_preview(post, second, "项目暂停 1 条")
    post("projects/save", name="beta", paused=True, version=0)
    check_preview(post, None, "项目暂停 2 条")
    post("projects/save", name="alpha", paused=False, version=1)
    check_preview(post, first, "下一项候选")
    assert post("queue") == before


@pytest.mark.skipif(
    not shutil.which("node"), reason="Node required for offline rendering"
)
def test_mixed_holds_and_dependency_outside_history_page(api, tmp_path):
    post, _, _ = api
    check_preview(post, None, "暂无待派发任务")
    with sqlite3.connect(tmp_path / "state.db") as db:
        for key, status, created in [("old", "done", "1"), ("new", "dropped", "2")]:
            db.execute(
                "insert into tasks values(?, 'parent', 'src', 'S', 1, null, ?, ?, null)",
                (key, status, created),
            )
        for pos, (key, project, dep) in enumerate(
            [
                ("both", "paused", "new"),
                ("orphan", "open", "missing"),
                ("blocked", "open", "new"),
                ("ready", "open", "old"),
            ]
        ):
            db.execute(
                "insert into tasks values(?, 'same', ?, 'S', 1, ?, 'queued', '3', null)",
                (key, project, dep),
            )
            db.execute("insert into queue_order values(?,?)", (key, pos))
    post("projects/save", name="paused", paused=True, version=0)
    check_preview(post, "ready", "项目暂停 1 条", "依赖未完成 2 条")
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update tasks set status='failed' where id='old'")
    check_preview(post, None, "项目暂停 1 条", "依赖未完成 3 条")
    post("projects/save", name="paused", paused=False, version=1)
    check_preview(post, None, "依赖未完成 4 条")


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_candidate_worker_status_is_advisory_and_follows_binding(api):
    post, _, _ = api
    first, second = [
        post("tasks", title="same", project=name, grade="S", eta=1)
        for name in ("alpha", "beta")
    ]
    post("projects/save", name="alpha", worker="worker", paused=False, version=0)
    order = post("queue")
    check_preview(post, first, "绑定执行机", "worker", "未连接", "Agent 中心")
    post("heartbeat", "worker", projects=["alpha", "beta"], routes={"default": "demo"})
    post("agents/pause", name="worker", paused=True)
    assert post("claim", "worker", projects=["alpha"]) is None
    check_preview(post, first, "已暂停派发", absent=["项目暂停", "前方暂缓"])

    # A paused project changes the candidate. The next project has no binding.
    post("projects/save", name="alpha", worker="worker", paused=True, version=1)
    check_preview(post, second, "项目暂停 1 条", absent=["绑定执行机", "已暂停派发"])
    post("projects/save", name="alpha", worker="worker", paused=False, version=2)
    check_preview(post, first, "已暂停派发")
    post("agents/pause", name="worker", paused=False)
    check_preview(post, first, absent=["绑定执行机", "已暂停派发", "未连接", "心跳超时"])
    assert post("queue") == order
    assert post("claim", "worker", projects=["alpha"])["task"]["id"] == first


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_bound_worker_busy_and_expired_heartbeat(api, tmp_path):
    post, _, _ = api
    post("heartbeat", "worker", projects=["alpha"], routes={"default": "demo"})
    post("tasks", title="running", project="alpha", grade="S", eta=1)
    post("projects/save", name="alpha", worker="worker", paused=False, version=0)
    assert post("claim", "worker", projects=["alpha"])
    candidate = post("tasks", title="next", project="alpha", grade="S", eta=1)
    check_preview(post, candidate, "绑定执行机", "执行中")
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update agents set seen=seen-3600 where name='worker'")
    check_preview(post, candidate, "心跳超时", absent=["执行中"])
    post("agents/pause", name="worker", paused=True)
    check_preview(post, candidate, "已暂停派发", absent=["心跳超时"])


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_retired_binding_points_to_project_settings(api, tmp_path):
    post, _, _ = api
    candidate = post("tasks", title="next", project="beta", grade="S", eta=1)
    # A saved binding can outlive the corresponding team identity.
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("insert into projects values('beta',0,'retired',1)")
    check_preview(
        post, candidate, "retired", "状态未知", "核对项目绑定", absent=["Agent 中心"]
    )


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_bound_project_missing_from_last_heartbeat_is_advisory(api):
    post, _, _ = api
    candidate = post("tasks", title="verify", project="delta", grade="S", eta=1)
    post("projects/save", name="delta", worker="worker", paused=False, version=0)
    order = post("queue")
    warning = "上次心跳未上报此项目"
    check_preview(post, candidate, "未连接", absent=[warning])
    routes = {"default": "demo"}
    post("heartbeat", "worker", projects=["Delta"], routes=routes)
    assert post("claim", "worker", projects=["Delta"]) is None
    check_preview(post, candidate, "绑定执行机", "worker", warning, "Agent 中心")
    post("agents/pause", name="worker", paused=True)
    check_preview(post, candidate, "已暂停派发", warning)
    post("agents/pause", name="worker", paused=False)
    post("heartbeat", "worker", projects=["delta"], routes=routes)
    check_preview(post, candidate, absent=[warning, "绑定执行机"])
    post("heartbeat", "worker", projects=["other"], routes=routes)
    post("projects/save", name="delta", worker=None, paused=False, version=1)
    check_preview(post, candidate, absent=[warning, "绑定执行机"])
    assert post("queue") == order
