"""Actual browser regression for the opt-in overview projection; synthetic ledger only."""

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
             None, "done", stamp, f"r{i:04d}") for i in range(1000)
        ])
        db.executemany("insert into runs values(?,?,?,?,?,?,?)", [
            (f"r{i:04d}", f"t{i:04d}", "done", "worker", None, None, history)
            for i in range(1000)
        ])


def check(base, team):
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
        page.locator('select[name=dep] option[value=t0000]').wait_for(state="attached")
        page.select_option("select[name=dep]", "t0000")
        page.keyboard.press("Escape")
        # Legacy history views still fetch the complete view explicitly instead
        # of rendering only 10 rows as if it were the complete history.
        with page.expect_response(complete) as response:
            page.locator("nav").get_by_role("button", name="运行记录", exact=True).click()
        assert len(response.value.json()["tasks"]) == 1000
        page.locator("#body").get_by_text("historical 0000", exact=True).wait_for()
        with page.expect_response(compact):
            page.locator("nav").get_by_role("button", name="工作总览", exact=True).click()
        page.locator(".stats article").nth(3).get_by_text("1000", exact=True).wait_for()
        with page.expect_response(compact) as response:
            page.click("#refresh")
        assert len(response.value.json()["tasks"]) == 10
        # Hold an older compact refresh while navigating to a full-history
        # panel, then deliver it late. It must not overwrite the full state.
        delayed = []
        page.route("**/api/state?limit=10", lambda route: delayed.append(route))
        with page.expect_request(lambda req: req.url == base + "/api/state?limit=10"):
            page.click("#refresh")
        for _ in range(10):
            if delayed:
                break
            page.wait_for_timeout(50)
        assert len(delayed) == 1
        with page.expect_response(complete):
            page.locator("nav").get_by_role("button", name="运行记录", exact=True).click()
        page.locator("#body").get_by_text("historical 0000", exact=True).wait_for()
        with page.expect_response(compact):
            delayed[0].fulfill(status=200, json=compact_initial)
        page.wait_for_timeout(100)
        assert page.evaluate("page === 4 && !state.history_page")
        assert page.locator("#body").get_by_text("historical 0000", exact=True).is_visible()
        assert not errors, errors
        print("Actual Chromium: overview 10/1000, global archived count 1000, legacy full history, old dependency and stale-response race checked")
        page.close()
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as data, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--fd",
             str(sock.fileno()), "--log-level", "warning"],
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
            check(base, json.loads((Path(data) / "team.json").read_text()))
        finally:
            proc.terminate()
            proc.wait(timeout=10)
