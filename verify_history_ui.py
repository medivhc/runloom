"""Actual browser regression for the opt-in overview projection; synthetic ledger only."""

import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

import httpx
from playwright.sync_api import sync_playwright

from verify_knowledge_ui import knowledge_source_view


def seed(data):
    stamp = datetime.now(timezone.utc).isoformat()
    history = json.dumps([
        dict(phase=phase, model="fixture", at=stamp, started=stamp, verdict="PASS",
             report="synthetic", weak=False, usage=None)
        for phase in ("develop", "review", "evidence")
    ])
    with sqlite3.connect(Path(data) / "state.db") as db:
        db.executemany("insert into tasks values(?,?,?,?,?,?,?,?,?)", [
            (f"t{i:04d}", f"historical {i:04d}", "core", "S", 1,
             None, "done", stamp, f"r{i:04d}") for i in reversed(range(1000))
        ])
        db.executemany(
            "insert into runs values(?,?,?,?,?,?,?)",
            [
                (f"r{i:04d}", f"t{i:04d}", "done", "worker", None, None, history)
                for i in reversed(range(1000))
            ],
        )

        db.executemany(
            "insert into audit values(?,?,?,?)",
            [(stamp, "member", "check", f"item {i}") for i in range(125)],
        )
        db.executemany(
            "insert into sources values(?,?,?)",
            [
                (name, stamp, json.dumps({"summary": text}))
                for name, text in [
                    ("ingest/nexus-next-web", "public example"),
                    ("internal", "hidden data"),
                ]
            ],
        )
        db.execute(
            "insert into captures values('r0000',3,'evidence','PASS',?,?)",
            (stamp, hashlib.sha256(b"synthetic").hexdigest()),
        )


def mobile(browser, base, team, width):
    page = browser.new_page(viewport={"width": width, "height": 844}, has_touch=True)
    page.set_default_timeout(10000)
    errors, evidence = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on(
        "request",
        lambda req: evidence.append(req.url) if "/api/runs/" in req.url else None,
    )
    page.goto(base)
    page.fill("#auth input", team["viewer"])
    page.tap("#auth button")
    page.tap("#moreTabs")
    page.locator("#extraTabs").get_by_text("运行记录", exact=True).tap()
    page.get_by_text("下一页", exact=True).tap()
    page.locator("#body").get_by_text("historical 0979", exact=True).wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_text("上一页", exact=True).tap()
    page.locator("#body").get_by_text("historical 0999", exact=True).wait_for()
    page.fill("#search", "r0000")
    page.locator("#body").get_by_text("historical 0000", exact=True).wait_for()
    page.locator("#body .row button").tap()
    page.get_by_text("运行摘要", exact=True).wait_for()
    assert "synthetic" not in page.locator("#modal").inner_text()
    assert not errors and not evidence
    page.close()


