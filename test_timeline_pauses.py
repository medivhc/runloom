"""Exercise the same Gantt forecast and row labels used by the dashboard."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_paused_queue_does_not_reserve_lanes_or_predict_downstream_dates():
    script = """
    const assert = require("node:assert/strict"), vm = require("node:vm"), fs = require("node:fs");
    const now = Date.parse("2026-01-01T00:00:00Z"), minute = 60000;
    const ago = n => new Date(now - n * minute).toISOString();
    const queued = (id, project, dep) => ({id, project, dep, title:id, status:"queued", eta:20});
    const state = {
      projects:[{name:"beta",worker:"w",paused:true},{name:"alpha",worker:"w"}],
      tasks:[queued("grandchild","delta","child"), queued("child","gamma","head"),
        queued("head","beta"), queued("ready","alpha"), queued("orphan","gamma","missing")],
      decisions:[], runs:[]
    };
    const ctx = {state, window:{addEventListener(){}}, run:()=>null, row:()=>"",
      task:id=>state.tasks.find(t=>t.id===id), esc:String, fmt:String, group:(_,rows)=>rows.join("")};
    vm.runInNewContext(fs.readFileSync("static/timeline.js","utf8"),ctx);
    const before = JSON.stringify(state);
    const paused = ctx.schedule(now,state);
    assert.deepEqual([...paused.forecast.keys()],["ready"]);
    assert.equal(paused.forecast.get("ready")[0],now);
    assert.equal(paused.cursor,now+20*minute);
    const html = ctx.gantt();
    assert.equal(html.match(/项目已暂停/g)?.length,1);
    assert.equal(html.match(/上游项目暂停/g)?.length,2);
    assert.equal(html.match(/前置任务完成时间未定/g)?.length,1);
    assert.equal(JSON.stringify(state),before);

    state.projects[0].paused = false;
    const resumed = ctx.schedule(now,state);
    for (const [id,offset] of [["head",0],["child",20],["grandchild",40],["ready",20]])
      assert.equal(resumed.forecast.get(id)[0],now+offset*minute);
    assert.doesNotMatch(ctx.gantt(),/项目已暂停|上游项目暂停/);

    // Pausing a project affects queued work only. A live run still occupies
    // its actual worker and a finished run still satisfies dependencies.
    state.projects[0].paused = true;
    state.tasks.push({...queued("live","beta"),status:"running",run:"r"},
      {...queued("old","beta"),status:"done",run:"d"},
      queued("after-live","free","live"),queued("after-old","other","old"));
    state.runs.push({id:"r",started:ago(5),worker:"w"},{id:"d",history:[{at:ago(40)}]});
    const active = ctx.schedule(now,state);
    assert.equal(active.ends.get("old"),now-40*minute);
    assert.equal(active.forecast.get("after-old")[0],now);
    assert.equal(active.forecast.get("after-live")[0],now+15*minute);
    assert.equal(active.forecast.get("ready")[0],now+15*minute);
    """
    subprocess.run(["node", "-e", script], cwd=Path(__file__).parent, check=True)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_only_explicitly_bound_paused_worker_holds_its_queue():
    script = """
    const assert = require("node:assert/strict"), vm = require("node:vm"), fs = require("node:fs");
    const ctx = {window:{addEventListener(){}}};
    vm.runInNewContext(fs.readFileSync("static/timeline.js","utf8"),ctx);
    const queued = (id, project, dep) => ({id, project, dep, status:"queued", eta:1});
    const state = {
      agents:[{name:"w",paused:true},{name:"other",paused:false}],
      projects:[{name:"bound",worker:"w"},{name:"second",worker:"other"},
        {name:"free",worker:null},{name:"both",worker:"w",paused:true}],
      tasks:[queued("leaf","free","child"), queued("child","second","head"),
        queued("head","bound"),queued("active","second"),queued("flex","free"),
        queued("both","both"),queued("unknown","unconfigured"),
        {...queued("live","bound"),status:"running",run:"r"}],
      decisions:[],runs:[{id:"r",started:new Date(0).toISOString(),worker:"w"}]
    };
    const paused = ctx.schedule(0,state);
    assert.deepEqual([...paused.forecast.keys()],["active","flex","unknown"]);
    assert.equal(paused.ends.get("live"),60000);
    assert.match(paused.holds.get("head"),/^绑定执行机已暂停/);
    for (const id of ["child","leaf"]) assert.match(paused.holds.get(id),/^上游绑定执行机暂停/);
    assert.match(paused.holds.get("both"),/^项目已暂停/);
    state.agents[0].paused = false;
    const resumed = ctx.schedule(0,state);
    assert.equal(resumed.forecast.get("head")[0],60000);
    assert.equal(resumed.forecast.get("leaf")[0],180000);
    assert.deepEqual([...resumed.holds.keys()],["both"]);
    """
    subprocess.run(["node", "-e", script], cwd=Path(__file__).parent, check=True)
