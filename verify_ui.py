"""Exercise the dashboard against an isolated server. Requires Playwright and Chromium."""

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from playwright.sync_api import sync_playwright


def cost_snapshot(page):
    # A compact response replaces #body. Resolve and measure the same live node
    # in one browser task, without keeping an element handle across that render.
    return page.evaluate("""() => {
        const el = document.querySelector("#quotaMissing.notice.warn");
        if (!el) return null;
        const box = el.getBoundingClientRect();
        return {
            title: document.getElementById("title").textContent,
            tab: document.querySelector("#tabs > [aria-current=page]")?.textContent,
            compact: !!state.history_page,
            count: el.querySelector("strong")?.innerText, text: el.innerText,
            rect: box.toJSON(), viewport: [innerWidth, innerHeight],
            scroll: [scrollX, scrollY], widths: [el.scrollWidth, el.clientWidth],
            visible: box.width > 0 && box.height > 0 && box.left >= 0 && box.top >= 0
                && box.right <= innerWidth && box.bottom <= innerHeight
                && el.scrollWidth <= el.clientWidth
        };
    }""")


def mobile_cost_warning(snapshot, missing):
    if not missing:
        assert snapshot is None, snapshot
        return
    assert snapshot and snapshot["tab"] == "总览" and snapshot["title"] == "工作总览", snapshot
    assert snapshot["count"] == f"{missing} 个阶段未上报费用", snapshot
    assert "实际费用可能更高" in snapshot["text"], snapshot
    assert snapshot["visible"], snapshot


def mobile_overview_return(page, base):
    # Reproduce Gantt -> overview with a pending compact request. Check both
    # the provisional view and the committed response, even on fast runners.
    url = base + "/api/state?limit=10"
    before = []

    def capture(route):
        try:
            before.append(cost_snapshot(page))
        finally:
            route.continue_()

    page.route(url, capture, times=1)
    with page.expect_response(url) as response:
        page.locator("#tabs > button").first.click()
    assert response.value.ok
    assert len(before) == 1
    mobile_cost_warning(before[0], 1)
    assert not before[0]["compact"], before[0]
    page.wait_for_function("() => page === 0 && !!state.history_page")
    after = cost_snapshot(page)
    mobile_cost_warning(after, 1)
    assert after["compact"], after
    print("Gantt to overview cost warning", before[0], after)


def mobile_primary_tabs(page):
    tabs = page.locator("#tabs > button")
    assert tabs.all_text_contents() == ["总览", "队列", "甘特", "决策", "进化", "更多"]
    for i, title in enumerate(["工作总览", "任务队列", "甘特图", "决策中心", "自进化"]):
        tabs.nth(i).tap()
        assert tabs.nth(i).get_attribute("aria-current") == "page"
        assert page.locator("#title").text_content() == title


def mobile_missing(browser, base, token, errors, *, owner):
    page = browser.new_page(
        viewport={"width": 390 if owner else 320, "height": 844},
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
    )
    page.set_default_timeout(7000)
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.fill("#auth input", token)
    page.tap("#auth button")
    page.wait_for_selector("#quotaMissing")
    mobile_cost_warning(cost_snapshot(page), 1)
    assert page.get_by_text("设置额度", exact=True).count() == int(owner)
    mobile_primary_tabs(page)
    page.tap("#tabs > button:nth-child(2)")
    if not owner:
        assert page.locator("[draggable=true]").count() == 0
        assert page.get_by_role("button", name="上移").count() == 0
        assert page.get_by_role("button", name="下移").count() == 0
        assert not page.locator("#add").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.close()


def mobile_order(browser, base, token, errors):
    page = browser.new_page(
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
    )
    page.set_default_timeout(7000)
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.fill("#auth input", token)
    page.tap("#auth button")
    page.wait_for_selector("#tabs > button")
    mobile_cost_warning(cost_snapshot(page), 0)
    mobile_primary_tabs(page)
    page.tap("#tabs > button:nth-child(2)")
    assert page.evaluate(
        'getComputedStyle(document.querySelector("#add")).transitionDuration === "0s"'
    )
    rows = page.locator("[draggable=true]")
    rows.first.get_by_text("two", exact=True).wait_for()
    rows.first.get_by_role("button", name="下移").tap()
    rows.first.get_by_text("one", exact=True).wait_for()
    page.reload()
    page.tap("#tabs > button:nth-child(2)")
    rows.first.get_by_text("one", exact=True).wait_for()
    rows.nth(1).get_by_role("button", name="上移").tap()
    rows.first.get_by_text("two", exact=True).wait_for()
    page.close()


def forecast_and_age(page):
    result = page.evaluate("""() => {
        const now = Date.now();
        const prior = new Date(now - 180000).toISOString();
        const tasks = [
          {id:"done",status:"done",run:"ready"},
          ...["a","b","c","d","e"].map((id,i) => ({
            id, project:id, status:"queued", eta:1, dep: i===0 ? "done" : i===4 ? "b" : null
          }))
        ];
        const {forecast,ends} = schedule(now, {
            tasks, runs:[], projects:[{name:"a",worker:"w"},{name:"b",worker:"w"}],
            decisions:[{run:"ready",target:"done",choice:"approve",resolved:prior}]
        });
        const ago = hours => new Date(now - hours*3600000).toISOString();
        return {
          starts: [...forecast.values()].map(([t]) => t-now),
          completed: ends.get("done") === Date.parse(prior),
          ages: ageLabel(ago(.5)).includes("warn") && ageLabel(ago(2)).includes("danger"),
          waits: decisionWait(ago(24)).includes("warn") && decisionWait(ago(72)).includes("danger"),
          unknownWait: [null, "broken", "2025-02-29T03:00:00Z", "2025-02-01T03:00:00", ago(-2)]
            .every(created => {
              const row = decisionRow({id:"d", run:"r", created}, null, []);
              return row.includes("时长未知") && row.includes("时间待核查") &&
                !row.includes("已等待") && !row.includes("1970") && !row.includes("Invalid Date");
            }),
          validWait: waitMinutes("2024-02-29T08:00:00+08:00", Date.parse("2024-02-29T00:02:00Z")) === 2,
          waitFilter: decisionWaitMatches({created: ago(30)}, 24) &&
            !decisionWaitMatches({created: ago(30)}, 72) &&
            decisionWaitMatches({created: ago(80)}, 72) &&
            !decisionWaitMatches({created: "broken"}, 24) &&
            !decisionWaitMatches({goal: {}}, 24) &&
            !decisionWaitMatches({goal: {created: ago(80)}}, 72) &&
            !decisionWaitMatches({proposal: {created: ago(30)}}, 72),
          weak: weakTag([{weak:true}]).includes("danger"),
          globalAge: $("who").textContent.includes("数据年龄"),
        };
    }""")
    assert result.pop("starts") == [0, 60000, 0, 0, 120000]
    assert all(result.values()), result


def check_inbox(page, role, run_id):
    row = page.locator("#body .row").filter(has_text="rework fixture")
    assert page.locator("#search").is_visible(), "Decision center needs a search field"
    assert page.locator("#decisionWait option").all_text_contents() == ["全部", "≥ 24 小时", "≥ 72 小时"]
    decision = page.evaluate("run => D.find(d => d.run === run).id", run_id)
    assert run_id in row.inner_text() and decision in row.inner_text()
    assert "probe" in row.inner_text() and "独立评审" in row.inner_text()
    count = page.locator("#decisionCount")
    total = page.evaluate("D.length")
    assert total >= 2 and count.inner_text() == f"显示 {total} / {total} 项"
    page.get_by_role("button", name="仅看运行").tap()
    page.fill("#search", "  " + decision.upper() + "  ")
    assert count.inner_text() == f"显示 1 / {total} 项"
    assert page.locator("#body .row").count() == 1
    page.evaluate("load(true)")
    assert row.is_visible()
    assert page.get_by_role("button", name="仅看运行").get_attribute("aria-pressed") == "true"
    page.fill("#search", "no-match")
    assert not row.count() and page.get_by_text("没有匹配的待办").is_visible()
    page.get_by_role("button", name="清除筛选").tap()
    assert count.inner_text() == f"显示 {total} / {total} 项"
    page.fill("#search", run_id)
    assert row.is_visible()
    if role == "viewer":
        assert row.locator("button").count() == 1
        row.get_by_text("查看证据", exact=True).tap()
        page.get_by_text("运行摘要", exact=True).wait_for()
        assert not page.locator("dialog pre").count()
        page.keyboard.press("Escape")
    else:
        row.get_by_text("查看证据", exact=True).tap()
        page.get_by_text("前往决策中心 →", exact=True).tap()
        page.wait_for_selector("#decisionBack")
        assert page.locator("#body .row").count() == 1 and row.is_visible()
        assert decision in page.locator("#body").inner_text()
        page.evaluate("load(true)")
        assert page.locator("#body .row").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    return decision


