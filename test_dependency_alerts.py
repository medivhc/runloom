"""Offline rendering of coordinator snapshots and current dependency checks."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.fixture
def render():
    if not shutil.which("node"):
        pytest.skip("Node required for offline rendering")
    setup = """
    const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
    const data = {evolution:{operators:[]}, tasks:[], projects:[]};
    let dialog;
    const ctx = vm.createContext({data, sessionStorage:{}, panel:(title,html)=>html,
      localStorage:{}, document:{getElementById:()=>({}),querySelectorAll:()=>[],
        documentElement:{classList:{toggle(){}}}}, show:html=>dialog=html, setInterval(){}});
    for (const name of ["workspace", "evolution"])
      vm.runInContext(fs.readFileSync("static/"+name+".js","utf8"),ctx);
    vm.runInContext("state=data; page=7; syncTime='2026-01-01T00:00:00Z'",ctx);
    function report(alerts) {
      return {name:"coordinator",seen:"2026-01-01T00:00:00Z",summary:JSON.stringify({
        queue:10, running:0, decisions:0, suggested:0, dependency_alerts:alerts
      })};
    }
    """

    def check(script):
        subprocess.run(
            ["node", "-e", setup + script], cwd=Path(__file__).parent, check=True
        )

    return check


def test_last_scan_counts_direct_tasks_per_operator_and_handles_older_reports(render):
    render("""
    const zero = {dropped:0, failed:0, unknown:0};
    for (const alerts of [undefined, null, zero, {failed:1}, {...zero,failed:-1},
        {...zero,failed:"<bad>"}, {...zero,failed:0.5}, {...zero,failed:11}]) {
      data.evolution.operators = [report(alerts)];
      assert.doesNotMatch(ctx.operatorCard(), /核对依赖|查看受影响任务|<bad>/);
    }
    data.evolution.operators = [report({dropped:2,failed:1,unknown:3}), report(zero)];
    const html = ctx.operatorCard();
    assert.match(html,/上次巡检.*6 条排队任务需核对依赖/);
    assert.match(html,/上游已放弃 2 条/);
    assert.match(html,/上游失败 1 条/);
    assert.match(html,/状态不明 3 条/);
    assert.match(html,/含暂停项目/);
    assert.equal(html.split("查看受影响任务").length, 2);
    data.evolution.operators = [report({...zero, dropped:1})];
    assert.doesNotMatch(ctx.operatorCard(), /上游失败|状态不明/);
    """)


def test_current_list_matches_direct_ids_and_does_not_reuse_snapshot_counts(render):
    render("""
    const queued = (id,dep,project="beta")=>({id,dep,project,status:"queued",title:"<same>"});
    const parent = {id:"p1",status:"dropped",project:"alpha",title:"<same>"};
    data.projects = [{name:"beta", paused:1}];
    data.tasks = [parent,queued("d1","p1"),queued("d2","p1","alpha"),queued("indirect","d1"),
      {id:"p2",status:"failed"},queued("d3","p2"),queued("d4","missing"),
      {id:"p3",status:"untrusted-string"},queued("d5","p3"),queued("ready",null),
      ...["awaiting_decision","blocked","running","done"].flatMap(status=>
        [{id:status,status},queued("exclude-"+status,status)])];
    const initial = JSON.stringify(data);
    ctx.showDependencyAlerts();
    assert.equal(JSON.stringify(data),initial);
    assert.match(dialog,/最近同步/);
    assert.match(dialog,/受影响任务 · 5/);
    assert.match(dialog,/项目已暂停/);
    assert.match(dialog,/&lt;same&gt;/);
    for (const key of ["d1","d2","d3","d4","d5","p1","p2","p3","missing","alpha","beta"])
      assert.ok(dialog.includes(key),key);
    assert.doesNotMatch(dialog,/indirect|exclude-|untrusted-string|<same>|<button|onclick/);
    data.tasks = [queued("now-ready","p1"), {...parent,status:"done"}];
    ctx.showDependencyAlerts();
    assert.match(dialog,/未发现受影响的排队任务/);
    assert.doesNotMatch(dialog,/d1|d2|项目已暂停/);
    """)


def test_queue_identifies_direct_upstream_and_separates_project_pause(render):
    render("""
    const task = {id:'t1',project:'beta',dep:'p1',title:'same',status:'queued',grade:'S',eta:1};
    const parent = {id:'p1',project:'<alpha>',title:'<same>',status:'running'};
    data.tasks = [task,{...parent,id:'other',status:'done'},parent];
    data.runs = [];
    data.projects = [{name:'beta',paused:1}];
    vm.runInContext("page=1; owner=false; Q=state.tasks.slice(0,1)",ctx);
    const row = () => ctx.row(task,true);
    for (const [status,label] of Object.entries({
      queued:'上游排队中',running:'上游执行中',awaiting_decision:'上游待决策',blocked:'上游受阻',
      dropped:'上游已放弃',failed:'上游失败',untrusted:'上游状态不明',constructor:'上游状态不明'
    })) {
      parent.status = status;
      const before = JSON.stringify(data), html = row();
      assert.ok(html.includes(label),status);
      assert.match(html,/项目已暂停/);
      assert.match(html,/row locked/);
      assert.match(html,/&lt;alpha&gt;.*&lt;same&gt;.*p1/);
      assert.doesNotMatch(html,/<alpha>|<same>|untrusted|<button|draggable=true/);
      if (['dropped','failed','untrusted','constructor'].includes(status)) {
        ctx.showDependencyAlerts();
        assert.ok(dialog.includes(label));
        assert.doesNotMatch(html,/等待/);
      }
      assert.equal(JSON.stringify(data),before);
    }
    parent.dep = 'other';
    parent.status = 'queued';
    data.tasks[1].status = 'dropped';
    assert.match(row(),/上游排队中/);
    assert.doesNotMatch(row(),/上游已放弃/);
    parent.status = 'done';
    assert.doesNotMatch(row(),/locked|上游/);
    assert.match(row(),/项目已暂停/);
    data.projects[0].paused = 0;
    assert.doesNotMatch(row(),/项目已暂停/);
    """)


def test_missing_parent_is_unknown_only_in_full_queue(render):
    render("""
    const task = {id:'child',project:'beta',dep:'missing',title:'child',status:'queued',grade:'S'};
    data.tasks = [task];
    data.runs = [];
    vm.runInContext("page=1; owner=false; Q=state.tasks",ctx);
    const row = () => ctx.row(task,true);
    assert.match(row(),/上游状态不明/);
    assert.match(row(),/missing/);
    assert.match(row(),/locked/);
    for (const key of ['history_page','run_page','decision_page','audit_page']) {
      data[key] = {dependencies:[]};
      assert.doesNotMatch(row(),/状态不明|未找到上游/);
      delete data[key];
    }
    vm.runInContext("page=2",ctx);
    assert.doesNotMatch(row(),/状态不明|未找到上游/);
    vm.runInContext("page=1; owner=true",ctx);
    assert.match(row(),/draggable=true/);
    assert.match(row(),/上移/);
    task.dep=null;
    assert.doesNotMatch(row(),/locked|上游/);
    """)


def test_queue_shows_bound_worker_signal_without_changing_row_behavior(render):
    render("""
    vm.runInContext(fs.readFileSync("static/overview.js","utf8"),ctx);
    const task = {id:"bound",project:"beta",title:"same",status:"queued",grade:"S"};
    const other = {...task,id:"free",project:"alpha"};
    const agent = {name:"worker:<lab>",paused:true,online:true,age:2};
    data.tasks = [task,other];
    data.runs = [];
    data.projects = [{name:"beta",worker:agent.name},{name:"alpha",worker:null}];
    data.agents = [{name:"worker",online:true,age:1},agent];
    vm.runInContext("page=1; owner=false; Q=state.tasks",ctx);
    const row = () => ctx.row(task,true);
    const before = JSON.stringify(data);
    assert.match(row(),/绑定执行机.*worker:&lt;lab&gt;.*已暂停派发/s);
    assert.doesNotMatch(row(),/<lab>|draggable=true|locked|项目已暂停/);
    assert.equal((row().match(/<button/g)||[]).length,1);
    assert.ok(row().includes('onclick="inspectQueueAgent(this.dataset)">核对执行机'));
    assert.doesNotMatch(ctx.row(other,true),/绑定执行机|已暂停派发/);
    assert.equal(JSON.stringify(data),before);
    for (const key of ["history_page","decision_page","run_page","audit_page"]) {
      data[key] = {};
      assert.doesNotMatch(row(),/绑定执行机/);
      delete data[key];
    }
    vm.runInContext("page=2",ctx);
    assert.doesNotMatch(row(),/绑定执行机/);
    vm.runInContext("page=1; owner=true",ctx);
    assert.match(row(),/draggable=true/);
    assert.match(row(),/上移/);
    assert.doesNotMatch(row(),/toggleAgent|恢复派发/);
    agent.paused = false;
    assert.doesNotMatch(row(),/绑定执行机/);
    agent.run = "busy";
    assert.match(row(),/绑定执行机.*执行中/s);
    agent.online = false;
    assert.match(row(),/心跳超时/);
    agent.age = null;
    assert.match(row(),/未连接/);
    data.agents.pop();
    assert.match(row(),/状态未知/);
    """)


def test_queue_keeps_worker_project_and_dependency_reasons_separate(render):
    render("""
    vm.runInContext(fs.readFileSync("static/overview.js","utf8"),ctx);
    const task = {id:"child",project:"beta",dep:"parent",title:"same",status:"queued"};
    const parent = {id:"parent",project:"alpha",title:"same",status:"dropped"};
    data.tasks = [task,parent];
    data.runs = [];
    data.projects = [{name:"beta",worker:"worker",paused:true}];
    data.agents = [{name:"worker",online:true,age:1,paused:true}];
    vm.runInContext("page=1; owner=false; Q=[state.tasks[0]]",ctx);
    const row = () => ctx.row(task,true);
    for (const text of ["上游已放弃","项目已暂停","已暂停派发","直接上游","row locked"])
      assert.ok(row().includes(text),text);
    data.projects[0].paused = false;
    assert.doesNotMatch(row(),/项目已暂停/);
    assert.match(row(),/已暂停派发/);
    data.agents[0].paused = false;
    assert.doesNotMatch(row(),/绑定执行机/);
    assert.match(row(),/上游已放弃/);
    assert.match(row(),/row locked/);
    """)


def test_queue_heartbeat_mismatch_follows_the_exact_project_and_worker(render):
    render("""
    vm.runInContext(fs.readFileSync("static/overview.js","utf8"),ctx);
    const task = {id:"delta",project:"delta",title:"same",status:"queued"};
    const agent = {name:"worker",online:true,age:0,projects:["Delta","beta"]};
    data.tasks = [task];
    data.runs = [];
    data.projects = [{name:"delta",worker:"worker"},{name:"beta",worker:"worker"}];
    data.agents = [{name:"other",online:true,age:0,projects:["delta"]},agent];
    vm.runInContext("page=1; owner=false; Q=state.tasks",ctx);
    const row = () => ctx.row(task,true);
    const warning = /上次心跳未上报此项目/;
    assert.match(row(),warning);
    assert.doesNotMatch(row(),/locked|已暂停派发/);
    assert.equal((row().match(/<button/g)||[]).length,1);
    assert.ok(row().includes('onclick="inspectQueueAgent(this.dataset)">核对执行机'));
    assert.doesNotMatch(ctx.row({...task,project:"beta"},true),warning);
    data.history_page={};
    assert.doesNotMatch(row(),warning);
    delete data.history_page;
    agent.run="busy";
    assert.match(row(),/执行中.*上次心跳未上报此项目/s);
    agent.online=false;
    assert.match(row(),/心跳超时.*上次心跳未上报此项目/s);
    agent.age=null;
    assert.doesNotMatch(row(),warning);
    agent.age=0;
    agent.online=true;
    agent.run=null;
    delete agent.projects;
    assert.doesNotMatch(row(),warning);
    agent.projects=["delta"];
    assert.doesNotMatch(row(),warning);
    agent.projects=["beta"];
    data.projects[0].worker=null;
    assert.doesNotMatch(row(),warning);
    """)


def test_queue_inspection_keeps_exact_worker_and_rejects_stale_bindings(render):
    render("""
    vm.runInContext(fs.readFileSync("static/overview.js","utf8"),ctx);
    const name="worker:alpha ";
    const task={id:"first",project:"A",title:"same",grade:"S",status:"queued"};
    data.tasks=[task];
    data.runs=[];
    data.projects=[{name:"A",worker:name},{name:"B",worker:name.trim()}];
    data.agents=[{name:name.trim(),age:1,online:true,projects:["B"]},
      {name,age:1,online:true,projects:["<only-A>"]}];
    vm.runInContext("page=1; owner=true; Q=state.tasks",ctx);
    const card=()=>ctx.queueAgentCard("first",name);
    const before=JSON.stringify(data);
    assert.match(ctx.row(task,true),/核对执行机/);
    assert.match(card(),/worker:alpha␠/);
    assert.match(card(),/&lt;only-A&gt;/);
    assert.match(card(),/A · 上次未上报/);
    assert.doesNotMatch(card(),/上报项目 B|<button|onclick|<only-A>/);
    assert.equal(JSON.stringify(data),before);
    data.agents.reverse();
    assert.match(card(),/worker:alpha␠/);
    data.projects[0].worker=name.trim();
    assert.match(card(),/绑定已变化/);
    assert.doesNotMatch(card(),/上报项目/);
    data.projects[0].worker=name;
    data.agents.shift();
    assert.match(card(),/找不到原执行机/);
    assert.doesNotMatch(ctx.row(task,true),/核对执行机/);
    task.status="running";
    assert.match(card(),/已不在队列中/);
    """)
