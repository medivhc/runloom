"""Review case variants with the same SQLite comparison used at claim time."""

import sqlite3

import pytest

from test_access import api
from test_evolution import complete, start, submit
from test_knowledge_impact import active_knowledge, approve, propose, queue, read


def test_review_separates_replacement_from_case_variants_and_preserves_claim(api):
    post, _, _ = api
    other = start(post, "other")
    submit(post, other)
    external = post(
        "evolution/propose",
        "member",
        run=other["run"],
        n=1,
        kind="knowledge",
        summary="其他项目",
        scope="LOGIN",
    )
    approve(post, external)
    run = complete(post)["run"]
    active = {}
    for scope in ("login", "Login", "LOGIN", "log", "Log_in", "*"):
        entry = propose(post, run, "步骤 " + scope, scope)
        approve(post, entry)
        active[scope] = entry
    proposed = propose(post, run, "新登录检查", "login")
    doc = read(post, run, proposed)
    impact = doc["impact"]
    assert impact["matched"] == 0
    assert impact["prior"]["id"] == active["login"]
    assert impact["variants"] == [
        dict(scope=s, id=active[s], summary="步骤 " + s, source=run)
        for s in ("LOGIN", "Login")
    ]
    queue(post, "Login 回归")
    approve(
        post,
        proposed,
        review=doc["review"],
        reviewed_variants=impact["variants"],
        replace=active["login"],
        reviewed_replacement=impact["prior"],
    )
    assert active_knowledge(post, "core") == (
        set(active.values()) - {active["login"]}
    ) | {proposed}
    job = post("claim", "worker", projects=["core"])
    assert {k["id"] for k in job["learning"]["knowledge"]} == {
        proposed,
        active["Login"],
        active["LOGIN"],
        active["log"],
        active["*"],
    }


@pytest.mark.parametrize(
    "scope,other,title,overlaps",
    [
        ("login", "LOGIN", "Login 复验", True),
        ("计时A_%", "计时a_%", "计时A_%", True),
        ("login", "log_n", "login", False),
        ("État", "état", "État", False),
        ("*", "LOGIN", "Login", False),
        ("login", "*", "login", False),
    ],
)
def test_variants_follow_sqlite_lower_without_wildcards(
    api, scope, other, title, overlaps
):
    post, _, _ = api
    run = complete(post)["run"]
    previous = propose(post, run, "现有步骤", other)
    approve(post, previous)
    new = propose(post, run, "新步骤", scope)
    queue(post, title)
    impact = read(post, run, new)["impact"]
    assert impact["prior"] is None and impact["matched"] == 1
    assert [v["id"] for v in impact["variants"]] == ([previous] if overlaps else [])
    approve(post, new, reviewed_variants=impact["variants"])
    job = post("claim", "worker", projects=["core"])
    ids = {k["id"] for k in job["learning"]["knowledge"]}
    assert new in ids
    assert (previous in ids) == (overlaps or "*" in (scope, other))


@pytest.mark.parametrize("change", ["withdraw", "add", "edit"])
def test_case_variants_must_still_match_before_replacing_an_entry(
    api, tmp_path, change
):
    post, _, _ = api
    run = complete(post)["run"]
    original = propose(post, run, "原步骤", "login")
    approve(post, original)
    variant = propose(post, run, "同时生效的步骤", "LOGIN")
    if change != "add":
        approve(post, variant)
    new = propose(post, run, "更新步骤", "login")
    doc = read(post, run, new)
    if change == "add":
        approve(post, variant)
    elif change == "withdraw":
        post("evolution/resolve", id=variant, action="revert")
    else:
        with sqlite3.connect(tmp_path / "state.db") as db:
            db.execute(
                "update proposals set summary='内容已更新' where id=?", (variant,)
            )
    before = active_knowledge(post, "core")
    approve(
        post,
        new,
        replace=original,
        review=doc["review"],
        reviewed_variants=doc["impact"]["variants"],
        status=409,
    )
    assert active_knowledge(post, "core") == before
    fresh = read(post, run, new)
    approve(
        post,
        new,
        replace=original,
        review=fresh["review"],
        reviewed_variants=fresh["impact"]["variants"],
    )
    assert active_knowledge(post, "core") == (before - {original}) | {new}
