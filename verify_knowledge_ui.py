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
                text += "".join(f"\n用例 {i:03d} 通过" for i in range(1, 101))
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
        # Two entries with identical summaries, only one past the 90-day cutoff.
        db.execute("update proposals set updated='2000-01-01' where id='entry2'")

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
        assert "已生效" in cards.filter(has_text="r0001").inner_text()
        assert "已到期 · 待复核" in card.inner_text() and "已生效" not in card.inner_text()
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
        assert "新任务不再使用" in proof.inner_text()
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
                "run": "r0000",
                "entry": "entry2",
                "feedback": "used",
            }
            card.get_by_text("已使用", exact=True).wait_for()
            assert first.get_by_text("用到了", exact=True).count() == 1
            assert not errors and sum(method == "POST" for method, _ in requests) == 1
        page.close()
    print(
        "Knowledge sources passed: 1366/390/320px, duplicate labels, exact report, "
        "escaped text, late response, viewer revocation, GET-only inspection, explicit feedback to correct entry"
    )
    proposal_source_view(browser, base, team, data)


def proposal_source_view(browser, base, team, data):
    for role, width in (("viewer", 320), ("member", 390), ("owner", 1366)):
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
        page.evaluate("go(8)")
        first = page.locator('button[data-proposal="entry1"]')
        second = page.locator('button[data-proposal="entry2"]')
        count = page.locator(".stats section").filter(has_text="有效知识")
        assert count.locator("b").inner_text() == "1"
        current = first.locator("xpath=../..")
        overdue = second.locator("xpath=../..")
        assert "已生效" in current.inner_text() and "r0001" in current.inner_text()
        assert "已到期 · 待复核" in overdue.inner_text() and "r0002" in overdue.inner_text()
        assert "已生效" not in overdue.inner_text() and "撤回" not in overdue.inner_text()
        assert current.get_by_text("撤回", exact=True).count() == int(role == "owner")
        assert current.get_by_text("审批记录", exact=True).count() == int(role == "owner")
        if role == "owner":
            # Synthetic historical approvals have no audit decision. Never infer it from reviewer.
            current.get_by_text("审批记录", exact=True).tap()
            record = page.locator("#proposalDecision")
            record.get_by_text("无法核实原审批记录", exact=False).wait_for()
            assert "entry1" in record.inner_text() and "owner" not in record.inner_text()
            assert not record.locator("pre, #approveIdea, #rejectIdea").count()
            record.get_by_text("返回提案", exact=True).tap()
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        box = page.locator("#proposalSource")
        back = page.get_by_text("返回提案", exact=True)
        url = base + "/api/runs/r0002/proposals/entry2"
        second.tap()
        if role == "viewer":
            box.get_by_text("报告正文未授权", exact=False).wait_for()
            assert not box.locator("pre").count()
            assert not any("/api/runs/" in u for _, u in requests)
        else:
            box.locator("pre").wait_for()
            assert "第 2 份报告 · 独立评审" in box.inner_text()
            assert "核对第 2 份记录" in box.inner_text()
            assert (
                "synthetic" not in box.inner_text() and not box.locator("img").count()
            )
            assert not page.locator("#modal #verified").count()
        assert "已到期 · 待复核" in box.inner_text()
        assert page.evaluate("$('modal').scrollWidth <= $('modal').clientWidth")
        back.tap()
        assert page.evaluate("page===8 && !$('modal').open")
        second.wait_for()
        if role == "member":
            held = []
            page.route(url, lambda route: held.append(route), times=1)
            with page.expect_request(url):
                second.tap()
            back.tap()
            first.tap()
            box.locator("pre").wait_for()
            with page.expect_response(url):
                held[0].continue_()
            page.wait_for_timeout(100)
            assert (
                "核对第 1 份记录" in box.inner_text()
                and "核对第 2 份" not in box.inner_text()
            )
        if role == "owner":
            # Change the citation after rendering to another valid report.
            with sqlite3.connect(Path(data) / "state.db") as db:
                digest = hashlib.sha256(b"synthetic").hexdigest()
                db.execute(
                    "insert into captures values('r0002',3,'evidence','PASS','fixture',?)",
                    (digest,),
                )
                db.execute(
                    "update proposals set proof=? where id='entry2'",
                    ("3:evidence:" + digest,),
                )
            second.tap()
            box.get_by_text("引用已变化", exact=False).wait_for()
            assert not box.locator("pre").count()
            back.tap()
            with sqlite3.connect(Path(data) / "state.db") as db:
                db.execute("delete from captures where run='r0002' and n=3")
            second.tap()
            box.get_by_text("未找到提案引用", exact=False).wait_for()
            assert not box.locator("pre").count()
        assert not errors and all(method == "GET" for method, _ in requests), errors
        page.close()
    print(
        "Proposal sources passed: overdue display, distinct sources and active count, cited second report, back, denied viewer, late response, changed and missing citation, GET only"
    )
    pending_review_view(browser, base, team, data)


