"""Approval-time scope previews use an isolated ledger and actual matching rules."""

import sqlite3

import pytest

from test_access import api
from test_evolution import complete, start


def propose(post, run, text, scope):
    return post(
        "evolution/propose",
        "member",
        run=run,
        n=3,
        kind="knowledge",
        summary=text,
        scope=scope,
    )


def read(post, run, entry):
    return post(f"runs/{run}/proposals/{entry}?review=1", method="GET")


def approve(post, entry, **kwargs):
    return post(
        "evolution/resolve", id=entry, action="approve", verified=True, **kwargs
    )


def test_legacy_empty_replacement_only_works_without_a_prior_entry(api):
    post, _, _ = api
    run = complete(post)["run"]
    prior = propose(post, run, "旧步骤", "login")
    approve(post, prior, replace="")
    new = propose(post, run, "新步骤", "login")
    approve(post, new, replace="", status=409)
    assert active_knowledge(post, "core") == {prior}


def test_withdrawn_replacement_requires_a_fresh_review(api):
    post, _, _ = api
    run = complete(post)["run"]
    prior = propose(post, run, "旧步骤", "login")
    approve(post, prior)
    new = propose(post, run, "新步骤", "login")
    doc = read(post, run, new)
    post("evolution/resolve", action="revert", id=prior)
    approve(post, new, review=doc["review"], replace=prior, status=409)
    fresh = read(post, run, new)
    assert fresh["impact"]["prior"] is None
    approve(post, new, review=fresh["review"], reviewed_replacement=None)


def queue(post, title, project="core"):
    return post("tasks", project=project, title=title, grade="S", eta=5)


def test_queue_preview_and_claim_agree_on_project_title_and_order(api):
    post, _, _ = api
    run = complete(post)["run"]
    special = propose(post, run, "先验证非零时间", "secondsLeft")
    broad = propose(post, run, "核查执行环境", "*")
    assert read(post, run, special)["impact"] == dict(
        matched=0, sample=[], prior=None, variants=[]
    )
    queue(post, "SECONDSLEFT 外部项目", "other")
    ids = [
        queue(post, title)
        for title in (
            "SECONDSLEFT 1",
            "secondsLeft 2",
            "secondsleft 3",
            "secondsLeft 4",
        )
    ]
    queue(post, "核查登录")
    preview = read(post, run, special)
    impact = preview["impact"]
    assert impact["matched"] == 4
    assert [t["id"] for t in impact["sample"]] == ids[:3]
    assert read(post, run, broad)["impact"]["matched"] == 5
    approve(post, broad)
    # Changing the queue does not silently change the scope and is not a decision.
    queue(post, "secondsLeft 5")
    approve(post, special, review=preview["review"], reviewed_replacement=None)
    job = post("claim", "worker", projects=["core"])
    assert job["task"]["id"] == ids[0]
    assert {k["id"] for k in job["learning"]["knowledge"]} == {special, broad}
    assert active_knowledge(post, "core") == {broad, special}


def active_knowledge(post, project):
    return {
        p["id"]
        for p in post("state")["evolution"]["proposals"]
        if p["status"] == "active" and p["project"] == project
    }


def test_replacement_is_specific_and_unrelated_entries_survive(api, tmp_path):
    post, _, _ = api
    run = complete(post)["run"]
    old = propose(post, run, "旧步骤", "login")
    common = propose(post, run, "通用步骤", "*")
    approve(post, old)
    approve(post, common)
    broad = propose(post, run, "第二条通用步骤", "*")
    assert read(post, run, broad)["impact"]["prior"] is None
    approve(post, broad)
    new = propose(post, run, "新步骤", "login")
    doc = read(post, run, new)
    prior = doc["impact"]["prior"]
    assert prior == dict(id=old, source=run, summary="旧步骤")
    approve(
        post,
        new,
        review=doc["review"],
        replace=common,
        reviewed_replacement=prior,
        status=409,
    )
    assert active_knowledge(post, "core") == {old, common, broad}
    approve(post, new, review=doc["review"], replace=old, reviewed_replacement=prior)
    assert active_knowledge(post, "core") == {new, common, broad}
    with sqlite3.connect(tmp_path / "state.db") as db:
        assert db.execute(
            "select supersedes from knowledge_reviews where entry=?", (new,)
        ).fetchone() == (old,)


@pytest.mark.parametrize("change", ["scope", "summary", "other"])
def test_review_does_not_follow_a_changed_scope_or_replacement(api, tmp_path, change):
    post, _, _ = api
    run = complete(post)["run"]
    old = propose(post, run, "原步骤", "login")
    approve(post, old)
    new = propose(post, run, "修订步骤", "login")
    doc = read(post, run, new)
    if change == "other":
        other = propose(post, run, "并发替代", "login")
        approve(post, other, replace=old)
    else:
        with sqlite3.connect(tmp_path / "state.db") as db:
            if change == "scope":
                db.execute("update proposals set scope='*' where id=?", (new,))
            else:
                db.execute(
                    "update proposals set summary='旧步骤有修改' where id=?", (old,)
                )
    approve(
        post,
        new,
        review=doc["review"],
        replace=old,
        reviewed_replacement=doc["impact"]["prior"],
        status=409,
    )
    assert active_knowledge(post, "core") == {other if change == "other" else old}
    assert read(post, run, new)["review"]["id"] == new


def test_keyword_preview_counts_matching_titles_even_at_injection_limit(api):
    post, _, _ = api
    run = complete(post)["run"]
    specific = [propose(post, run, "核对标题 " + word, word) for word in "abcde"]
    for entry in specific:
        approve(post, entry)
    broad = propose(post, run, "通用知识", "*")
    queue(post, "ABCDE")
    assert read(post, run, broad)["impact"]["matched"] == 1
    approve(post, broad)
    job = post("claim", "worker", projects=["core"])
    assert {k["id"] for k in job["learning"]["knowledge"]} == set(specific)


def test_requeued_run_keeps_its_original_binding(api, tmp_path):
    post, _, _ = api
    run = complete(post)["run"]
    entry = propose(post, run, "检查边界", "secondsLeft")
    job = start(post, "core", "secondsLeft retry")
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update lease_clock set renewed=0 where run=?", (job["run"],))
    assert post("queue")[0]["run"] == job["run"]
    assert read(post, run, entry)["impact"]["matched"] == 0
    approve(post, entry)
    retry = post("claim", "worker", projects=["core"])
    assert retry["run"] == job["run"]
    assert retry["learning"]["knowledge"] == job["learning"]["knowledge"] == []
