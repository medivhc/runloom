"""Offline rendering checks for the decision list, in addition to verify_ui.py."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_same_title_different_projects_and_repeated_gate():
    script = """
    const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
    const search = {value: ''};
    const ctx = {
      owner: true, setInterval() {}, $: () => search, group: (name, rows, empty) => rows.join('') || empty,
      phaseName: String, fmt: String, esc: String, weakTag: () => '',
      state: {
        tasks: [
          {title: 'shared title', project:'alpha', run:'r1'},
          {title: 'shared title', project:'beta', run:'r2'}
        ],
        runs: [
          {id:'r1', history:[{phase:'evidence', verdict:'PARTIAL'}]},
          {id:'r2', history:[{phase:'evidence', verdict:'BLOCKED'}]}
        ]
      },
      D: [
        {run:'r1', id:'old1', target:'evidence', reason:'missing checks'},
        {run:'r2', id:'old2', target:'evidence', reason:'retry'}
      ]
    };
    vm.createContext(ctx);
    vm.runInContext(fs.readFileSync('static/navigation.js','utf8'),ctx);
    search.value = '  ALPHA ';
    assert.match(ctx.decisionInbox(), /未完成项/);
    assert.doesNotMatch(ctx.decisionInbox(), /old2/);
    search.value = 'retry';
    assert.match(ctx.decisionInbox(), /阻塞原因/);
    assert.doesNotMatch(ctx.decisionInbox(), /old1/);
    search.value = '';
    vm.runInContext("decisionFocus = 'old1'",ctx);
    assert.match(ctx.decisionInbox(), /decisions\\/old1\\/resolve/);
    ctx.D[0].id = 'new1';
    assert.match(ctx.decisionInbox(), /已不在待处理列表/);
    assert.doesNotMatch(ctx.decisionInbox(), /resolve/);
    """
    subprocess.run(
        [shutil.which("node"), "-e", script],
        cwd=Path(__file__).parent,
        env={},
        timeout=10,
        check=True,
    )


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_overview_keeps_local_receipts_separate_from_active_registrations():
    script = """
    const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
    const ctx = vm.createContext({
      owner: true, state: {actor: 'owner', tasks: [], runs: []}, esc: String, setInterval() {},
      search: {value: ''}, $: () => ctx.search, weakTag: () => '', phaseName: String,
      group: (title, rows, empty) => title + (rows.join('') || empty),
      D: [
        {id:'new', run:'same', guard:{actor:'owner:lin'}},
        {id:'cancelled', run:'other', guard:{actor:null}},
        {id:'remote', run:'r2', guard:{actor:'owner:lin'}},
        {id:'fourth', run:'r3', guard:{actor:'owner:lin'}}
      ]
    });
    for (const file of ['navigation','overview'])
      vm.runInContext(fs.readFileSync('static/'+file+'.js','utf8'),ctx);
    // A later decision on the same run must not displace the earlier local receipt.
    const local = vm.runInContext("submittingDecisions",ctx);
    local.set('old', {run:'same', actor:'owner', outcome:'unknown'});
    local.set('new', {run:'same', actor:'owner', outcome:'unknown'});
    const html = ctx.decisionRecovery();
    assert.match(html, /待核实的提交 · 4/);
    assert.deepEqual([...html.matchAll(/data-key="([^"]+)"/g)].map(m => m[1]), ['old','new','remote']);
    assert.equal(local.size, 2);
    vm.runInContext("decisionType = 'checks'",ctx);
    const inbox = ctx.decisionInbox();
    assert.ok(inbox.includes('显示 4 / 4 项'));
    assert.doesNotMatch(inbox, /cancelled|submitDecision/);
    assert.equal((inbox.match(/核实结果/g) || []).length, 4);
    ctx.search.value = '  SAME ';
    assert.ok(ctx.decisionInbox().includes('显示 2 / 4 项'));
    ctx.search.value = 'old';
    const old = ctx.decisionInbox();
    assert.ok(old.includes('显示 1 / 4 项'));
    assert.match(old, /data-key="old"/);
    assert.doesNotMatch(old, /data-key="new"/);
    ctx.search.value = '';
    ctx.owner = false;
    const saved = [...local];
    vm.runInContext('restoreSubmissions(null)',ctx);
    assert.doesNotMatch(ctx.decisionInbox(), /decision-checks|核实结果/);
    assert.equal(ctx.decisionRecovery(), '');
    ctx.owner = true;
    for (const [id, item] of saved) local.set(id, item);
    ctx.D = [];
    assert.match(ctx.decisionRecovery(), /待核实的提交 · 2/);
    local.clear();
    assert.equal(ctx.decisionRecovery(), '');
    """
    subprocess.run(
        [shutil.which("node"), "-e", script],
        cwd=Path(__file__).parent,
        env={},
        timeout=10,
        check=True,
    )