def pending_review_view(browser, base, team, data):
    """Test review races with real proposals against this temporary server."""

    def propose(run, summary):
        response = httpx.post(
            base + "/api/evolution/propose",
            json=dict(kind="task", run=run, n=2, summary=summary),
            headers={"Authorization": "Bearer " + team["member"]},
            trust_env=False,
        )
        response.raise_for_status()
        return response.json()

    first = propose("r0001", "补充第一份登录记录")
    second = propose("r0002", "补充第二份登录记录")
    url = base + f"/api/runs/r0001/proposals/{first}?review=1"
    ledger = Path(data) / "state.db"
    for width in (320, 1366):
        page = browser.new_page(
            viewport={"width": width, "height": 844}, has_touch=True
        )
        page.set_default_timeout(6500)
        errors, writes = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "request",
            lambda req: writes.append(req.url) if req.method != "GET" else None,
        )
        page.goto(base)
        page.fill("#auth input", team["owner"])
        page.tap("#auth button")
        page.wait_for_function("() => !!state?.history_page")
        page.evaluate("go(8)")
        one = page.locator(f'button[data-id="{first}"]')
        two = page.locator(f'button[data-id="{second}"]')
        box = page.locator("#proposalReview")
        modal = page.locator("#modal")
        one.wait_for()
        # A lost connection is not a negative evidence check.
        page.route(url, lambda route: route.abort("internetdisconnected"), times=1)
        one.tap()
        box.get_by_role("alert").wait_for()
        assert "检查网络" in box.inner_text()
        assert not box.get_by_role("button", name="重新读取核查资料").count()
        assert not box.locator("pre, #verified, #approveIdea, #rejectIdea, #rejectUnavailable").count()
        assert not errors and not writes
        modal.get_by_text("关闭", exact=True).tap()
        with sqlite3.connect(ledger) as db:
            original = db.execute(
                "select history from runs where id='r0001'"
            ).fetchone()[0]
            db.execute(
                "update runs set history=json_set(history,'$[1].report','wrong-text') where id='r0001'"
            )
        one.tap()
        box.get_by_role("alert").wait_for()
        assert not modal.locator("#verified, pre, #approveIdea, #rejectIdea").count()
        assert "wrong-text" not in modal.inner_text()
        reject = modal.get_by_role("button", name="拒绝此提案")
        reject.wait_for()
        page.once("dialog", lambda dialog: dialog.dismiss())
        reject.tap()
        assert not writes and modal.is_visible()
        modal.get_by_text("关闭", exact=True).tap()
        with sqlite3.connect(ledger) as db:
            db.execute("update runs set history=? where id='r0001'", (original,))

        held = []
        page.route(url, lambda route: held.append(route), times=1)
        with page.expect_request(url):
            one.tap()
        assert not modal.locator("#verified").count()
        modal.get_by_text("关闭", exact=True).tap()
        two.tap()
        box.locator("#verified").wait_for()
        with page.expect_response(url):
            held[0].continue_()
        page.wait_for_timeout(100)
        assert (
            "核对第 2 份记录" in box.inner_text()
            and "核对第 1 份" not in box.inner_text()
        )
        assert page.evaluate("$('modal').scrollWidth <= $('modal').clientWidth")
        assert not errors and not writes
        if width == 1366:
            page.check("#verified")
            with sqlite3.connect(ledger) as db:
                db.execute(
                    "update proposals set summary='替换后的任务范围' where id=?",
                    (second,),
                )
            with page.expect_response(base + "/api/evolution/resolve") as sent:
                page.tap("#approveIdea")
            assert sent.value.status == 409
            assert sent.value.request.post_data_json["review"]["id"] == second
            box.get_by_role("alert").wait_for()
            assert not modal.locator("#verified, #approveIdea, pre").count()
            with sqlite3.connect(ledger) as db:
                assert db.execute(
                    "select status,task from proposals where id=?", (second,)
                ).fetchone() == ("pending", None)
            box.get_by_text("返回并同步").tap()
            page.get_by_text("替换后的任务范围", exact=True).first.wait_for()
            assert not errors and writes == [base + "/api/evolution/resolve"]
            with sqlite3.connect(ledger) as db:
                db.execute("update runs set history='[]' where id='r0001'")
            one.tap()
            reject.wait_for()
            page.once("dialog", lambda dialog: dialog.accept())
            with page.expect_response(base + "/api/evolution/resolve") as rejected:
                reject.tap()
            assert rejected.value.status == 200
            assert rejected.value.request.post_data_json["reject_unavailable"]
            modal.wait_for(state="hidden")
            with sqlite3.connect(ledger) as db:
                assert db.execute(
                    "select status,task from proposals where id=?", (first,)
                ).fetchone() == ("rejected", None)
                db.execute("update runs set history=? where id='r0001'", (original,))
            assert not errors and writes == [base + "/api/evolution/resolve"] * 2
        page.close()
    # Resolve the remaining synthetic proposal using a fresh review so later inbox
    # exercises on this temporary ledger see their original pending count.
    with httpx.Client(
        base_url=base + "/api/",
        trust_env=False,
        headers={"Authorization": "Bearer " + team["owner"]},
    ) as client:
        doc = client.get(f"runs/r0002/proposals/{second}?review=1")
        doc.raise_for_status()
        client.post(
            "evolution/resolve",
            json={"id": second, "action": "reject", "review": doc.json()["review"]},
        ).raise_for_status()
    print(
        "Owner review passed at 320/1366px: offline actions blocked, altered text hidden, cancel/confirm unavailable rejection, late response isolated, stale approval 409, no enqueue"
    )
    knowledge_impact_view(browser, base, team, data)
    followup_view(browser, base, team, data)