def rework_run(post, project):
    post("tasks", "owner", title="rework fixture", project=project, grade="S", eta=1)
    for phase, report in (("develop", "change"), ("review", "TRIAGE: open=1\n- [ ] regression")):
        job = post("claim", "worker", projects=[project])
        assert job["phase"] == phase
        post("result", "worker", run=job["run"], lease=job["lease"], session=phase,
             model=job["model"], verdict="PASS", report=report)
    return job


def review_return(browser, base, team, post, errors):
    job = rework_run(post, "probe")
    for role, width in (("viewer", 320), ("owner", 390)):
        page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True)
        page.set_default_timeout(7000)
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(base)
        page.fill("#auth input", team[role])
        page.tap("#auth button")
        heading = "待我决策" if role == "owner" else "待负责人决策"
        panel = page.locator("section").filter(has_text=heading)
        panel.get_by_text("rework fixture", exact=True).wait_for()
        assert "probe" in panel.inner_text() and job["run"] in panel.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.tap("#tabs > button:nth-child(4)")
        row = page.locator("#body .row").filter(has_text="rework fixture")
        row.get_by_text("查看证据", exact=True).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        decision_id = check_inbox(page, role, job["run"])
        action = row.get_by_role("button", name="退回修复")
        if role == "viewer":
            assert action.count() == 0
        else:
            page.once("dialog", lambda dialog: dialog.dismiss())
            action.tap()
            assert post("runs/" + job["run"], "owner")["status"] == "awaiting_decision"
            # The server commits the repair request but the browser loses the response.
            resolve = base + f"/api/decisions/{decision_id}/resolve"
            receipt = base + f"/api/runs/{job['run']}/decision-status/{decision_id}"
            calls = []
            held = []
            page.on("request", lambda req: calls.append((req.method, req.url))
                    if req.url in (resolve, receipt) else None)
            page.route(resolve, lambda route: held.append(route), times=1)
            page.once("dialog", lambda dialog: dialog.accept())
            # Synchronize on the submission handler finishing even when no extra GET is due.
            page.evaluate("""() => {
                const submit = submitDecision;
                submitDecision = (...args) => submit(...args).finally(() => window.submissionFinished = true);
            }""")
            with page.expect_request(resolve):
                action.tap()
            assert not row.locator("button:enabled").filter(has_text="退回修复").count()
            lookup = row.get_by_role("button", name="核实结果")
            lookup.wait_for()
            marker = f"runloom.receipts.v1/owner/{decision_id}"
            assert page.evaluate("key => sessionStorage.getItem(key)", marker) == job["run"]
            # A background refresh must not re-enable a conflicting decision.
            page.evaluate("load(true)")
            for label in ("放弃", "退回修复", "批准"):
                assert not row.locator("button:enabled").filter(has_text=label).count()
            lookup.tap()
            box = page.locator("#decisionReceipt")
            status = box.locator("[role=status]")
            status.filter(has_text="原决策仍待处理").wait_for()
            assert calls == [("POST", resolve), ("GET", receipt)]
            # Sync after the server commit, while the POST reply is still in transit.
            with page.expect_response(base + "/api/state"):
                box.get_by_text("返回并同步", exact=True).tap()
            assert held[0].fetch().status == 200
            page.evaluate("load(true)")
            assert not row.count()
            page.get_by_role("button", name="核实结果").tap()
            status.filter(has_text="原决策已处理 · 退回修复").wait_for()
            assert page.evaluate("key => sessionStorage.getItem(key)", marker) is None
            # The ledger already proved the terminal result. Losing the POST response
            # must not invalidate that result, even if no further reads are possible.
            page.context.set_offline(True)
            with page.expect_event("requestfailed", predicate=lambda req: req.url == resolve):
                held[0].abort()
            page.wait_for_function("window.submissionFinished === true")
            assert calls == [("POST", resolve)] + [("GET", receipt)] * 2
            page.context.set_offline(False)
            done = status.filter(has_text="原决策已处理 · 退回修复")
            done.wait_for()
            assert "操作人" in status.inner_text()
            assert "仅凭记录无法判断本次请求是否送达" in status.inner_text()
            with page.expect_response(receipt):
                box.get_by_text("重新核实", exact=True).tap()
            done.wait_for()
            assert calls == [("POST", resolve)] + [("GET", receipt)] * 3
            box.get_by_text("返回并同步", exact=True).tap()
            # The original row is already gone. Wait for the receipt entry to clear.
            page.get_by_role("button", name="核实结果").wait_for(state="detached")
            page.get_by_text("这条待办已不在待处理列表中").wait_for()
            assert decision_id in page.locator("#body").inner_text()
            assert page.locator("#body .row").count() == 0
            assert page.evaluate("key => sessionStorage.getItem(key)", marker) is None
            page.tap("#decisionBack")
            assert page.locator("#body .row").count() >= 1
            run = post("runs/" + job["run"], "owner")
            assert run["phase"] == "fix" and not run["pending"]
            assert any(e["event"] == "决策 · 退回修复" for e in run["events"])
        page.close()
    print("Decision search, scope, summary permissions and stale selection passed")
    print("Review return passed at 320/390px: viewer excluded, owner cancel, delayed POST, lost reply, read-only retry, same run and audit")


def unknown_decision(browser, base, team, post, errors):
    run = rework_run(post, "receipt")["run"]
    key = post(f"runs/{run}", "owner")["pending"][0]["id"]
    resolve = f"{base}/api/decisions/{key}/resolve"
    receipt = f"{base}/api/runs/{run}/decision-status/{key}"
    page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
    page.set_default_timeout(7000)
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.tap("#auth button")
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(3)")
    row = page.locator(f'.decisionRow[data-key="{key}"]')
    action = row.get_by_text("退回修复", exact=True)
    action.wait_for()
    box = page.locator("#decisionReceipt")
    status = box.locator("[role=status]")
    lookup = row.get_by_text("核实结果", exact=True)

    def sync_and_return():
        with page.expect_response(base + "/api/state"):
            box.get_by_text("返回并同步", exact=True).tap()
        page.evaluate("load(true)")
        page.evaluate("go(2); go(3)")
        row.wait_for()
        for label in ("放弃", "退回修复", "批准"):
            assert not row.locator("button:enabled").filter(has_text=label).count(), label
        assert lookup.is_visible() and "提交结果未知" in row.inner_text()

    # A marked pre-write rejection is conclusive and must not strand the owner.
    reserve = f"{base}/api/decisions/{key}/reserve"
    page.route(reserve, lambda route: route.continue_(
        post_data=json.dumps({"choice": "invalid"})
    ), times=1)
    page.once("dialog", lambda dialog: dialog.accept())
    action.tap()
    box.locator("[data-notice]").filter(has_text="提交已被拒绝").wait_for()
    status.filter(has_text="请返回并同步后再操作").wait_for()
    box.get_by_text("返回并同步", exact=True).tap()
    row.locator("button:enabled").filter(has_text="退回修复").wait_for()
    assert not lookup.count()
    marker = f"runloom.receipts.v1/owner/{key}"
    assert page.evaluate("name => sessionStorage.getItem(name)", marker) is None

    # The transport buffers the exact POST for later delivery but reports failure now.
    buffered, calls = [], []

    def disconnect(route):
        buffered.append(route.request)
        route.abort("failed")

    page.on("request", lambda r: calls.append((r.method, r.url))
            if r.url in (reserve, resolve, receipt) else None)
    page.route(resolve, disconnect, times=1)
    # Storage failure must be visible before sending anything.
    page.evaluate("""() => {
        const write = Storage.prototype.setItem;
        Storage.prototype.setItem = function(key, value) {
            if (key.startsWith("runloom.receipts.")) {
                Storage.prototype.setItem = write;
                throw new DOMException("full", "QuotaExceededError");
            }
            return write.call(this, key, value);
        };
    }""")
    page.once("dialog", lambda dialog: dialog.accept())
    action.tap()
    row.get_by_role("alert").filter(has_text="本次未提交").wait_for()
    assert not calls and action.is_enabled()
    page.once("dialog", lambda dialog: dialog.accept())
    action.tap()
    status.filter(has_text="原决策仍待处理").wait_for()
    sync_and_return()

    # A different identity in the same tab must not inherit this owner's checks.
    assert page.evaluate("name => sessionStorage.getItem(name)", marker) == run
    page.evaluate("value => { token = sessionStorage.token = value; }", team["viewer"])
    page.reload()
    page.wait_for_function("state?.actor === 'viewer' && !!state.history_page")
    assert not page.locator("#decisionRecovery").count()
    page.evaluate("value => { token = sessionStorage.token = value; }", team["owner"])
    # A full browser reload must keep the same guard, even after an initial pending read.
    page.reload()
    page.wait_for_function("state?.actor === 'owner' && !!state.history_page")
    page.locator("#decisionRecovery").get_by_text("查看核实项 →", exact=True).tap()
    row.wait_for()
    assert page.locator("#decision-checks").get_attribute("aria-pressed") == "true"
    assert page.locator("#decisionCount").inner_text() == "显示 1 / 1 项"
    for label in ("放弃", "退回修复", "批准"):
        assert not row.locator("button:enabled").filter(has_text=label).count(), label
    assert lookup.is_visible()
    assert calls == [("POST", reserve), ("POST", resolve), ("GET", receipt)]
    page.route(receipt, lambda route: route.abort(), times=1)
    lookup.tap()
    status.filter(has_text="暂时无法核实").wait_for()
    sync_and_return()

    # Do not let a hung lookup block manual verification or unlock the POST.
    stalled = []
    page.route(receipt, lambda route: stalled.append(route), times=1)
    lookup.tap()
    status.filter(has_text="核实超时").wait_for(timeout=16000)
    stalled[0].abort()
    box.get_by_text("重新核实", exact=True).tap()
    status.filter(has_text="原决策仍待处理").wait_for()
    sync_and_return()
    assert post(f"runs/{run}", "owner")["status"] == "awaiting_decision"
    assert len(buffered) == 1 and buffered[0].post_data_json["choice"] == "request_fix"
    assert buffered[0].post_data_json["version"]
    assert page.request.fetch(buffered[0]).status == 200
    # After delivery the item has disappeared from the inbox. The overview still links
    # to its own receipt, never to another decision on this run.
    page.reload()
    page.wait_for_function("!!state?.history_page")
    recovery = page.locator("#decisionRecovery")
    recovery.wait_for()
    assert key in recovery.inner_text() and run in recovery.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.evaluate("key => D.some(d => d.id === key)", key)
    recovery.get_by_text("查看核实项 →", exact=True).tap()
    page.locator("#decision-checks").wait_for()
    assert page.locator("#decisionCount").inner_text() == "显示 1 / 1 项"
    assert not page.locator(".decisionRow").count()
    page.fill("#search", "missing-key")
    assert page.get_by_text("没有匹配的核实项").is_visible()
    page.fill("#search", run.upper())
    page.evaluate("load(true)")
    assert page.locator(f'#body button[data-key="{key}"]').count() == 1
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate("go(0)")
    recovery.wait_for()
    recovery.get_by_text("核实结果", exact=True).tap()
    status.filter(has_text="原决策已处理 · 退回修复").wait_for()
    box.get_by_text("返回并同步", exact=True).tap()
    recovery.wait_for(state="detached")
    assert page.evaluate("name => sessionStorage.getItem(name)", marker) is None
    page.reload()
    page.wait_for_function("!!state?.history_page")
    assert not recovery.count()
    page.evaluate("go(3)")
    page.wait_for_function("!state.history_page")
    assert not row.count()
    assert calls == [("POST", reserve), ("POST", resolve)] + [("GET", receipt)] * 5, calls
    assert not page.locator(f'button[data-key="{key}"]').count()
    assert post(f"runs/{run}", "owner")["phase"] == "fix"
    page.close()
    print("Unknown decision passed: explicit rejection, pending, navigation, failed and timed-out reads, one buffered POST")
    print("Reload recovery passed: pending guard, removed row, explicit receipt GET, confirmed cleanup")


