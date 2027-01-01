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