def followup_view(browser, base, team, data):
    """The original proposal stays queued even after its linked task starts."""
    with httpx.Client(base_url=base + "/api/", trust_env=False) as client:
        entry = client.post(
            "evolution/propose",
            headers={"Authorization": "Bearer " + team["member"]},
            json=dict(kind="task", run="r0001", n=2, summary="核对后续执行进度"),
        ).raise_for_status().json()
        client.post(
            "evolution/resolve",
            headers={"Authorization": "Bearer " + team["owner"]},
            json=dict(id=entry, action="approve", verified=True),
        ).raise_for_status()
    page = browser.new_page(viewport={"width": 320, "height": 844}, has_touch=True)
    page.set_default_timeout(6500)
    page.goto(base)
    page.fill("#auth input", team["owner"])
    page.tap("#auth button")
    page.wait_for_function("() => !!state?.history_page")
    page.evaluate("go(8)")
    record = page.locator(f'button[data-decision="{entry}"]')
    record.wait_for()
    requests = []
    page.on("request", lambda req: requests.append((req.method, req.url)))
    record.tap()
    box = page.locator("#proposalDecision")
    box.get_by_text("等待领取", exact=True).wait_for()
    assert not box.locator("[data-followup-run]").count()
    with sqlite3.connect(Path(data) / "state.db") as db:
        task, = db.execute("select task from proposals where id=?", (entry,)).fetchone()
        assert task in box.inner_text()
        db.execute("delete from queue_order where id=?", (task,))
        db.execute("update tasks set status='running',run='follow49' where id=?", (task,))
        db.execute("insert into runs values('follow49',?,'grill','worker','test',null,'[]')", (task,))
        db.commit()
        before = list(db.iterdump())
        box.get_by_text("重新核实", exact=True).tap()
        button = box.locator("[data-followup-run]")
        button.wait_for()
        assert "执行中" in box.inner_text() and "制定规格" in box.inner_text()
        assert button.get_attribute("data-followup-run") == "follow49"
        assert page.evaluate("$('modal').scrollWidth <= $('modal').clientWidth")
        assert before == list(db.iterdump())
    button.tap()
    page.locator("#runView h4").filter(has_text="核对后续执行进度").wait_for()
    assert requests[-1] == ("GET", base + "/api/runs/follow49")
    assert all(method == "GET" for method, _ in requests)
    page.locator("#modal").get_by_text("关闭", exact=True).tap()
    record.tap()
    box.locator("[data-followup-run]").wait_for()
    with sqlite3.connect(Path(data) / "state.db") as db:
        db.execute("update tasks set status='awaiting_decision' where id=?", (task,))
        db.execute("update runs set lease=null where id='follow49'")
        db.execute("insert into decisions values('first50','follow49','核查范围','develop',null,?)", (datetime.now(timezone.utc).isoformat(),))
        db.commit()
        requests.clear()
        refresh = box.get_by_text("重新核实", exact=True)
        jump = box.locator("[data-followup-decision]")
        refresh.tap()
        jump.wait_for()
        db.execute("update decisions set choice='approve' where id='first50'")
        db.execute("insert into decisions values('next50','follow49','核查范围','done',null,?)", (datetime.now(timezone.utc).isoformat(),))
        db.commit()
        before = list(db.iterdump())
        jump.tap()
        box.get_by_text("待决策项已变化", exact=False).wait_for()
        assert not jump.count() and page.evaluate("page === 8 && !state.history_page && state.runs.length >= 1000")
        refresh.tap()
        status_url = base + f"/api/runs/r0001/proposal-status/{entry}"
        snapshot_url = status_url + "?pending=next50"

        def switched_identity(route):
            response = route.fetch()
            route.fulfill(response=response, json={**response.json(), "actor": "owner:lin"})

        page.route(snapshot_url, switched_identity, times=1)
        jump.tap()
        box.get_by_text("身份或提案内容已变化", exact=False).wait_for()
        assert page.evaluate("page === 8 && state.actor === 'owner' && !state.history_page")
        refresh.tap()
        jump.tap()
        row = page.locator(".decisionRow")
        row.wait_for()
        assert row.count() == 1 and "next50" in row.inner_text()
        assert page.evaluate("decisionFocus === 'next50' && page === 3")
        assert before == list(db.iterdump())
        assert all(method == "GET" and url in (
            status_url, snapshot_url, status_url + "?pending=first50"
        ) for method, url in requests)
        assert page.evaluate("state.decision_page.item.id === 'next50' && !state.runs")
        requests.clear()
        page.evaluate("load(true)")
        assert requests == [("GET", snapshot_url)]
        assert row.count() == 1 and "next50" in row.inner_text()
        page.route(snapshot_url, lambda route: route.abort(), times=1)
        page.evaluate("load(true)")
        assert not row.count()
        page.locator("#body").get_by_text("重试", exact=True).tap()
        row.wait_for()
        assert "next50" in row.inner_text()
        assert before == list(db.iterdump())
        db.execute("update decisions set choice='approve' where id='next50'")
        db.commit()
        page.evaluate("load(true)")
        assert not row.count() and not page.locator("#body button.main").count()
        assert "已不在待处理列表中" in page.locator("#body").inner_text()
        page.locator("#decisionBack").tap()
        page.wait_for_function("() => page===3 && !decisionFocus && !state.decision_page && !state.history_page && state.runs.length >= 1000")
        print("Pending decision passed at 320px: single GET, actor and replacement guards, refresh and full inbox return")
    page.close()
    print("Proposal follow-up passed at 320px: queued, refreshed, opened exact run, GET only")