def check(base, team, data):
    def compact(response):
        return response.url == base + "/api/state?limit=10" and response.status == 200

    def complete(response):
        return response.url == base + "/api/state" and response.status == 200

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("RUNLOOM_TEST_CHROMIUM"))
        page = browser.new_page(viewport={"width": 1366, "height": 844})
        page.set_default_timeout(12000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(base)
        page.fill("#auth input", team["owner"])
        with page.expect_response(compact) as response:
            page.click("#auth button")
        compact_initial = response.value.json()
        assert compact_initial["history_page"]["total_terminal"] == 1000
        assert len(compact_initial["tasks"]) == 10
        page.locator(".stats article").nth(3).get_by_text("1000", exact=True).wait_for()
        # Opening create-task from the overview must include an old dependency.
        with page.expect_response(complete) as response:
            page.click("#add")
        full_form = response.value.json()
        assert len(full_form["tasks"]) == 1000 and "history_page" not in full_form
        page.locator("select[name=dep] option[value=t0000]").wait_for(state="attached")
        page.select_option("select[name=dep]", "t0000")
        page.keyboard.press("Escape")
        records = base + "/api/run-history"

        def tab(name):
            page.locator("nav").get_by_role("button", name=name, exact=True).click()

        def visible(number):
            page.locator("#body").get_by_text(
                f"historical {number:04d}", exact=True
            ).wait_for()

        with page.expect_response(records) as response:
            tab("运行记录")
        initial = response.value.json()
        assert len(initial["tasks"]) == 20 and initial["run_page"]["total"] == 1000
        visible(999)
        assert page.locator("#body strong").count() == 20
        page.get_by_text("下一页", exact=True).click()
        visible(979)
        with page.expect_response(records):
            page.click("#refresh")
        visible(979)
        page.get_by_text("首页", exact=True).click()
        visible(999)
        page.fill("#search", "  HISTORICAL 0000  ")
        page.press("#search", "Enter")
        visible(0)
        assert page.locator("#body strong").count() == 1
        with page.expect_response(base + "/api/runs/r0000") as evidence:
            page.locator("#body .row button").click()
        assert evidence.value.status == 200
        page.locator("#runView details[open] pre").filter(
            has_text="synthetic"
        ).wait_for()
        assert (
            hashlib.sha256(b"synthetic").hexdigest()
            in page.locator("#runView").inner_text()
        )
        with page.expect_response(records):
            page.keyboard.press("Escape")
        with page.expect_response(complete) as response:
            page.click("#add")
        assert len(response.value.json()["tasks"]) == 1000
        page.locator("select[name=dep] option[value=t0999]").wait_for(state="attached")
        page.keyboard.press("Escape")
        audit = base + "/api/audit"
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        with page.expect_response(audit) as response:
            tab("审计日志")
        panel = response.value.json()
        assert (
            panel["events"] == full_form["events"]
            and panel["sources"] == full_form["sources"]
        )
        assert "tasks" not in panel and "runs" not in panel
        items = page.locator("#body section:last-child .row small:last-child")
        items.first.wait_for()
        assert items.all_text_contents() == [f"item {i}" for i in range(124, 24, -1)]
        assert "public example" in page.locator("#body").inner_text()
        assert "hidden data" not in page.locator("#body").inner_text()
        with sqlite3.connect(Path(data) / "state.db") as db:
            db.execute(
                "insert into audit values(?, 'owner', 'check', 'new event')",
                (datetime.now(timezone.utc).isoformat(),),
            )
        with page.expect_response(audit):
            page.click("#refresh")
        page.locator("#body").get_by_text("new event", exact=True).wait_for()
        assert items.count() == 100 and base + "/api/state" not in requests
        # Moving from audit to a full panel must still fetch all tasks.
        with page.expect_response(complete) as response:
            tab("项目中心")
        assert len(response.value.json()["tasks"]) == 1000
        page.wait_for_function("() => page === 6 && state.tasks?.length === 1000")
        # Full panels share a refresh even when the user navigates mid-request.
        pending = []
        page.route(base + "/api/state", lambda route: pending.append(route), times=1)
        with page.expect_request(base + "/api/state"):
            page.evaluate("() => { window.fullRefresh = load() }")
        tab("任务队列")
        queued = dict(
            full_form["tasks"][0],
            id="queued",
            run=None,
            title="new queued task",
            status="queued",
        )
        pending[0].fulfill(
            status=200, json=dict(full_form, tasks=[queued, *full_form["tasks"]])
        )
        page.evaluate("window.fullRefresh")
        assert page.evaluate("page === 1 && Q.some(t => t.id === 'queued')")
        with page.expect_response(compact):
            page.locator("nav").get_by_role(
                "button", name="工作总览", exact=True
            ).click()
        page.locator(".stats article").nth(3).get_by_text("1000", exact=True).wait_for()
        with page.expect_response(compact) as response:
            page.click("#refresh")
        assert len(response.value.json()["tasks"]) == 10
        # A late overview response must never replace records.
        delayed = []
        page.route("**/api/state?limit=10", lambda route: delayed.append(route))
        with page.expect_request(lambda req: req.url == base + "/api/state?limit=10"):
            page.click("#refresh")
        for _ in range(10):
            if delayed:
                break
            page.wait_for_timeout(50)
        assert len(delayed) == 1
        with page.expect_response(records):
            tab("运行记录")
        visible(999)
        with page.expect_response(compact):
            delayed[0].fulfill(status=200, json=compact_initial)
        page.unroute("**/api/state?limit=10")
        page.wait_for_timeout(100)
        assert page.evaluate("page === 4 && state.run_page.total === 1000")

        # Return an older search after a later query, then after leaving the tab.
        for leave in (False, True):
            held = []
            page.route(records, lambda route: held.append(route), times=1)
            with page.expect_request(records):
                page.fill("#search", "historical")
            page.get_by_text("正在查询运行记录…", exact=True).wait_for()
            if leave:
                with page.expect_response(audit):
                    tab("审计日志")
                page.wait_for_function("() => page === 5 && !!state.audit_page")
            else:
                page.fill("#search", "r0000")
                visible(0)
            assert len(held) == 1
            with page.expect_response(records):
                held[0].fulfill(status=200, json=initial)
            page.wait_for_timeout(100)
            if leave:
                assert page.evaluate(
                    "page === 5 && !!state.audit_page && state.events.length===100"
                )
            else:
                assert page.evaluate("state.run_page.total===1")
                visible(0)

        # An old audit refresh cannot replace the next records page.
        with page.expect_response(audit):
            page.evaluate("""() => {
                const original = window.fetch;
                const hold = new Promise(resolve => window.releaseAudit = resolve);
                window.fetch = async (...args) => {
                    window.fetch = original;
                    const response = await original(...args);
                    await hold;
                    return response;
                };
                window.auditRefresh = load();
            }""")
        page.route(
            records,
            lambda route: route.fulfill(status=409, json={"detail": "游标失效"}),
            times=1,
        )
        tab("运行记录")
        page.get_by_text("返回首页", exact=True).click()
        visible(999)
        page.evaluate("() => { releaseAudit(); return auditRefresh; }")
        assert page.evaluate("page === 4 && state.run_page.total === 1000")
        for width in (320, 390):
            mobile(browser, base, team, width)
        assert not errors, errors
        print(
            "Actual Chromium: overview 10/1000, global archived count 1000, 20/1000 records, old evidence, fresh audit 100/125, 320/390 viewer, full fallback, cursor and stale-response races passed"
        )
        knowledge_source_view(browser, base, team, data)
        page.close()
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as data, socket.socket() as sock:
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
            env=dict(os.environ, DATA=data, RUNLOOM_LEASE_TTL="180"),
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
            seed(data)
            check(base, json.loads((Path(data) / "team.json").read_text()), data)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