def parallel_decision(browser, base, team, post, errors):
    run = rework_run(post, "parallel")["run"]
    key = post(f"runs/{run}", "owner")["pending"][0]["id"]
    prefix = f"{base}/api/decisions/{key}/"
    context = browser.new_context(viewport={"width": 320, "height": 844}, has_touch=True)
    first, second = context.new_page(), context.new_page()
    selector = f'.decisionRow[data-key="{key}"]'
    for page in (first, second):
        page.set_default_timeout(7000)
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(base)
        page.fill("#auth input", team["owner"])
        page.tap("#auth button")
        page.wait_for_function("!!state?.history_page")
        page.evaluate("go(3)")
        page.locator(selector).wait_for()

    # Both tabs saw an available decision. Delay the first final write at the transport.
    held, writes = [], []
    first.route(prefix + "resolve", lambda route: held.append(route), times=1)
    first.once("dialog", lambda dialog: dialog.accept())
    with first.expect_request(prefix + "resolve"):
        first.locator(selector).get_by_text("退回修复", exact=True).tap()
    second.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    row = second.locator(selector)
    second.once("dialog", lambda dialog: dialog.accept())
    with second.expect_response(prefix + "reserve") as clash:
        row.get_by_text("放弃", exact=True).tap()
    assert clash.value.status == 409
    box = second.locator("#decisionReceipt")
    box.get_by_text("已登记", exact=False).wait_for()
    box.get_by_text("返回并同步", exact=True).tap()
    row.get_by_text("owner 已登记，等待核实", exact=True).wait_for()
    row.get_by_text("核实结果", exact=True).wait_for()
    for label in ("放弃", "退回修复", "批准"):
        assert not row.locator("button").filter(has_text=label).count()
    assert writes == [prefix + "reserve"]

    row.get_by_text("核实结果", exact=True).tap()
    cancel = box.get_by_text("撤销登记", exact=True)
    second.once("dialog", lambda dialog: dialog.dismiss())
    cancel.tap()
    assert writes == [prefix + "reserve"]
    box.get_by_text("返回并同步", exact=True).tap()

    # The second tab has no session marker. The submitting tab has both sources.
    for page in (second, first):
        page.evaluate("go(0)")
        page.wait_for_function("!!state?.history_page")
        assert page.evaluate("key => D.some(d => d.id === key && d.guard?.actor === 'owner')", key)
        panel = page.locator("#decisionRecovery")
        assert panel.count() == 1, "Missing cross-tab receipt on overview"
        assert "待核实的提交 · 1" in panel.inner_text() and run in panel.inner_text()
        assert panel.locator(".row").count() == 1 and "owner 已登记" in panel.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert second.evaluate("submittingDecisions.size") == 0
    assert first.evaluate("submittingDecisions.size") == 1
    preview = second.locator("section").filter(has_text="待我决策").filter(has_text=run)
    assert "已登记" in preview.inner_text()
    receipt = f"{base}/api/runs/{run}/decision-status/{key}"
    with second.expect_request(receipt) as lookup:
        second.locator(f'#decisionRecovery button[data-key="{key}"]').tap()
    assert lookup.value.method == "GET"
    box.locator("[role=status]").filter(has_text="owner 已登记「退回修复」").wait_for()
    assert writes == [prefix + "reserve"]
    second.once("dialog", lambda dialog: dialog.accept())
    cancel.tap()
    box.get_by_text("原登记已撤销", exact=False).wait_for()
    assert writes == [prefix + "reserve", prefix + "cancel"]
    with first.expect_response(prefix + "resolve") as late:
        held[0].continue_()
    assert late.value.status == 409
    assert post(f"runs/{run}", "owner")["status"] == "awaiting_decision"
    box.get_by_text("返回并同步", exact=True).tap()
    second.locator("#decisionRecovery").wait_for(state="detached")
    assert "已登记" not in preview.inner_text()
    second.evaluate("go(3)")
    row.wait_for()
    second.once("dialog", lambda dialog: dialog.accept())
    # The server accepted a new reservation but the browser never got the reply.
    def lose_reply(route):
        assert route.fetch().status == 200
        route.abort()

    second.route(prefix + "reserve", lose_reply, times=1)
    row.get_by_text("退回修复", exact=True).tap()
    box.locator("[data-notice]").filter(has_text="尚未发送决定").wait_for()
    box.locator("[role=status]").filter(has_text="已登记").wait_for()
    assert writes == [prefix + "reserve", prefix + "cancel", prefix + "reserve"]
    second.once("dialog", lambda dialog: dialog.accept())
    cancel.tap()
    box.locator("[role=status]").filter(has_text="原登记已撤销").wait_for()
    box.get_by_text("返回并同步", exact=True).tap()

    second.once("dialog", lambda dialog: dialog.accept())
    with second.expect_response(prefix + "resolve") as final:
        row.get_by_text("退回修复", exact=True).tap()
    assert final.value.status == 200
    assert writes == [prefix + op for op in ("reserve", "cancel", "reserve", "cancel", "reserve", "resolve")]
    assert post(f"runs/{run}", "owner")["phase"] == "fix"
    context.close()
    print("Overview receipts passed: remote registration, deduplication, exact read, cancellation cleanup at 320px")
    print("Two-tab reservation passed: stale conflict, cancel confirmation, late write rejected, lost registration reply, fresh decision accepted")


