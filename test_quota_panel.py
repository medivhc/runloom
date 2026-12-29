"""Offline rendering contract; actual touch viewport is exercised by verify_ui."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for offline rendering")
def test_quota_warning_keeps_totals_and_permission():
    script = """
    const fs = require('node:fs'), vm = require('node:vm'), a = require('node:assert/strict');
    const ctx = {state:{}, owner:true, fmt: String, urgency: n => n>=95?'danger':n>=80?'warn':''};
    vm.createContext(ctx);
    vm.runInContext(fs.readFileSync('static/overview.js','utf8'),ctx);
    const quota = {used:80,limit:100,percent:80,start:'start',reset:'reset',missing:0};
    ctx.state.quota = quota;
    let html = ctx.quotaPanel();
    a(!html.includes('quotaMissing'));
    a(html.includes('额度预警 80.0%'));
    a(html.includes('$80.000000 / $100'));
    quota.missing = 2;
    html = ctx.quotaPanel();
    a(html.includes('id=quotaMissing') && html.includes('role=note'));
    a(html.includes('2 个阶段未上报费用') && html.includes('实际费用可能更高'));
    a(html.includes('额度预警 80.0%') && html.includes('$80.000000 / $100'));
    a(html.includes('设置额度'));
    ctx.owner=false;
    html = ctx.quotaPanel();
    a(html.includes('quotaMissing') && !html.includes('设置额度'));
    """
    subprocess.run(
        [shutil.which("node"), "-e", script],
        cwd=Path(__file__).parent,
        env={},
        timeout=10,
        check=True,
    )
