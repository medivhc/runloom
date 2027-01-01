"""A pasted task ID must identify the same row in the queue and batch picker."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_queue_id_search_and_batch_scope():
    script = """
    const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
    const search = {value:''};
    let picker;
    const first = {id:'aabbcc001122', project:'Alpha', title:'Same', status:'queued'};
    const second = {id:'ccdd00112233', project:'Beta', title:'Same', status:'queued'};
    const active = {id:'aa0011223344', project:'Beta', title:'Same', status:'running', run:'abc123def456'};
    const ref = {id:'eeee11112222', project:'Beta', title:'See '+first.id+' '+active.id, status:'queued'};
    const tasks = [first,second,active,ref];
    const ctx = vm.createContext({tasks,sessionStorage:{},localStorage:{},show:html=>picker=html,
      document:{getElementById:id=>id==='search'?search:{}, querySelectorAll:()=>[],
        documentElement:{classList:{toggle(){}}}}});
    vm.runInContext(fs.readFileSync('static/workspace.js','utf8'),ctx);
    function pick(query) {
      search.value=query;
      vm.runInContext("state={tasks}; page=1; Q=tasks.filter(t=>t.status==='queued'); R=tasks.filter(t=>t.status==='running'); chooseBatch()",ctx);
      return [...picker.matchAll(/name=dropItem value="([^"]+)"/g)].map(m=>m[1]);
    }
    const before = JSON.stringify(tasks);
    assert.deepEqual(pick('  '+first.id.toUpperCase()+'  '),[first.id]);
    assert.ok(picker.includes('>'+first.id+'</code>'));
    assert.deepEqual(pick(second.id),[second.id]);
    assert.deepEqual(pick(active.id),[]);
    assert.deepEqual(pick('  sAMe  '),[first.id,second.id]);
    assert.deepEqual(pick('BETA'),[second.id,ref.id]);
    assert.deepEqual(pick('same alpha'),[first.id]);
    assert.deepEqual(pick('absent'),[]);
    assert.deepEqual(pick(''),[first.id,second.id,ref.id]);
    assert.equal(JSON.stringify(tasks),before);
    first.status='running';
    assert.deepEqual(pick(first.id),[]);
    first.status='done';
    assert.deepEqual(pick(first.id),[]);
    """
    subprocess.run(["node", "-e", script], cwd=Path(__file__).parent, check=True)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_queue_worker_filter_and_batch_stay_in_scope_across_refresh():
    script = r"""
    const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
    const search = {value:"  WORKER  "};
    const queued = (id, project, title="same") => ({id,project,title,status:"queued"});
    const data = {
      projects:[{name:"a",worker:"worker"},{name:"b",worker:"worker"},
        {name:"c",worker:"worker:backup"},{name:"worker",worker:null}],
      tasks:[queued("first","a"),queued("ref","worker","worker"),queued("second","b"),
        queued("other","c"),{...queued("live","a"),status:"running",run:"abc123"}]
    };
    let picker;
    const ctx = vm.createContext({data,setInterval(){},sessionStorage:{},localStorage:{},show:html=>picker=html,
      document:{getElementById:id=>id==="search"?search:{},querySelectorAll:()=>[],
        documentElement:{classList:{toggle(){}}}}});
    for (const name of ["workspace","navigation"])
      vm.runInContext(fs.readFileSync("static/"+name+".js","utf8"),ctx);
    vm.runInContext("state=data; page=1; owner=true; Q=state.tasks.slice(0,4); R=state.tasks.slice(4); row=t=>'<i>'+t.id+'</i>'; render=()=>{}",ctx);
    function check(expected, active=[]) {
      const before=JSON.stringify(data);
      const html=ctx.queueView();
      assert.deepEqual([...html.matchAll(/<i>(.*?)<\/i>/g)].map(m=>m[1]),[...active,...expected]);
      assert.equal(html.includes("批量放弃"),!!expected.length);
      ctx.chooseBatch();
      assert.deepEqual([...picker.matchAll(/name=dropItem value="([^"]+)"/g)].map(m=>m[1]),expected);
      assert.equal(JSON.stringify(data),before);
      return html;
    }
    assert.match(check(["first","second"],["live"]),/按文字搜索/);
    ctx.toggleQueueSearch();
    assert.match(check(["ref"]),/按绑定执行机筛选/);
    ctx.toggleQueueSearch();
    data.projects[0].worker=null;
    check(["second"]);
    data.projects[1].worker=null;
    check([]); // Last binding removed: never widen a batch to title matches.
    search.value="worker:backup";
    check(["other"]);
    search.value="abc123";
    check([],["live"]);
    search.value="same";
    check(["first","second","other"],["live"]);
    data.projects[2].worker="first";
    search.value="FIRST";
    check(["first"]); // Task IDs win over worker names.
    data.projects[0].worker="worker:Blue";
    data.projects[1].worker="worker:blue";
    data.tasks[1].title="worker:BLUE";
    search.value="worker:BLUE";
    assert.match(check([]),/区分大小写/);
    ctx.toggleQueueSearch();
    check(["ref"]);
    search.value="worker:Blue";
    check(["first"],["live"]);
    search.value="worker:blue";
    check(["second"]);
    data.projects[2].worker="worker:<test>";
    search.value="worker:<test>";
    assert.match(check(["other"]),/worker:&lt;test&gt;/);
    search.value="";
    check(["first","ref","second","other"],["live"]);
    """
    subprocess.run(["node", "-e", script], cwd=Path(__file__).parent, check=True)