def dependency_alerts(browser, base, team, post, errors, parent, run):
    # Reuse the earlier blocked run only after the decision tests have finished.
    def enqueue(dep):
        return post("tasks", "owner", title="same title", project="dependent", grade="S", eta=1, dep=dep)

    first = enqueue(parent)
    indirect = enqueue(first)
    key = post(f"runs/{run}", "owner")["pending"][0]["id"]
    post(f"decisions/{key}/resolve", "owner", choice="drop")
    post("projects/save", "owner", name="dependent", worker=None, paused=True, version=0)
    post("agent/report", "coordinator")
    second = enqueue(parent)  # The synchronized queue is newer than the report.
    page = browser.new_page(viewport={"width": 320, "height": 844}, has_touch=True)
    page.set_default_timeout(7000)
    page.on("pageerror", lambda err: errors.append(str(err)))
    writes = []
    page.on("request", lambda req: writes.append(req.method) if req.method != "GET" else None)
    page.goto(base)
    page.fill("#auth input", team["viewer"])
    page.tap("#auth button")
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(7)")
    alert = page.locator(".dependencyAlerts")
    assert "上游已放弃 1 条" in alert.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    alert.get_by_role("button", name="查看受影响任务").tap()
    modal = page.locator("#modal")
    text = modal.inner_text()
    assert "受影响任务 · 2" in text and text.count("下游项目已暂停") == 2
    assert first in text and second in text and indirect not in text
    assert text.count(parent) == 2 and "isolated test fault" not in text
    assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
    modal.get_by_role("button", name="关闭").tap()
    page.evaluate("go(1)")
    search = page.locator("#search")
    assert "任务编号" in search.get_attribute("aria-label")
    search.fill("  " + first.upper() + "  ")
    page.evaluate("load(true)")
    assert page.locator("#body .row code").all_text_contents() == [first]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    search.fill("dependent")
    assert set(page.locator("#body .row code").all_text_contents()) == {first, indirect, second}
    rows = page.locator("#body .row.locked")
    assert rows.count() == 3
    direct = rows.filter(has_text="上游已放弃")
    assert direct.count() == 2
    assert all(parent in text and "isolated fault" in text for text in direct.all_inner_texts())
    assert first in rows.filter(has_text="上游排队中").inner_text()
    assert rows.filter(has_text="项目已暂停").count() == 3
    assert not rows.locator("button").count()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    print("Queue dependencies passed: direct reasons, pause and read-only mobile layout")

    # A worker pause is separate from both the project pause and the dropped parent.
    post("projects/save", "owner", name="dependent", worker="worker", paused=True, version=1)
    post("agents/pause", "owner", name="worker", paused=True)
    search.fill(first)
    page.evaluate("load(true)")
    assert rows.locator("code").all_text_contents() == [first]
    text = rows.inner_text()
    assert all(label in text for label in ("上游已放弃", "项目已暂停", "绑定执行机", "worker", "已暂停派发"))
    assert "上次心跳未上报此项目" in text
    assert rows.locator("button").all_text_contents() == ["核对执行机"]
    rows.get_by_role("button", name="核对执行机").tap()
    assert "dependent · 上次未上报" in modal.inner_text()
    assert modal.locator("button").all_text_contents() == ["关闭", "刷新绑定"]
    assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
    modal.get_by_role("button", name="刷新绑定").tap()
    modal.get_by_text("dependent · 上次未上报", exact=True).wait_for()
    modal.get_by_role("button", name="关闭").tap()
    assert search.input_value() == first
    assert rows.locator("code").all_text_contents() == [first]
    print("Queue agent inspection passed: viewer, exact binding, refresh and search preserved")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    post("agents/pause", "owner", name="worker", paused=False)
    page.evaluate("load(true)")
    text = rows.inner_text()
    assert "已暂停派发" not in text and "项目已暂停" in text and "上游已放弃" in text
    assert "上次心跳未上报此项目" in text
    print("Queue worker status passed: exact ID, independent holds, missing project and refresh")

    page.evaluate("go(7)")
    bound = page.locator("""button[data-worker='"worker"']""")
    assert "排队 3" in bound.locator("..").inner_text()
    bindings = bound.locator("..").get_by_role("list", name="绑定项目")
    assert bindings.get_by_role("listitem").all_text_contents() == ["dependent · 上次未上报"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    queue_mode = page.locator("#queueSearchMode")
    bound.tap()
    queue_mode.wait_for()
    assert search.input_value() == "worker"
    assert set(page.locator("#body .row code").all_text_contents()) == {first, indirect, second}
    assert page.get_by_text("上次心跳未上报此项目", exact=True).count() == 3
    print("Agent queue link passed: bound names, heartbeat mismatch, viewer navigation and exact scope")
    search.fill("  WORKER  ")
    assert "执行机全名" in search.get_attribute("aria-label")
    page.evaluate("load(true)")
    assert set(page.locator("#body .row code").all_text_contents()) == {first, indirect, second}
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.get_by_role("button", name="批量放弃").count()
    assert not page.get_by_role("button", name="查放弃记录").count()
    page.get_by_role("button", name="按文字搜索").tap()
    page.get_by_role("button", name="按绑定执行机筛选").tap()
    post("projects/save", "owner", name="dependent", worker=None, paused=True, version=2)
    page.evaluate("load(true)")
    assert not page.locator("#body .row code").count()
    assert page.get_by_role("button", name="按文字搜索").is_visible()
    print("Queue worker filter passed: full name, mode toggle and unbind refresh")
    page.evaluate("go(7)")
    assert not bound.count()
    assert not page.get_by_role("list", name="绑定项目").count()
    page.evaluate("go(1)")
    assert search.input_value() == ""

    search.fill("not-a-queue-task")
    assert "暂无匹配任务" in page.locator("#body").inner_text()
    search.fill("")
    assert first in page.locator("#body .row code").all_text_contents()
    assert not page.get_by_text("上次心跳未上报此项目", exact=True).count()
    assert not writes, writes
    print("Queue search passed: viewer, same title, exact task ID, refresh, reset and no writes")
    page.close()
    print("Dependency alerts passed: viewer, old scan, two direct tasks, pause, no writes")


def exact_worker_batch(browser, base, team, post, errors):
    plain = "worker:alpha"
    spaced = plain + " "
    first, second, reference = [
        post("tasks", "owner", title=title, project=project, grade="S", eta=1)
        for project, title in (("scope-a", "first"), ("scope-b", "second"), ("scope-ref", plain))
    ]
    for project, worker in (("scope-a", spaced), ("scope-b", plain)):
        post("projects/save", "owner", name=project, worker=worker, paused=False, version=0)
    before = post("queue", "owner")
    page = browser.new_page()
    page.set_default_timeout(7000)
    page.on("pageerror", lambda err: errors.append(str(err)))
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.click("#auth button")
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(7)")
    page.wait_for_function("!state.history_page")
    page.locator("""button[data-worker='"worker:alpha "']""").click()
    search = page.locator("#search")
    rows = page.locator("#body .row code")
    mode = page.locator("#queueSearchMode")
    batch = page.get_by_role("button", name="批量放弃")
    assert search.input_value() == spaced
    assert "worker:alpha␠" in page.locator(".queueScope").inner_text()
    assert rows.all_text_contents() == [first]
    page.evaluate("load(true)")
    assert rows.all_text_contents() == [first]
    mode.click()
    assert rows.all_text_contents() == [reference]
    mode.click()
    assert rows.all_text_contents() == [first]
    batch.click()
    options = page.locator("#modal [name=dropItem]")
    assert options.evaluate_all("els => els.map(el => el.value)") == [first]
    options.check()
    with page.expect_response(base + "/api/batch/preview") as preview:
        page.get_by_role("button", name="核对清单").click()
    assert [item["id"] for item in preview.value.json()["items"]] == [first]
    page.locator("#confirmBatch").wait_for()
    assert page.locator("#modal p").first.inner_text() == f"{first} · scope-a · first"
    assert page.locator("#confirmBatch").is_disabled()
    page.keyboard.press("Escape")
    post("projects/save", "owner", name="scope-a", worker=None, paused=False, version=1)
    page.evaluate("load(true)")
    assert not rows.count() and not batch.count()
    mode.click()
    assert rows.all_text_contents() == [reference]
    mode.click()
    assert not rows.count() and not batch.count()
    search.press("End")
    search.press("Backspace")
    assert search.input_value() == plain and rows.all_text_contents() == [second]
    search.fill(" " + first.upper() + " ")
    assert rows.all_text_contents() == [first]
    assert writes == [base + "/api/batch/preview"], writes
    assert post("queue", "owner") == before
    page.close()
    print("Exact worker passed: trailing space, refresh, text toggle, owner batch preview, unbind and edit")


CONTROL_WORKERS = (
    "worker:pair\rend", "worker:pair\nend", "worker:pair\r\nend",
    "worker:null\x00end", "worker:null\ufffdend",
)


def control_worker_batches(browser, base, team, post, errors):
    tasks = {}
    for i, name in enumerate(CONTROL_WORKERS):
        project = f"control-{i}"
        tasks[project] = post("tasks", "owner", title="same", project=project, grade="S", eta=1)
        post("projects/save", "owner", name=project, worker=name, paused=False, version=0)
    before = post("queue", "owner")
    page = browser.new_page()
    page.set_default_timeout(7000)
    page.on("pageerror", lambda err: errors.append(str(err)))
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.click("#auth button")
    page.wait_for_function("!!state?.history_page")
    for (project, task_id), name in zip(tasks.items(), CONTROL_WORKERS, strict=True):
        page.evaluate("go(7)")
        page.wait_for_function("!state.history_page")
        # Select the card by its project, independently of the encoded identity.
        card = page.locator("#body section").filter(has=page.get_by_text(project, exact=True))
        assert card.locator("strong").first.inner_text() == json.dumps(name)
        card.get_by_role("button", name="查看绑定任务 →").click()
        assert page.locator(".queueScope strong").inner_text() == json.dumps(name)
        rows = page.locator("#body .row code")
        assert rows.all_text_contents() == [task_id], (project, rows.all_text_contents(), tasks)
        page.evaluate("load(true)")
        assert rows.all_text_contents() == [task_id]
        page.get_by_role("button", name="批量放弃").click()
        options = page.locator("#modal [name=dropItem]")
        assert options.evaluate_all("els => els.map(el => el.value)") == [task_id]
        options.check()
        with page.expect_response(base + "/api/batch/preview") as preview:
            page.get_by_role("button", name="核对清单").click()
        assert [item["id"] for item in preview.value.json()["items"]] == [task_id]
        page.locator("#confirmBatch").wait_for()
        assert page.locator("#modal p").first.inner_text() == f"{task_id} · {project} · same"
        assert page.locator("#confirmBatch").is_disabled()
        page.keyboard.press("Escape")
    assert writes == [base + "/api/batch/preview"] * len(tasks), writes
    assert post("queue", "owner") == before

    # Saving a pause must not silently rebind the project to a different worker.
    page.evaluate("go(6)")
    for project, name in zip(tasks, CONTROL_WORKERS, strict=True):
        card = page.locator("#body section").filter(has=page.get_by_text(project, exact=True))
        card.get_by_role("button", name="派发设置").click()
        assert page.locator("#projectForm option:checked").first.inner_text().startswith(json.dumps(name))
        page.select_option("#projectForm select[name=paused]", "yes")
        with page.expect_response(base + "/api/projects/save") as saved:
            page.click("#projectForm button")
        assert saved.value.ok and saved.value.request.post_data_json["worker"] == name
        page.wait_for_function(
            "([project,name]) => state.projects.some(p => p.name === project && p.worker === name && p.paused)",
            arg=[project, name],
        )
    assert writes == [base + "/api/batch/preview"] * len(tasks) + [base + "/api/projects/save"] * len(tasks)
    assert post("queue", "owner") == before
    page.close()
    print("Control worker identities passed: CR, LF, CRLF, NUL and replacement character, owner previews and project saves")


def batch_binding_change(browser, base, team, post, errors):
    worker = "worker:alpha "
    ids = [post("tasks", "owner", project=name, grade="S", eta=1, title="scope check")
           for name in ("batch-bound", "batch-other")]
    post("projects/save", "owner", name="batch-bound", worker=worker, paused=False, version=0)
    order = post("queue", "owner")
    page = browser.new_page(viewport={"width": 320, "height": 900}, has_touch=True)
    page.set_default_timeout(7000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.tap("#auth button")
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(7)")
    page.wait_for_function("!state.history_page")
    page.locator("""button[data-worker='"worker:alpha "']""").tap()
    batch = page.get_by_role("button", name="批量放弃")
    modal = page.locator("#modal")
    preview = modal.get_by_role("button", name="核对清单")
    option = modal.locator("[name=dropItem]")
    endpoint = base + "/api/batch/preview"
    batch.tap()
    assert option.evaluate_all("els=>els.map(el=>el.value)") == ids[:1]
    assert "worker:alpha␠" in modal.inner_text()
    option.check()
    with page.expect_response(endpoint) as response:
        preview.tap()
    assert response.value.request.post_data_json["worker"] == worker
    assert response.value.json()["worker"] == worker
    confirm = page.locator("#confirmBatch")
    confirm.wait_for()
    assert confirm.is_disabled() and "worker:alpha␠" in modal.inner_text()
    assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
    post("projects/save", "owner", name="batch-bound", worker=worker.strip(), paused=False, version=1)
    with page.expect_response(base + "/api/batch/confirm", timeout=18000) as conflict:
        confirm.tap(timeout=16000)
    assert conflict.value.status == 409
    assert "未放弃任何任务" in modal.get_by_role("alert").inner_text()
    assert not confirm.count()
    modal.get_by_role("button", name="刷新队列").tap()
    page.wait_for_function("!document.querySelector('#body .row code')")
    assert not batch.count() and "worker:alpha␠" in page.locator(".queueScope").inner_text()
    assert post("queue", "owner") == order
    print("Batch binding passed: exact worker, real wait, changed assignment, conflict and scoped refresh")
    page.close()


def late_batch_preview(browser, base, team, post, errors):
    ids = [post("tasks", "owner", project="preview-delay", grade="S", eta=1, title=title)
           for title in ("first preview", "second preview")]
    before = post("queue", "owner")
    page = browser.new_page()
    page.set_default_timeout(7000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.click("#auth button")
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(1)")
    page.wait_for_function("!state.history_page")
    endpoint = base + "/api/batch/preview"
    held = []
    page.route(endpoint, lambda route: held.append((route, route.fetch())), times=1)
    button = page.get_by_role("button", name="核对清单")
    option = page.locator("#modal [name=dropItem]")

    def select(task):
        page.fill("#search", task)
        page.get_by_role("button", name="批量放弃").click()
        assert option.input_value() == task
        option.check()

    select(ids[0])
    with page.expect_request(endpoint) as request:
        button.click()
    assert request.value.post_data_json == {"ids": ids[:1]}
    assert button.is_disabled() and option.is_disabled()
    page.keyboard.press("Escape")
    select(ids[1])
    route, reply = held.pop()
    with page.expect_response(endpoint) as delayed:
        route.fulfill(response=reply)
    assert [item["id"] for item in delayed.value.json()["items"]] == ids[:1]
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    assert option.input_value() == ids[1] and option.is_checked()
    assert button.is_enabled() and not page.locator("#confirmBatch").count()
    with page.expect_response(endpoint) as current:
        button.click()
    assert current.value.request.post_data_json == {"ids": ids[1:]}
    page.locator("#confirmBatch").wait_for()
    assert ids[1] in page.locator("#modal").inner_text() and ids[0] not in page.locator("#modal").inner_text()
    page.keyboard.press("Escape")
    assert post("queue", "owner") == before
    page.close()
    print("Late batch preview passed: old reply ignored, second selection and queue preserved")


def batch_receipt(browser, base, team, post, errors):
    post("tasks", "owner", title="保留", project="receipt", grade="S", eta=1)
    task = post("tasks", "owner", title="核对订单", project="receipt", grade="S", eta=1)
    post("batch/preview", "owner", ids=[task])
    before = post("queue", "owner")
    page = browser.new_page(viewport={"width": 390, "height": 900}, has_touch=True)
    page.set_default_timeout(7000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    writes, reads, committed = [], [], []
    confirm = base + "/api/batch/confirm"
    status = base + "/api/batch/status"

    def track(request):
        if request.url == confirm:
            writes.append(request.method)
        if request.url.startswith(status):
            assert request.url == status
            reads.append(request.method)

    def lose_response(route):
        committed.append(route.fetch().status)
        route.abort()

    page.on("request", track)
    page.route(confirm, lose_response, times=1)
    page.route(status, lambda route: route.abort(), times=1)
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.tap("#auth button")
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(1)")
    page.wait_for_function("!state.history_page")
    page.fill("#search", task)
    page.get_by_role("button", name="批量放弃").tap()
    page.locator("[name=dropItem]").check()
    page.get_by_role("button", name="核对清单").tap()
    page.locator("#confirmBatch").tap(timeout=17000)
    modal = page.locator("#modal")
    modal.get_by_role("button", name="重新核对").wait_for()
    assert "无法核实" in modal.inner_text() and not page.locator("#confirmBatch").count()
    assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert committed == [200]
    page.reload()
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(1)")
    page.wait_for_function("!state.history_page")
    assert not page.get_by_role("button", name="批量放弃").count()
    page.get_by_role("button", name="核对结果").tap()
    modal.get_by_text("已放弃 1 项任务", exact=False).wait_for()
    assert task in modal.inner_text()
    modal.get_by_role("button", name="关闭").tap()
    assert not page.get_by_role("button", name="核对结果").count()
    assert page.get_by_role("button", name="批量放弃").is_visible()
    assert page.evaluate("pendingBatch()") is None
    assert writes == ["POST"] and reads == ["GET", "GET"]
    assert [t["id"] for t in post("queue", "owner")] == [t["id"] for t in before if t["id"] != task]
    print("Batch receipt passed: committed once, lost response, offline lookup, reload, GET recovery")
    page.close()
    batch_lookup(browser, base, team, task, errors)


def batch_lookup(browser, base, team, task, errors):
    # A new context cannot use the first tab's ticket or session storage.
    page = browser.new_page(viewport={"width": 320, "height": 850}, has_touch=True)
    page.set_default_timeout(7000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    calls = []
    page.on("request", lambda req: calls.append(req.method) if "/api/" in req.url else None)
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.tap("#auth button")
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(1)")
    page.wait_for_function("!state.history_page")
    assert page.evaluate("pendingBatch()") is None
    query = "  " + task.upper() + "  "
    page.fill("#search", query)
    lookup = page.get_by_role("button", name="查放弃记录")
    lookup.tap()
    modal = page.locator("#modal")
    results = page.locator("#batchHistory")
    results.get_by_text("已确认放弃", exact=True).wait_for()
    assert results.locator(".tag").all_text_contents() == ["已确认放弃", "暂未确认"]
    assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.locator("#batchTask").input_value() == task.upper()
    assert modal.locator("button").all_text_contents() == ["关闭", "查询记录"]
    endpoint = base + "/api/batch/history?task=" + task
    page.route(endpoint, lambda route: route.abort(), times=1)
    page.tap("#batchLookup button")
    results.get_by_text("查询失败", exact=False).wait_for()
    assert not results.locator(".tag").count()
    held = []
    page.route(endpoint, lambda route: held.append((route, route.fetch())), times=1)
    with page.expect_request(endpoint):
        page.tap("#batchLookup button")
    page.fill("#batchTask", "invalid")
    page.tap("#batchLookup button")
    with page.expect_response(endpoint) as response:
        route, reply = held[0]
        route.fulfill(response=reply)
    assert response.value.json()["task"] == task
    assert "12 位" in results.inner_text() and not results.locator(".tag").count()
    modal.get_by_role("button", name="关闭").tap()
    assert page.locator("#search").input_value() == query
    page.fill("#search", "")
    lookup.tap()
    assert page.locator("#batchTask").input_value() == ""
    page.fill("#batchTask", "000000000000")
    page.tap("#batchLookup button")
    results.get_by_text("未查到本人", exact=False).wait_for()
    page.fill("#batchTask", task)
    page.tap("#batchLookup button")
    results.get_by_text("已确认放弃", exact=True).wait_for()
    assert calls and set(calls) == {"GET"}
    print("Owner batch lookup passed: fresh login, 320px, two lists, network failure, stale reply, GET only")
    page.close()


def hidden_queue_moves(browser, base, team, post, errors):
    ids = [post("tasks", "owner", title="same", project=name, grade="S", eta=1)
           for name in ("order-a", "order-b", "order-c")]

    def order():
        return [item["id"] for item in post("queue", "owner")]

    before = order()
    assert before[-3:] == ids
    page = browser.new_page(viewport={"width": 320, "height": 850}, has_touch=True)
    page.set_default_timeout(7000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.tap("#auth button")
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(1)")
    page.wait_for_function("!state.history_page")
    page.fill("#search", ids[1])
    assert page.locator("#body .row code").all_text_contents() == [ids[1]]
    modal = page.locator("#modal")
    page.get_by_role("button", name="上移").tap()
    assert modal.locator("code").all_text_contents() == [ids[1], ids[0]]
    assert "后移一位" in modal.inner_text() and "order-a" in modal.inner_text()
    assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
    modal.get_by_role("button", name="关闭").tap()
    page.get_by_role("button", name="设为下一个").tap()
    assert modal.locator(".loglines code").all_text_contents() == before[:-2]
    modal.get_by_role("button", name="关闭").tap()
    assert not writes and order() == before
    down = page.get_by_role("button", name="下移")
    down.tap()
    assert modal.locator("code").all_text_contents() == [ids[1], ids[2]]
    assert "前移一位" in modal.inner_text()
    other = post("tasks", "owner", title="concurrent", project="order-d", grade="S", eta=1)
    endpoint = base + "/api/queue/order"
    with page.expect_response(endpoint) as conflict:
        page.tap("#confirmMove")
    assert conflict.value.status == 409 and conflict.value.request.post_data_json["before"] == before
    assert "本次未调整" in modal.get_by_role("alert").inner_text()
    assert order() == before + [other]
    modal.get_by_role("button", name="刷新队列").tap()
    page.wait_for_function("id => Q.at(-1)?.id === id", arg=other)
    assert page.input_value("#search") == ids[1]
    down.tap()
    with page.expect_response(endpoint) as success:
        page.tap("#confirmMove")
    assert success.value.status == 200 and writes == [endpoint, endpoint]
    assert order() == before[:-2] + [ids[2], ids[1], other]
    modal.wait_for(state="hidden")
    print("Filtered reorder passed: cancel, global pin preview, stale order, refresh, explicit move")

    # A lost write response must be resolved via the full order, not the
    # one visible task. An unrelated insertion later changes that verdict.
    page.wait_for_function("id => Q.at(-2).id === id", arg=ids[1])
    assert f"完整队列第 {len(before)} 位" in page.locator("#body [draggable=true]").inner_text()
    snapshot = base + "/api/state?readonly=1&limit=1"
    reads, committed = [], []

    def lose_reply(route):
        committed.append(route.fetch().status)
        route.abort()

    page.on("request", lambda req: reads.append(req.method) if req.url == snapshot else None)
    page.route(endpoint, lose_reply, times=1)
    page.route(snapshot, lambda route: route.abort(), times=1)
    page.get_by_role("button", name="上移").tap()
    page.tap("#confirmMove")
    status = page.locator("#moveStatus")
    status.get_by_text("暂时无法核对", exact=False).wait_for()
    assert committed == [200] and not page.locator("#confirmMove").count()
    # Missing or inconsistent queue totals must never imply the task left.
    for partial in (
        {"actor": "owner", "tasks": [], "history_page": {"totals": {}}},
        {"actor": "owner", "tasks": [], "history_page": {"totals": {"queued": len(before)}}},
    ):
        page.route(snapshot, lambda route: route.fulfill(json=partial), times=1)
        with page.expect_response(snapshot):
            page.tap("#readOrder")
        status.get_by_text("暂时无法核对", exact=False).wait_for()
    page.tap("#readOrder")
    status.get_by_text("当前队序与目标一致", exact=False).wait_for()
    assert f"当前第 {len(before)-1} 位" in status.inner_text()
    assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert order() == before + [other]
    extra = post("tasks", "owner", title="later", project="order-e", grade="S", eta=1)
    page.tap("#readOrder")
    status.get_by_text("其他变化", exact=False).wait_for()
    assert f"当前第 {len(before)-1} 位" in status.inner_text()
    assert reads == ["GET"] * 5 and writes == [endpoint] * 3
    modal.get_by_role("button", name="刷新队列").tap()
    page.wait_for_function("id => Q.at(-1)?.id === id", arg=extra)
    assert page.input_value("#search") == ids[1]
    assert f"完整队列第 {len(before)-1} 位" in page.locator("#body [draggable=true]").inner_text()
    print("Filtered order recovery passed: one write, failed read, exact match and later divergence")

    # Ordinary, unfiltered moves use the same recovery. While a response is
    # outstanding, a rapid second click must not emit a second write.
    page.fill("#search", "")
    previous = order()
    held = []
    page.route(endpoint, lambda route: held.append((route, route.fetch())), times=1)
    row = page.locator("#body [draggable=true]").filter(has=page.locator("code", has_text=extra))
    with page.expect_request(endpoint):
        row.get_by_role("button", name="上移").tap()
    page.wait_for_function("!!activeQueueMove()")
    # The request event and the browser pending marker precede the Python
    # interceptor's route.fetch() completion. Keep the response held, but
    # wait for the actual server commit before exercising duplicate input.
    deadline = time.monotonic() + 7
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert len(held) == 1, (len(held), writes)
    row.get_by_role("button", name="上移").tap()
    assert len(held) == 1 and writes == [endpoint] * 4, (len(held), writes)
    route, reply = held[0]
    assert reply.status == 200
    route.abort()
    status.get_by_text("当前队序与目标一致", exact=False).wait_for()
    modal.get_by_role("button", name="关闭").tap()
    page.get_by_role("button", name="核对顺序").wait_for()
    row.get_by_role("button", name="上移").tap()
    assert writes == [endpoint] * 4
    page.get_by_role("button", name="核对顺序").tap()
    status.get_by_text("当前队序与目标一致", exact=False).wait_for()
    assert order() == previous[:-2] + [extra, previous[-2]]
    modal.get_by_role("button", name="刷新队列").tap()
    page.wait_for_function("!activeQueueMove()")
    assert writes == [endpoint] * 4 and reads == ["GET"] * 7
    print("Direct order recovery passed: one write despite duplicate click, reopened read-only check")

    # Persist before the request returns. Reload and authenticate as another
    # actor before returning to the owner: neither may replay the POST.
    marker = "runloom.queue-order.v1/owner"
    assert page.evaluate("key => sessionStorage.getItem(key)", marker) is None
    previous = order()
    held.clear()

    def lose_reload_reply(route):
        held.append(route.fetch().status)
        route.abort()

    page.route(endpoint, lose_reload_reply, times=1)
    row = page.locator("#body [draggable=true]").filter(has=page.locator("code", has_text=extra))
    with page.expect_request(endpoint):
        row.get_by_role("button", name="下移").tap()
    page.wait_for_function("!!activeQueueMove()")
    record = page.evaluate("key => JSON.parse(sessionStorage.getItem(key))", marker)
    assert record == {"actor": "owner", "before": previous,
                      "expected": previous[:-2] + [previous[-1], extra], "to": len(previous)-1}
    # expect_request fires before the interception callback necessarily runs.
    # Wait for the actual lost-response recovery, not a fixed sleep or list race.
    status.get_by_text("当前队序与目标一致", exact=False).wait_for()
    assert held == [200] and writes == [endpoint] * 5
    page.reload()
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(1)")
    page.wait_for_function("!state.history_page")
    page.get_by_role("button", name="核对顺序").wait_for()
    page.evaluate("(value) => { token = sessionStorage.token = value; load(); }", team["viewer"])
    page.wait_for_function("state.actor === 'viewer'")
    assert not page.get_by_role("button", name="核对顺序").count()
    assert not page.locator("#moveStatus").count()
    page.evaluate("(value) => { token = sessionStorage.token = value; load(); }", team["owner"])
    page.wait_for_function("state.actor === 'owner'")
    page.get_by_role("button", name="核对顺序").tap()
    status.get_by_text("当前队序与目标一致", exact=False).wait_for()
    assert order() == record["expected"] and writes == [endpoint] * 5
    modal.get_by_role("button", name="刷新队列").tap()
    page.wait_for_function("!activeQueueMove()")
    assert page.evaluate("key => sessionStorage.getItem(key)", marker) is None

    # Malformed or foreign-actor markers fail closed and never reveal data.
    page.evaluate("key => sessionStorage.setItem(key, JSON.stringify({actor:'other',before:['secret']}))", marker)
    page.reload()
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(1)")
    page.wait_for_function("!state.history_page")
    page.get_by_role("alert").filter(has_text="无法读取排序核对记录").wait_for()
    assert "secret" not in page.locator("#body").inner_text()
    row = page.locator("#body [draggable=true]").filter(has=page.locator("code", has_text=extra))
    row.get_by_role("button", name="上移").tap()
    assert writes == [endpoint] * 5
    page.evaluate("key => sessionStorage.removeItem(key)", marker)
    page.reload()
    page.wait_for_function("!!state?.history_page")
    page.evaluate("go(1)")
    page.wait_for_function("!state.history_page")
    page.evaluate("""key => {
        const original = Storage.prototype.setItem;
        Storage.prototype.setItem = function(name, value) {
            if (name === key) throw Error("storage unavailable");
            return original.call(this, name, value);
        }
    }""", marker)
    row = page.locator("#body [draggable=true]").filter(has=page.locator("code", has_text=extra))
    row.get_by_role("button", name="上移").tap()
    page.get_by_role("alert").filter(has_text="本次未提交").wait_for()
    assert writes == [endpoint] * 5 and order() == record["expected"]
    print("Queue order reload recovery passed: actor scope, no replay, corrupt marker and storage failure")
    page.close()


def check(base, team):
    def post(op, actor, **data):
        response = httpx.post(
            base + "/api/" + op,
            json=data,
            headers={"Authorization": "Bearer " + team[actor]},
            trust_env=False,
        )
        response.raise_for_status()
        return response.json()

    post("ingest/nexus-next-web", "owner", summary="abcdef1234 · PASS · 3/3")
    post(
        "heartbeat",
        "worker",
        projects=["nexus-next", "probe", "receipt", "parallel"],
        routes={"default": "test-model", "review": "review-model"},
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("RUNLOOM_TEST_CHROMIUM"))
        page = browser.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(base)
        page.fill("#auth input", team["owner"])
        page.click("#auth button")
        page.wait_for_selector(".score")
        assert page.inner_text(".score") == "3"
        forecast_and_age(page)
        page.get_by_text("设置额度", exact=True).click()
        page.fill("#quotaForm [name=limit]", "100")
        page.fill("#quotaForm [name=reset]", "2099-01-01T00:00")
        page.click("#quotaForm button")
        page.get_by_text("已使用 0.0%", exact=True).wait_for()
        page.click("#theme")
        page.reload()
        page.wait_for_selector("html.dark #add")
        for title in ["one", "two"]:
            page.click("#add")
            page.fill("textarea", title)
            page.select_option("select[name=grade]", "S")
            page.click("#newtask button")
            page.wait_for_selector("dialog", state="hidden")
        page.locator("nav button").nth(1).click()
        rows = page.locator("[draggable=true]")
        rows.nth(1).drag_to(rows.first)
        page.locator("[draggable=true]").first.get_by_text("two", exact=True).wait_for()
        page.fill("#search", "one")
        assert rows.count() == 1
        page.fill("#search", "")
        mobile_order(browser, base, team["owner"], errors)
        job = post("claim", "worker", projects=["nexus-next"])
        assert job["task"]["title"] == "two"
        page.evaluate("load(true)")
        for query in (job["task"]["id"], job["run"]):
            page.fill("#search", query.upper())
            assert page.locator("#body .row code").all_text_contents() == [job["task"]["id"]]
            assert not page.get_by_role("button", name="批量放弃").count()
        page.fill("#search", "")
        post(
            "result",
            "worker",
            run=job["run"],
            lease=job["lease"],
            session="check",
            model="test-model",
            verdict="PASS",
            report="<b>report</b>",
            usage={"input": 2, "output": 4, "usd": 80},
        )
        page.reload()
        page.locator(".tag.warn").get_by_text("额度预警 80.0%", exact=True).or_(
            page.locator(".tag.warn", has_text="额度预警 80.0%")
        ).first.wait_for()
        page.locator("nav button").nth(5).click()
        page.locator("#body .row button").first.click()
        page.locator("dialog pre").first.wait_for()
        assert page.inner_text("dialog pre") == "<b>report</b>"
        next_job = post("claim", "worker", projects=["nexus-next"])
        post(
            "progress",
            "worker",
            run=next_job["run"],
            lease=next_job["lease"],
            step="execute",
        )
        page.locator(".loglines").get_by_text(
            "review · 执行阶段任务", exact=False
        ).first.wait_for(timeout=8500)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("modal.scrollWidth <= modal.clientWidth")
        page.keyboard.press("Escape")
        page.set_viewport_size({"width": 1366, "height": 844})
        page.locator("nav button").nth(4).click()
        page.get_by_text("派发设置", exact=True).first.click()
        page.select_option("#projectForm select[name=paused]", "yes")
        page.click("#projectForm button")
        page.get_by_text("已暂停", exact=True).first.wait_for()
        page.locator("nav button").last.click()
        page.get_by_text("review-model").wait_for()
        page.on("dialog", lambda d: d.accept())
        worker_card = page.locator("#body section").filter(has=page.get_by_text("worker", exact=True))
        worker_card.get_by_role("button", name="暂停派发", exact=True).click()
        worker_card.get_by_role("button", name="恢复派发", exact=True).click()
        worker_card.get_by_role("button", name="暂停派发", exact=True).wait_for()
        page.locator("nav button").nth(7).click()
        page.locator("#body button.main").click()
        page.fill("#goalform textarea", "登录页面；回归测试")
        page.click("#goalform button")
        page.get_by_text("待拆解", exact=True).wait_for()
        post(
            "result",
            "worker",
            run=next_job["run"],
            lease=next_job["lease"],
            session="audit",
            model="review-model",
            report="NOT_RUN\nTRIAGE: open=0",
            verdict="PARTIAL",
            usage={"input": 1, "output": 3, "usd": 15},
        )
        subprocess.run(
            [sys.executable, "coordinator.py", "once"],
            env=dict(
                os.environ,
                RUNLOOM_COORDINATOR_TOKEN=team["coordinator"],
                RUNLOOM_URL=base,
            ),
            check=True,
        )
        page.click("#refresh")
        page.get_by_text("批准入队", exact=True).wait_for()
        page.locator('nav [onclick="go(3)"]').click()
        page.click("#decision-goal")
        page.fill("#search", "登录页面")
        assert page.get_by_text("批准入队", exact=True).count() == 1
        assert "待办起始时间未知" in page.locator("#body").inner_text()
        page.fill("#search", "")
        page.click("#decision-proposal")
        assert page.get_by_text("核查提案", exact=True).count() >= 1
        assert not page.get_by_text("批准入队", exact=True).count()
        page.locator('nav [onclick="go(9)"]').click()
        page.get_by_text("批准入队", exact=True).click()
        page.get_by_text("项目已暂停", exact=False).first.wait_for()
        plan = post("state", "owner")["evolution"]["goals"][0]
        assert plan["status"] == "queued" and plan["progress"]["state"] == "paused"
        assert plan["progress"]["total"] == 2
        page.locator("nav button").nth(8).click()
        page.get_by_text("核查提案").first.click()
        page.check("#verified")
        page.locator("#modal .main").click()
        page.wait_for_selector("dialog", state="hidden")
        post(
            "tasks",
            "member",
            title="secondsLeft 边界测试",
            project="nexus-next",
            grade="S",
            eta=10,
        )
        page.click("#refresh")
        page.locator("nav button").nth(1).click()
        page.get_by_text("授权公开测试", exact=True).first.click()
        page.get_by_text("撤回测试授权", exact=True).first.click()
        page.get_by_text("授权公开测试", exact=True).first.wait_for()
        page.get_by_text("批量放弃", exact=True).click()
        page.locator("[name=dropItem]").last.check()
        page.get_by_text("核对清单", exact=True).click()
        page.wait_for_selector("#confirmBatch")
        assert page.locator("#confirmBatch").is_disabled()
        page.keyboard.press("Escape")
        page.locator("nav button").nth(2).click()
        page.wait_for_selector(".track .waiting")
        # All queued tasks belong to the project paused above. Its live
        # history stays visible, but only resuming can restore predictions.
        paused_label = page.get_by_text("项目已暂停，恢复后再预估", exact=True)
        paused_label.first.wait_for()
        assert paused_label.count() == len(post("queue", "owner"))
        assert page.locator(".track .future").count() == 0

        def set_gantt_pause(paused):
            page.locator("nav button").nth(4).click()
            project = page.locator("#body section").filter(has_text="nexus-next")
            project.get_by_text("派发设置", exact=True).click()
            page.select_option("#projectForm select[name=paused]", "yes" if paused else "no")
            page.click("#projectForm button")
            project.get_by_text("已暂停" if paused else "允许派发", exact=True).wait_for()
            page.locator("nav button").nth(2).click()

        set_gantt_pause(False)
        page.wait_for_selector(".track .future")
        assert paused_label.count() == 0
        # The first two queued rows are independent. Reordering must move the forecast.
        first = page.locator("[data-track]:has(.future)").first
        initial = first.get_attribute("data-track")
        rows = page.locator("[draggable=true]")
        rows.last.drag_to(rows.first)
        page.wait_for_function(
            """id=>document.querySelector('[data-track]:has(.future)').dataset.track!==id""",
            arg=initial,
        )
        assert post("queue", "owner")[0]["id"] == first.get_attribute("data-track")
        page.wait_for_selector("#links path", state="attached")
        page.get_by_text("按项目分组", exact=True).click()
        page.locator(".chartBody > button").first.click()
        page.locator(".chartBody > button").first.click()
        page.get_by_text("按队列排列", exact=True).click()
        page.get_by_text("时", exact=True).click()
        set_gantt_pause(True)
        paused_label.first.wait_for()
        assert page.locator(".track .future").count() == 0
        print("Gantt pause, resume, reorder and pause again passed")
        page.locator(".track[role=button]").first.click()
        page.wait_for_selector("dialog details[open] pre")
        assert "SHA-256" in page.locator("dialog").text_content()
        page.keyboard.press("Escape")
        page.locator("nav button").first.click()
        page.get_by_text("数据年龄", exact=False).first.wait_for()
        page.locator(".tag.danger", has_text="额度即将用尽 95.0%").wait_for()
        for width in [1366, 390]:
            page.set_viewport_size({"width": width, "height": 844})
            for i in range(10):
                if width == 390:
                    if i >= 5:
                        page.click("#moreTabs")
                        page.locator("#extraTabs button").nth(i - 5).click()
                    else:
                        page.locator("#tabs > button").nth(i).click()
                else:
                    page.locator("nav button").nth(i).click()
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                )
        fault_id = post(
            "tasks", "member", title="isolated fault", project="probe", grade="S", eta=1
        )
        page.set_viewport_size({"width": 1366, "height": 844})
        fault = post("claim", "worker", projects=["probe"])
        post(
            "result",
            "worker",
            run=fault["run"],
            lease=fault["lease"],
            session="fault",
            model="test-model",
            verdict="BLOCKED",
            report="isolated test fault",
        )
        page.click("#refresh")
        page.locator("nav button").nth(2).click()
        page.wait_for_selector(".track .blocked")
        page.wait_for_selector(".track .waiting")
        page.set_viewport_size({"width": 390, "height": 844})
        mobile_overview_return(page, base)
        mobile_missing(browser, base, team["owner"], errors, owner=True)
        mobile_missing(browser, base, team["viewer"], errors, owner=False)
        print("Missing-cost warning and read-only permission checked at 390/320 px touch viewports")
        summary = page.evaluate("""() => {
            const box = document.createElement("div");
            box.innerHTML = trialExclusions([
                {run:"abc123", bad:true, missing:["develop","review"]}
            ]);
            return box.textContent;
        }""")
        assert "其中异常 1 个" in summary and "开发、独立评审" in summary
        assert "历史实验" in page.evaluate("trialExclusions(null)")
        post(
            "issues/sync",
            "coordinator",
            repo="example/repo",
            items=[
                dict(
                    number=5,
                    title="Only display this title",
                    revision="d" * 64,
                    updated="2026-01-01T00:00:00Z",
                )
            ],
        )
        page.set_viewport_size({"width": 1366, "height": 844})
        page.click("#refresh")
        page.locator("nav button").nth(7).click()
        page.get_by_text("指定研发范围", exact=True).click()
        page.fill("#issueForm textarea", "仅测试输入")
        page.click("#issueForm button")
        page.get_by_text("已关联", exact=False).first.wait_for()
        assert post("state", "owner")["issues"][0]["goal"]
        print("Paused plan progress and GitHub intake passed")
        page.click('nav [onclick="go(7)"]')
        worker_card.get_by_role("button", name="暂停派发", exact=True).wait_for()
        subtitle = page.inner_text("#subtitle")
        assert "180 秒" in subtitle and "45 秒" not in subtitle, subtitle
        print("Agent center shows the server heartbeat timeout", subtitle)
        review_return(browser, base, team, post, errors)
        unknown_decision(browser, base, team, post, errors)
        parallel_decision(browser, base, team, post, errors)
        dependency_alerts(browser, base, team, post, errors, fault_id, fault["run"])
        exact_worker_batch(browser, base, team, post, errors)
        control_worker_batches(browser, base, team, post, errors)
        batch_binding_change(browser, base, team, post, errors)
        late_batch_preview(browser, base, team, post, errors)
        batch_receipt(browser, base, team, post, errors)
        hidden_queue_moves(browser, base, team, post, errors)
        assert not errors, errors
        print(
            "Touch reorder, quota thresholds, freshness, weak review, decision age, reduced motion and Gantt lanes passed in Chromium emulation"
        )
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as data, socket.socket() as sock:
        identities = ["owner", "member", "viewer", "worker", "coordinator", "worker:alpha", "worker:alpha ", *CONTROL_WORKERS]
        (Path(data) / "team.json").write_text(json.dumps({key: secrets.token_urlsafe(32) for key in identities}))
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app:app",
                "--fd",
                str(sock.fileno()),
                "--log-level",
                "warning",
            ],
            env=dict(
                os.environ,
                DATA=data,
                RUNLOOM_LEASE_TTL="180",
                RUNLOOM_ISSUES_REPO="example/repo",
            ),
            pass_fds=(sock.fileno(),),
        )
        try:
            for _ in range(100):
                try:
                    if httpx.get(base, trust_env=False, timeout=0.5).is_success:
                        break
                except httpx.TransportError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Isolated UI server unavailable")
            check(base, json.loads((Path(data) / "team.json").read_text()))
            print("Dashboard checks passed")
        finally:
            proc.terminate()
            proc.wait(timeout=10)
