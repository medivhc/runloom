"""Agent cards link only to tasks for projects explicitly bound to that worker."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_agent_queue_links_use_bindings_not_reported_projects():
    script = r"""
    const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
    const agent = name => ({name,online:true,age:2,projects:["shared","b"],routes:{}});
    const search={value:""}, data={
      agents:[agent("worker"),agent("worker:backup"),agent("worker:spare")],
      projects:[{name:"a",worker:"worker"},{name:"b",worker:"worker:backup"},
        {name:"shared",worker:null},{name:"c",worker:"worker",paused:true}],
      tasks:[{project:"a",status:"queued"},{project:"c",status:"queued"},
        {project:"a",status:"running"},{project:"b",status:"queued"},
        {project:"shared",status:"queued",title:"worker"},{project:"c",status:"done"}],
      runs:[]
    };
    const ctx=vm.createContext({data,localStorage:{},sessionStorage:{},document:{
      querySelectorAll:()=>[],getElementById:id=>id==="search"?search:{},documentElement:{classList:{toggle(){}}}},
      window:{scrollTo(){}},clearTimeout(){},setInterval(){},operatorCard:()=>""});
    for (const name of ["workspace","overview","navigation"])
      vm.runInContext(fs.readFileSync("static/"+name+".js","utf8"),ctx);
    vm.runInContext(`state=data; owner=false; page=7; viewerAccess=()=>""; fleetSummary=()=>""; usagePanel=()=>"";
      Q=data.tasks.filter(t=>t.status==="queued"); R=data.tasks.filter(t=>t.status==="running");
      render=()=>{};`,ctx);
    const ids=["worker:pair\rend","worker:pair\nend","worker:pair\r\nend","worker:null\0end","worker:null\ufffdend"];
    assert.equal(new Set(ids.map(ctx.workerValue)).size,ids.length);
    assert.equal(new Set(ids.map(ctx.workerLabel)).size,ids.length);
    for (const name of ids) assert.doesNotMatch(ctx.workerValue(name),/[\r\n\0]/);
    const before=JSON.stringify(data);
    const [primary,backup,spare]=ctx.agents().split("</section>");
    assert.match(primary,/绑定 2 个项目.*排队 2.*执行中 1/s);
    assert.match(primary,/data-worker="&quot;worker&quot;"/);
    const badges=card=>Array.from(card.matchAll(/<li [^>]*>(.*?)<\/li>/gs),m=>m[1]);
    assert.deepEqual(badges(primary),["a · 上次未上报","c · 上次未上报"]);
    assert.deepEqual(badges(backup),["b"]);
    assert.deepEqual(badges(spare),[]);
    assert.match(backup,/绑定 1 个项目.*排队 1.*执行中 0/s);
    assert.match(backup,/data-worker="&quot;worker:backup&quot;"/);
    assert.match(spare,/暂无绑定项目/);
    assert.doesNotMatch(spare,/查看绑定任务/);
    assert.doesNotMatch(primary,/toggleAgent/);
    ctx.go(1,"worker");
    assert.equal(search.value,"worker");
    assert.deepEqual(data.tasks.filter(t=>t.status!=="done").filter(ctx.queueMatcher()).map(t=>t.project),["a","c","a"]);
    assert.equal(JSON.stringify(data),before);
    ctx.go(1);
    assert.equal(search.value,"");
    data.projects.push({name:'idle <&>"',worker:"worker"});
    data.agents[0].projects=["a","shared"];
    const refreshed=()=>badges(ctx.agents().split("</section>")[0]);
    const idle="idle &lt;&amp;&gt;&quot;";
    assert.deepEqual(refreshed(),["a","c · 上次未上报",idle+" · 上次未上报"]);
    data.agents[0].age=null;
    data.agents[0].projects=[];
    assert.deepEqual(refreshed(),["a","c",idle]);
    data.projects.at(-1).worker=null;
    assert.deepEqual(refreshed(),["a","c"]);
    data.agents[1].name=data.projects[1].worker='worker:"<test>';
    assert.match(ctx.agents(),/data-worker="&quot;worker:\\&quot;&lt;test&gt;&quot;"/);
    """
    subprocess.run(["node", "-e", script], cwd=Path(__file__).parent, check=True)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_explicit_worker_survives_normalization_refresh_and_batch_preview():
    script = r"""
    const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
    const search={value:""}, plain="worker:alpha", spaced=plain+" ";
    const data={projects:[{name:"A",worker:spaced},{name:"B",worker:plain}],
      tasks:[{id:"a",project:"A"},{id:"b",project:"B"},{id:"ref",project:"C",title:plain}]};
    let picker;
    const ctx=vm.createContext({data,sessionStorage:{},localStorage:{},show:html=>picker=html,
      document:{querySelectorAll:()=>[],getElementById:id=>id==="search"?search:{},documentElement:{classList:{toggle(){}}}},
      window:{scrollTo(){}},clearTimeout(){}});
    vm.runInContext(fs.readFileSync("static/workspace.js","utf8"),ctx);
    vm.runInContext("state=data; page=7; Q=data.tasks; owner=true; render=()=>{}",ctx);
    function check(...expected) {
      assert.deepEqual(data.tasks.filter(ctx.queueMatcher()).map(t=>t.id),expected);
      ctx.chooseBatch();
      assert.deepEqual([...picker.matchAll(/name=dropItem value="([^"]+)"/g)].map(m=>m[1]),expected);
    }
    ctx.go(1,spaced);
    assert.equal(search.value,spaced);
    check("a");
    data.projects.reverse();
    check("a");
    ctx.toggleQueueSearch();
    check("ref");
    ctx.toggleQueueSearch();
    check("a");
    data.projects[1].worker=null;
    check();
    search.value=plain;
    ctx.searchTasks({});
    check("b");
    search.value="  A  ";
    ctx.searchTasks({});
    check("a");
    ctx.go(1,plain);
    check("b");
    """
    subprocess.run(["node", "-e", script], cwd=Path(__file__).parent, check=True)
