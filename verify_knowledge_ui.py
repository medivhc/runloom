"""Browser exercise on verify_history_ui's temporary, synthetic archive only."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

import httpx


def knowledge_source_view(browser, base, team, data):
    # Simulate historical duplicates. Normal proposal creation deduplicates
    # active summaries, so this ambiguous case is seeded only in the fixture.
    stamp = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(Path(data) / "state.db") as db:
        db.execute("insert into learning values('r0000','core',0,null,?)", (stamp,))
        for index in (1, 2):
            source, entry = f"r000{index}", f"entry{index}"
            history = json.loads(
                db.execute("select history from runs where id=?", (source,)).fetchone()[
                    0
                ]
            )
            text = (
                f"核对第 {index} 份记录，确认超时后登录页恢复，<img> 标签按文本展示。"
            )
            if index == 2:
                db.execute(
                    "update tasks set title='登录超时回归' where run=?", (source,)
                )
            history[1]["report"] = text
            db.execute(
                "update runs set history=? where id=?", (json.dumps(history), source)
            )
            digest = hashlib.sha256(text.encode()).hexdigest()
            db.execute(
                "insert into captures values(?,2,'review','PASS',?,?)",
                (source, stamp, digest),
            )
            db.execute(
                "insert into proposals values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    entry,
                    "knowledge",
                    "core",
                    "对照执行记录",
                    "*",
                    source,
                    "2:review:" + digest,
                    "member",
                    "active",
                    stamp,
                    stamp,
                    None,
                    None,
                    "已核查",
                    None,
                ),
            )
            db.execute(
                "insert into knowledge_reviews values(?,?,?,?,?,null)",
                (
                    entry,
                    "procedure" if index == 2 else "fact",
                    "verified" if index == 2 else "observed",
                    "owner",
                    stamp,
                ),
            )
            db.execute("insert into injections values('r0000',?,null)", (entry,))

    def grant(allow):
        httpx.post(
            base + "/api/viewer-access",
            json={"allow": allow},
            trust_env=False,
            headers={"Authorization": "Bearer " + team["owner"]},
        ).raise_for_status()

    for role, width in (("owner", 1366), ("member", 390), ("viewer", 320)):
        if role == "viewer":
            grant(True)
        page = browser.new_page(
            viewport={"width": width, "height": 844}, has_touch=True
        )
        page.set_default_timeout(6000)
        errors, requests = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda req: requests.append((req.method, req.url)))
        page.goto(base)
        page.fill("#auth input", team[role])
        page.tap("#auth button")
        page.wait_for_function("() => !!state?.history_page")
        page.evaluate("details('r0000')")
        modal = page.locator("#modal")
        modal.get_by_text("historical 0000", exact=True).wait_for()
        assert modal.inner_text().count("对照执行记录") == 2
        assert not any("/knowledge/" in url for _, url in requests)
        cards = modal.locator(".knowledgeEntry")
        assert cards.count() == 2, "Two injected summaries have no traceable sources"
        card = cards.filter(has_text="r0002")
        assert "操作步骤" in card.inner_text() and "已验证" in card.inner_text()
        assert "已观察" in cards.filter(has_text="r0001").inner_text()
        assert modal.get_by_text("用到了", exact=True).count() == (
            0 if role == "viewer" else 2
        )
        button = card.get_by_role("button", name="查看来源证据")
        proof = card.locator(".knowledgeProof")
        url = base + "/api/runs/r0000/knowledge/entry2"
        with page.expect_response(url) as event:
            button.tap()
        assert event.value.status == 200
        proof.locator("pre").wait_for()
        assert "核对第 2 份记录" in proof.inner_text() and "<img>" in proof.inner_text()
        assert (
            "核对第 1 份" not in modal.inner_text() and not proof.locator("img").count()
        )
        assert "独立评审" in proof.inner_text() and "登录超时回归" in proof.inner_text()
        assert page.evaluate(
            "liveId==='r0000' && $('modal').scrollWidth <= $('modal').clientWidth"
        )
        card.get_by_role("button", name="收起来源证据").tap()
        assert not proof.inner_text() and not proof.is_visible()
        if role == "viewer":
            grant(False)
            with page.expect_response(url) as event:
                button.tap()
            assert event.value.status == 403
            proof.get_by_text("无法读取来源证据", exact=False).wait_for()
            assert "核对第 2 份" not in modal.inner_text()
        if role == "member":
            held = []
            page.route(url, lambda route: held.append(route), times=1)
            with page.expect_request(url):
                button.tap()
            card.get_by_role("button", name="收起来源证据").tap()
            first = cards.filter(has_text="r0001")
            first.get_by_role("button", name="查看来源证据").tap()
            first.locator("pre").wait_for()
            with page.expect_response(url):
                held[0].continue_()
            page.wait_for_timeout(100)
            assert (
                "核对第 1 份" in modal.inner_text()
                and "核对第 2 份" not in modal.inner_text()
            )
        assert page.evaluate("liveId==='r0000' && $('modal').open")
        assert not errors and all(method == "GET" for method, _ in requests), errors
        if role == "member":
            with page.expect_response(base + "/api/evolution/feedback") as submitted:
                card.get_by_text("用到了", exact=True).tap()
            assert submitted.value.request.post_data_json == {
                "run": "r0000", "entry": "entry2", "feedback": "used"
            }
            card.get_by_text("已使用", exact=True).wait_for()
            assert first.get_by_text("用到了", exact=True).count() == 1
            assert not errors and sum(method == "POST" for method, _ in requests) == 1
        page.close()
    print(
        "Knowledge sources passed: 1366/390/320px, duplicate labels, exact report, "
        "escaped text, late response, viewer revocation, GET-only inspection, explicit feedback to correct entry"
    )
