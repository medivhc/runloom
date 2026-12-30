"""Compare the owner's predictions to actual first claims on disposable ledgers."""

import sqlite3

import pytest

from test_access import api
from test_evolution import complete
from test_knowledge_impact import approve, propose, queue, read


def seed(post, run, scopes):
    entries = []
    for i, scope in enumerate(scopes):
        entry = propose(post, run, f"步骤 {i} · {scope}", scope)
        approve(post, entry)
        entries.append(entry)
    return entries


def claim_ids(post):
    job = post("claim", "worker", projects=["core"])
    return {item["id"] for item in job["learning"]["knowledge"]}


@pytest.mark.parametrize("count", [4, 5, 6])
def test_project_knowledge_preview_matches_real_claim_at_capacity(api, count):
    post, _, _ = api
    run = complete(post)["run"]
    keys = seed(post, run, "abcdef"[:count])
    new = propose(post, run, "跨功能验证", "*")
    queue(post, "ABCDEF")
    sample = read(post, run, new)["impact"]["sample"][0]
    assert sample["selected"] is (count < 5)
    assert sample["displaced"] is None
    approve(post, new)
    expected = set(keys[-5:])
    if count < 5:
        expected.add(new)
    assert claim_ids(post) == expected


@pytest.mark.parametrize("scope", ["*", "F", "a"])
def test_previews_which_active_entry_loses_a_slot_without_revoking_it(api, scope):
    post, _, _ = api
    run = complete(post)["run"]
    keys = seed(post, run, "abcd*")
    new = propose(post, run, "新增验证", scope)
    queue(post, "ABCDEF")
    info = read(post, run, new)["impact"]
    sample = info["sample"][0]
    assert sample["selected"] is True
    if scope == "a":
        # Exact replacement is already called out separately.
        assert sample["displaced"] is None and info["prior"]["id"] == keys[0]
        approve(post, new, replace=keys[0])
        expected = set(keys[1:])
    else:
        assert sample["displaced"] == {"id": keys[-1], "summary": "步骤 4 · *"}
        approve(post, new)
        expected = set(keys[:-1])
        assert keys[-1] in {
            p["id"] for p in post("state")["evolution"]["proposals"]
            if p["status"] == "active"
        }
    assert claim_ids(post) == expected | {new}


def test_new_keyword_can_displace_oldest_keyword_when_six_match(api):
    post, _, _ = api
    run = complete(post)["run"]
    keys = seed(post, run, "abcde")
    new = propose(post, run, "新增关键词", "F")
    queue(post, "abcdef")
    sample = read(post, run, new)["impact"]["sample"][0]
    assert sample["selected"] and sample["displaced"]["id"] == keys[0]
    approve(post, new)
    assert claim_ids(post) == set(keys[1:]) | {new}


def test_expiry_preview_is_read_only_and_claim_expires_due_entry(api, tmp_path):
    post, _, _ = api
    run = complete(post)["run"]
    keys = seed(post, run, "abcde")
    new = propose(post, run, "跨功能验证", "*")
    queue(post, "ABCDE")
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update proposals set updated='2000-01-01' where id=?", (keys[0],))
        db.commit()
        before = list(db.iterdump())
        sample = read(post, run, new)["impact"]["sample"][0]
        assert before == list(db.iterdump())
    assert sample["selected"] and sample["displaced"] is None
    approve(post, new)
    assert claim_ids(post) == set(keys[1:]) | {new}


def test_each_preview_uses_its_title_and_refreshes_after_withdrawal(api):
    post, _, _ = api
    run = complete(post)["run"]
    keys = seed(post, run, "abcde")
    new = propose(post, run, "跨功能验证", "*")
    queue(post, "abcde", "other")
    for title in ("ABCDe", "abcd", "e", "abcde"):
        queue(post, title)
    info = read(post, run, new)["impact"]
    assert info["matched"] == 4
    assert [t["selected"] for t in info["sample"]] == [False, True, True]
    post("evolution/resolve", action="revert", id=keys[-1])
    refreshed = read(post, run, new)["impact"]
    assert all(t["selected"] for t in refreshed["sample"])
    approve(post, new)
    assert claim_ids(post) == set(keys[:-1]) | {new}


def test_full_project_distinguishes_replacement_from_new_scope(api, monkeypatch):
    post, _, _ = api
    run = complete(post)["run"]
    monkeypatch.setattr("evolution.LIMIT", 3)
    keys = seed(post, run, "abc")
    queue(post, "abc")
    broad = propose(post, run, "跨功能验证", "*")
    exact = propose(post, run, "新步骤", "a")
    assert read(post, run, broad)["impact"]["budget_full"] is True
    approve(post, broad, status=409)
    replacement = read(post, run, exact)["impact"]
    assert not replacement.get("budget_full") and replacement["sample"][0]["selected"]
    approve(post, exact, replace=keys[0])
    assert claim_ids(post) == {exact, *keys[1:]}