def check_classification(modal):
    """Correct both invalid confidence choices without losing the review."""
    category = modal.locator("#knowledgeType")
    confidence = modal.locator("#confidence")
    verified = modal.locator("#verified")
    approve = modal.locator("#approveIdea")
    report = modal.locator("pre").first.inner_text()
    verified.check()
    assert approve.is_enabled()
    category.select_option("question")
    for value in ("observed", "verified"):
        confidence.select_option(value)
        assert category.input_value() == "question" and confidence.input_value() == value
        assert confidence.get_attribute("aria-invalid") == "true"
        assert "未验证假设" in modal.get_by_role("alert").inner_text()
        assert verified.is_disabled() and not verified.is_checked()
        assert approve.is_disabled() and modal.locator("#rejectIdea").is_enabled()
        assert modal.locator("pre").first.inner_text() == report
        assert modal.evaluate("el => el.scrollWidth <= el.clientWidth")
    modal.get_by_role("button", name="返回修改置信度").tap()
    assert modal.locator("#confidence:focus").count()
    confidence.select_option("hypothesized")
    assert not modal.get_by_role("alert").count()
    assert verified.is_enabled() and not verified.is_checked() and approve.is_disabled()
    verified.check()
    assert approve.is_enabled()
    category.select_option("pattern")
    assert not verified.is_checked() and approve.is_disabled()
    verified.check()
    confidence.select_option("observed")
    assert not verified.is_checked() and approve.is_disabled()


def knowledge_impact_view(browser, base, team, data):
    """Inspect queued examples and a concurrent withdrawal on the test ledger."""
    with httpx.Client(
        base_url=base + "/api/",
        trust_env=False,
        headers={"Authorization": "Bearer " + team["owner"]},
    ) as client:

        def propose(scope, summary, run="r0001", n=2):
            return (
                client.post(
                    "evolution/propose",
                    headers={"Authorization": "Bearer " + team["member"]},
                    json=dict(
                        kind="knowledge", run=run, n=n, scope=scope, summary=summary
                    ),
                )
                .raise_for_status()
                .json()
            )

        def resolve(entry, action):
            client.post(
                "evolution/resolve", json=dict(id=entry, action=action, verified=True)
            ).raise_for_status()

        old = propose("secondsLeft", "只检查倒计时归零时的结果")
        resolve(old, "approve")
        variant = propose("SECONDSLEFT", "先核对计时器起点，示例 <img> 应按文本展示")
        resolve(variant, "approve")
        summary = "同时检查起始时间非零时的倒计时"
        earlier = propose("*", summary, run="r0002")
        resolve(earlier, "approve")
        resolve(earlier, "revert")
        with sqlite3.connect(Path(data) / "state.db") as db:
            db.execute("insert into injections values('r0000',?,'wrong')", (earlier,))
        # A newer approval with the same summary has no new corrections.
        stable = propose("*", summary, run="r0000", n=3)
        document = client.get(f"runs/r0000/proposals/{stable}?review=1").raise_for_status().json()
        client.post(
            "evolution/resolve",
            json=dict(id=stable, action="approve", verified=True,
                      review=document["review"], reviewed_corrections={earlier: 1}),
        ).raise_for_status()
        resolve(stable, "revert")
        new = propose("secondsLeft", summary)
        broad = propose("*", "逐项核查测试原件")
        for keyword in ("seconds", "LEFT", "边界"):
            resolve(propose(keyword, "核对 " + keyword), "approve")
        previous = propose("*", "核对旧记录 <img>")
        resolve(previous, "approve")
        due = propose("SECONDSleft", "待复核的旧计时规则")
        resolve(due, "approve")
        ledger = Path(data) / "state.db"
        with sqlite3.connect(ledger) as db:
            db.execute("update proposals set updated='2000-01-01' where id=?", (due,))
        titles = [
            "SECONDSLEFT 边界复测 <img>",
            "secondsLeft 起始值",
            "secondsLeft 超时",
            "secondsLeft 闰日",
            "登录回归",
        ]
        for title in titles + ["secondsLeft 外部项目"]:
            client.post(
                "tasks",
                json=dict(
                    title=title,
                    project="core" if title in titles else "other",
                    grade="S",
                    eta=5,
                ),
            ).raise_for_status()

        for width in (320, 390, 1366):
            page = browser.new_page(
                viewport={"width": width, "height": 844}, has_touch=True
            )
            page.set_default_timeout(6500)
            errors, writes = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "request",
                lambda req: writes.append(req.url) if req.method != "GET" else None,
            )
            page.goto(base)
            page.fill("#auth input", team["owner"])
            page.tap("#auth button")
            page.wait_for_function("() => !!state?.history_page")
            page.evaluate("go(8)")
            modal = page.locator("#modal")
            panel = modal.locator(".knowledgeImpact")
            page.locator(f'button[data-id="{broad}"]').tap()
            panel.wait_for()
            assert not panel.locator(".knowledgeVariants").count()
            # The 390px scenario approves another entry before the desktop view.
            if width == 1366:
                assert not panel.get_by_role("status").count()
            else:
                assert "1 条知识已超过 90 天" in panel.get_by_role("status").inner_text()
            check_classification(modal)
            with sqlite3.connect(ledger) as db:
                expected = "stale" if width == 1366 else "active"
                assert db.execute(
                    "select status from proposals where id=?", (due,)
                ).fetchone() == (expected,)
            assert "整个项目" in panel.inner_text() and "并存" in panel.inner_text()
            assert "匹配 5 项" in panel.inner_text() and old not in panel.inner_text()
            preview = panel.locator(".queuePreview")
            assert "前 3 项中预计注入 2 项" in preview.inner_text()
            assert "预计不注入" in preview.locator("li").first.inner_text()
            assert "5 个名额" in preview.locator("li").first.inner_text()
            for index in (1, 2):
                example = preview.locator("li").nth(index).inner_text()
                assert "预计注入" in example and "仍然生效" in example
                assert previous in example and "核对旧记录 <img>" in example
            assert not preview.locator("img").count()
            assert page.evaluate("$('modal').scrollWidth <= $('modal').clientWidth")
            assert not writes and not errors
            modal.get_by_text("关闭", exact=True).tap()
            page.locator(f'button[data-id="{new}"]').tap()
            panel.wait_for()
            assert all(
                s in panel.inner_text()
                for s in (
                    "core",
                    "标题包含「secondsLeft」",
                    "只检查倒计时归零时的结果",
                    old,
                    "r0001",
                    "匹配 4 项",
                    "最多 5 条",
                )
            )
            check_classification(modal)
            assert modal.locator(".previousApproval").count() == 2
            history = modal.locator(".previousApproval").filter(has_text="r0002")
            assert "范围不同" in history.inner_text() and "r0002" in history.inner_text()
            usage = history.locator(".previousUsage")
            assert "曾被反馈有误" in usage.inner_text() and "有误 1" in usage.inner_text()
            assert "反馈使用 0" in usage.inner_text() and "已归档 1 次" in usage.inner_text()
            assert "核对第 2 份记录" not in modal.inner_text()
            page.select_option("#knowledgeType", "procedure")
            page.select_option("#confidence", "verified")
            page.check("#verified")
            compare_url = base + f"/api/runs/r0001/proposals/{new}?review=1&compare={earlier}"
            button = history.locator("button[aria-expanded]")
            back = history.get_by_role("button", name="返回本次核查")
            if width == 390:
                held = []
                page.route(compare_url, lambda route: held.append(route), times=1)
                with page.expect_request(compare_url):
                    button.tap()
                back.tap()
                with page.expect_response(compare_url):
                    held[0].continue_()
                assert history.locator(".previousReport").is_hidden()
                assert page.locator("#verified:focus").count()
                assert page.locator("#approveIdea").is_disabled()
            with page.expect_response(compare_url) as fetched:
                button.tap()
            assert fetched.value.request.method == "GET" and fetched.value.status == 200
            history.locator("pre").wait_for()
            assert "核对第 2 份记录" in history.inner_text() and not history.locator("img").count()
            assert "核对第 1 份记录" in modal.inner_text()
            assert "曾被反馈有误" in usage.inner_text()
            assert page.locator("#approveIdea").is_disabled() and not page.is_checked("#verified")
            assert page.evaluate("$('modal').scrollWidth <= $('modal').clientWidth")
            modal.evaluate("el => el.scrollTop = el.scrollHeight")
            visible = """el => {
                const rect = el.getBoundingClientRect();
                const dialog = el.closest('dialog').getBoundingClientRect();
                return rect.top >= dialog.top && rect.bottom <= dialog.bottom;
            }"""
            assert not button.evaluate(visible)
            if width == 320:
                page.select_option("#knowledgeType", "question")
                assert page.locator("#confidence[aria-invalid=true]").count()
                page.select_option("#knowledgeType", "procedure")
                assert page.locator("#verified").is_disabled()
                assert page.locator("#approveIdea").is_disabled()
                modal.evaluate("el => el.scrollTop = el.scrollHeight")
            assert back.count() == 1 and back.evaluate(visible)
            if width == 1366:
                back.press("Enter")
            else:
                back.tap()
            assert button.get_attribute("aria-expanded") == "false"
            assert not history.locator("pre").count() and not back.count()
            assert page.locator("#verified:focus").evaluate(visible)
            assert not page.is_checked("#verified") and page.locator("#approveIdea").is_disabled()
            assert page.input_value("#knowledgeType") == "procedure"
            assert page.input_value("#confidence") == "verified"
            page.check("#verified")
            assert page.locator("#approveIdea").is_enabled()
            page.uncheck("#verified")
            assert page.locator("#approveIdea").is_disabled()
            assert not writes and not errors
            warning = panel.locator(".knowledgeVariants")
            assert (
                warning.locator("summary").inner_text() == "还有 1 条知识匹配相同标题"
            )
            assert all(
                part in warning.inner_text()
                for part in (
                    "SECONDSLEFT",
                    "先核对计时器起点",
                    "<img>",
                    variant,
                    "r0001",
                )
            )
            assert old not in warning.inner_text()
            assert page.evaluate("$('modal').scrollWidth <= $('modal').clientWidth")
            panel.locator("summary").filter(has_text="当前队列").tap()
            assert panel.locator("li").count() == 3
            assert panel.locator(".queuePreview .ok").count() == 3
            assert not panel.locator(".selectionChange").count()
            assert all(
                title in panel.locator("li").nth(i).inner_text()
                for i, title in enumerate(titles[:3])
            )
            assert not panel.locator("img").count()
            assert page.evaluate("$('modal').scrollWidth <= $('modal').clientWidth")
            assert not errors and not writes
            url = base + "/api/evolution/resolve"
            if width == 320:
                # A lost submission has no known result. Never offer the conflict retry.
                page.route(url, lambda route: route.abort("internetdisconnected"), times=1)
                page.check("#verified")
                page.tap("#approveIdea")
                modal.get_by_role("alert").wait_for()
                assert "未收到提交结果" in modal.inner_text()
                status_url = base + f"/api/runs/r0001/proposal-status/{new}"
                lookup = modal.get_by_role("button", name="核实提案状态")
                page.route(status_url, lambda route: route.abort("internetdisconnected"), times=1)
                lookup.tap()
                modal.get_by_text("暂时无法核实", exact=False).wait_for()
                with page.expect_response(status_url) as result:
                    lookup.tap()
                assert result.value.request.method == "GET" and result.value.status == 200
                modal.get_by_text("当前仍待审核", exact=False).wait_for()
                assert page.evaluate("$('modal').scrollWidth <= $('modal').clientWidth")
                assert not modal.get_by_role("button", name="重新读取核查资料").count()
                assert not modal.locator("#approveIdea, #rejectIdea, #verified").count()
                assert writes == [url] and not errors
            if width == 390:
                page.check("#verified")
                parallel = [
                    propose("SecondsLeft", "检查超时后计时器是否复位"),
                    propose("Secondsleft", "检查起始值"),
                    propose("secondsleft", "检查刷新时计时状态"),
                ]
                for entry in parallel:
                    resolve(entry, "approve")
                with page.expect_response(url) as conflict:
                    page.tap("#approveIdea")
                assert conflict.value.status == 409
                sent_variants = conflict.value.request.post_data_json[
                    "reviewed_variants"
                ]
                assert [v["id"] for v in sent_variants] == [variant]
                assert "大小写" in modal.get_by_role("alert").inner_text()
                assert not modal.locator("#approveIdea").count()
                modal.get_by_text("返回并同步").tap()
                page.locator(f'button[data-id="{new}"]').tap()
                warning.wait_for()
                assert "还有 4 条" in warning.inner_text()
                assert not warning.evaluate("(el) => el.open")
                warning.locator("summary").tap()
                assert all(
                    entry in warning.inner_text() for entry in [variant, *parallel]
                )
                assert old in panel.inner_text() and not page.is_checked("#verified")
                assert writes == [url] and not errors
                for entry in parallel:
                    resolve(entry, "revert")
            if width == 1366:
                page.check("#verified")
                resolve(old, "revert")
                with page.expect_response(url) as sent:
                    page.tap("#approveIdea")
                assert sent.value.status == 409
                payload = sent.value.request.post_data_json
                assert (
                    payload["reviewed_replacement"]["id"] == payload["replace"] == old
                )
                modal.get_by_role("alert").wait_for()
                assert not modal.locator("#approveIdea").count()
                assert writes == [url] and not errors
                modal.get_by_text("返回并同步").tap()
                page.locator(f'button[data-id="{new}"]').tap()
                panel.wait_for()
                assert (
                    "没有需要替代" in panel.inner_text()
                    and old not in panel.inner_text()
                )
                assert not page.is_checked("#verified")
                page.select_option("#knowledgeType", "question")
                page.select_option("#confidence", "hypothesized")
                page.check("#verified")
                with sqlite3.connect(ledger) as db:
                    db.execute("insert into injections values('r0003',?,'wrong')", (earlier,))
                    db.commit()
                    before = list(db.iterdump())
                    # Lose the automatic refresh and one explicit retry after the 409.
                    refresh = base + f"/api/runs/r0001/proposals/{new}?review=1"
                    page.route(refresh, lambda route: route.abort("internetdisconnected"), times=2)
                    with page.expect_response(url) as stale:
                        page.tap("#approveIdea")
                    assert stale.value.status == 409
                    assert stale.value.request.post_data_json["reviewed_corrections"] == {earlier: 1, stable: 0}
                    retry = modal.get_by_role("button", name="重新读取核查资料")
                    modal.get_by_role("alert").wait_for()
                    assert retry.count() == 1 and "本次未批准" in modal.inner_text()
                    assert not modal.locator("#approveIdea, #rejectIdea, #verified, pre").count()
                    with page.expect_event("requestfailed", predicate=lambda req: req.url == refresh) as failed:
                        retry.tap()
                    assert failed.value.method == "GET"
                    retry.wait_for()
                    assert retry.evaluate("el => el === document.activeElement")
                    assert writes == [url, url] and before == list(db.iterdump())
                    with page.expect_response(refresh) as restored:
                        retry.press("Enter")
                    assert restored.value.request.method == "GET" and restored.value.status == 200
                    print("Knowledge conflict recovered over GET after two failed reads. No automatic approval.")
                    modal.locator("#correctionNotice").wait_for()
                    assert "从 1 次变为 2 次" in modal.locator("#correctionNotice").inner_text()
                    jump = modal.locator(".correctionLinks button")
                    assert jump.count() == 1 and "r0002" in jump.inner_text()
                    assert "1 → 2" in jump.inner_text()
                    jump.press("Enter")
                    assert button.evaluate("el => el === document.activeElement")
                    assert button.get_attribute("aria-expanded") == "false"
                    assert not history.locator("pre").count()
                    assert "有误 2" in usage.inner_text() and before == list(db.iterdump())
                assert page.input_value("#knowledgeType") == "question"
                assert page.input_value("#confidence") == "hypothesized"
                assert not page.is_checked("#verified") and page.locator("#approveIdea").is_disabled()
                assert writes == [url, url] and not errors

                # Simulate a change to the bounded history while the owner reviews it.
                # The previous jump must disappear, even when the same source returns later.
                notice = modal.locator("#correctionNotice")
                with sqlite3.connect(ledger) as db:
                    db.execute("update knowledge_reviews set entry='hidden' where entry=?", (earlier,))
                page.check("#verified")
                with page.expect_response(url) as removed:
                    page.tap("#approveIdea")
                assert removed.value.status == 409
                notice.filter(has_text="移出 1 条").wait_for()
                assert not history.count() and not jump.count()
                assert not page.is_checked("#verified") and page.locator("#approveIdea").is_disabled()

                with sqlite3.connect(ledger) as db:
                    db.execute("update knowledge_reviews set entry=? where entry='hidden'", (earlier,))
                page.check("#verified")
                with page.expect_response(url) as added:
                    page.tap("#approveIdea")
                assert added.value.status == 409
                assert added.value.request.post_data_json["reviewed_corrections"] == {stable: 0}
                notice.filter(has_text="新列入 1 条").wait_for()
                assert jump.count() == 1 and "r0002" in jump.inner_text()
                assert "新列入对照 · 有误 2 次" in jump.inner_text() and "→" not in jump.inner_text()
                assert not page.is_checked("#verified") and page.locator("#approveIdea").is_disabled()
                assert writes == [url] * 4 and not errors
                page.check("#verified")
                with page.expect_response(url) as fresh:
                    page.tap("#approveIdea")
                assert fresh.value.status == 200
                assert fresh.value.request.post_data_json["reviewed_corrections"] == {earlier: 2, stable: 0}
                assert fresh.value.request.post_data_json["category"] == "question"
                assert fresh.value.request.post_data_json["confidence"] == "hypothesized"
                assert (
                    fresh.value.request.post_data_json["reviewed_replacement"] is None
                )
                assert (
                    fresh.value.request.post_data_json["reviewed_variants"][0]["id"]
                    == variant
                )
                modal.wait_for(state="hidden")
                assert writes == [url] * 5 and not errors
                with sqlite3.connect(ledger) as db:
                    assert db.execute(
                        "select count(*) from audit where event='改进提案 · stale' and detail=?",
                        (due,),
                    ).fetchone() == (1,)

                # Let the rejection commit, then lose only its response.
                def drop_reply(route):
                    assert route.fetch().status == 200
                    route.abort("failed")

                page.locator(f'button[data-id="{broad}"]').tap()
                page.route(url, drop_reply, times=1)
                page.once("dialog", lambda dialog: dialog.accept())
                page.tap("#rejectIdea")
                lookup = modal.get_by_role("button", name="核实提案状态")
                lookup.wait_for()
                with sqlite3.connect(ledger) as db:
                    before = list(db.iterdump())
                    lookup.press("Enter")
                    status = modal.get_by_role("status").filter(has_text="已拒绝")
                    status.wait_for()
                    assert "原审批结果　拒绝" in status.inner_text() and "owner" in status.inner_text()
                    assert before == list(db.iterdump())
                assert not modal.locator("#approveIdea, #rejectIdea, #verified, pre").count()
                assert writes == [url] * 6 and not errors
                print("Status lookup after lost rejection reply: rejected, no duplicate writes.")
            page.close()
    print(
        "Knowledge review passed at 320/390/1366px: inline classification with and without history, fresh confirmation, approved hypothesis, read-only comparison, 100-line report return via touch and Enter, visible focus, late response, confirmation reset, expiry notice, stale only on approval, selected 2 of first 3, displaced entry escaped, exact replacement, scope, queue order, escaping, read-only preview, new case variants 409, four variants after sync, withdrawn replacement 409, late correction 409 and jump to changed source only, removed and returning history 409, fresh approval 200"
    )
