"""The records view must match the legacy list, without fetching all reports."""

import json
import sqlite3

import pytest

from test_access import api


def populate(path):
    stamp = "2026-01-01T00:00:00Z"
    with sqlite3.connect(path) as db:
        for task, title, project, status in [
            ("z", "Résumé A%_ '中文 🚀", "P & Q", "done"),
            ("a", "ΣΟΣ", "Νέα", "dropped"),
            ("b", "İstanbul", "core", "awaiting_decision"),
            ("c", "Straße", "core", "running"),
            ("d", "retry", "core", "queued"),
            ("e", "new", "core", "queued"),
        ]:
            run = "Run-" + task if task != "e" else None
            db.execute(
                "insert into tasks values(?,?,?,'S',1,?,?,?,?)",
                (
                    task,
                    title,
                    project,
                    "c" if task == "d" else None,
                    status,
                    stamp,
                    run,
                ),
            )
            if run:
                report = dict(
                    phase="develop",
                    model="m",
                    started=stamp,
                    at=stamp,
                    verdict="PASS",
                    report="private body",
                    weak=True,
                )
                db.execute(
                    "insert into runs values(?,?,'develop','worker',null,null,?)",
                    (run, task, json.dumps([report])),
                )
        db.execute("insert into queue_order values('d',1)")
        db.execute(
            "insert into decisions values('open','Run-b','review','fix',null,?)",
            (stamp,),
        )


def test_records_live_pages_and_legacy_order(api, tmp_path):
    call, _, _ = api
    path = tmp_path / "state.db"
    assert call("run-history")["run_page"]["total"] == 0
    populate(path)
    full = call("state", method="GET")
    assert [t["id"] for t in full["tasks"] if t["run"]] == ["d", "z", "a", "b", "c"]
    first = call("run-history", limit=2)
    assert [t["id"] for t in first["tasks"]] == ["d", "z"]
    assert first["run_page"] == dict(
        total=5,
        start=0,
        end=2,
        previous=None,
        next="z",
        pending_count=1,
        dependencies=[dict(id="c", title="Straße", status="running")],
    )
    assert "quota" not in first and "history_page" not in first
    with sqlite3.connect(path) as db:
        db.execute(
            "insert into tasks values('latest','late','p','S',1,null,'done','2090','new')"
        )
        db.execute(
            "insert into runs values('new','latest','done','worker',null,null,'[]')"
        )
    second = call("run-history", limit=2, after="z")
    assert [t["status"] for t in second["tasks"]] == ["dropped", "awaiting_decision"]
    assert second["run_page"]["start"] == 3 and second["run_page"]["total"] == 6
    last = call("run-history", limit=2, after=second["run_page"]["next"])
    assert [t["id"] for t in last["tasks"]] == ["c"]
    assert last["run_page"]["next"] is None
    assert call("run-history", limit=2, before="c") == second
    assert call("run-history", limit=2)["tasks"][1]["id"] == "latest"
    call("run-history", "owner", 409, before="d")
    for anchor in ("absent", "e", "c"):
        call("run-history", "owner", 409, after=anchor)
    call("run-history", "owner", 409, before="z", q="retry")
    with sqlite3.connect(path) as db:
        db.execute("update tasks set run=null where id='z'")
    call("run-history", "owner", 409, after="z")


def test_records_literal_unicode_and_cross_field_search(api, tmp_path):
    call, _, _ = api
    populate(tmp_path / "state.db")
    for value, expected in [
        ("\ufeff \u3000\t", ["d", "z", "a", "b", "c"]),
        ("  RÉSUMÉ ", ["z"]),
        ("%_ '中文 🚀 P & q", ["z"]),
        ("P & Q RUN-z", ["z"]),
        ("' OR 1=1 --", []),
        ("σΟς", ["a"]),
        ("i\u0307st", ["b"]),
        ("STRASSE", []),
        ("straße", ["c"]),
        ("re\u0301sume\u0301", []),
        ("new", []),
        ("Run-C", ["c"]),
        ("private body", []),
    ]:
        data = call("run-history", q=value)
        assert [t["id"] for t in data["tasks"]] == expected
        assert data["run_page"]["total"] == len(expected)
    page = call("run-history", limit=1, q="core")
    assert page["run_page"]["total"] == 3
    assert call("run-history", limit=1, q="core", after="d")["tasks"][0]["id"] == "b"


def test_records_projection_access_and_bounded_decode(api, tmp_path, monkeypatch):
    call, client, _ = api
    populate(tmp_path / "state.db")
    assert client.post("/api/run-history", json={}).status_code == 401
    for actor in ("worker", "coordinator"):
        call("run-history", actor, 403)
    call("run-history", "owner", 405, method="GET")
    call("runs/Run-b", "viewer", 403, method="GET")
    original = json.loads
    decoded = []

    def count(raw, *args, **kwargs):
        if isinstance(raw, str) and "private body" in raw:
            decoded.append(raw)
        return original(raw, *args, **kwargs)

    monkeypatch.setattr(json, "loads", count)
    for role in ("owner", "member", "viewer"):
        data = call("run-history", role, limit=1, q="Run-b")
        assert "private body" not in json.dumps(data)
        assert data["actor"] == role and len(data["runs"]) == 1
        event = data["runs"][0]["history"][0]
        assert event["weak"] and event["report_chars"] == 12 and "report" not in event
    assert len(decoded) == 3


@pytest.mark.parametrize(
    "body",
    [
        {"limit": True},
        {"limit": 0},
        {"limit": 101},
        {"q": 3},
        {"q": "x" * 4097},
        {"before": "a", "after": "z"},
        {"after": ""},
        {"before": None},
        {"offset": 1},
    ],
)
def test_invalid_records_query(api, body):
    api[0]("run-history", "owner", 422, **body)


def test_audit_matches_state_without_reading_full_history(api, tmp_path, monkeypatch):
    from web_policy import policy

    call, client, _ = api
    path = tmp_path / "state.db"
    assert client.get("/api/audit").status_code == 401
    for role in ("coordinator", "worker"):
        call("audit", role, 403, method="GET")
    call("audit", "owner", 405)
    populate(path)
    with sqlite3.connect(path) as db:
        db.executemany(
            "insert into audit values(?,?,?,?)",
            [("same", "member", "event", str(i)) for i in range(130)],
        )
        db.executemany(
            "insert into sources values(?,?,?)",
            [
                (policy["source"], "a", json.dumps({"summary": "文" * 513})),
                ("other", "b", json.dumps({"summary": "internal marker"})),
            ],
        )
    full = call("state", method="GET")
    original = json.loads

    def check_history(value, *args, **kwargs):
        assert not (isinstance(value, str) and "private body" in value)
        return original(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", check_history)
    for actor in ("viewer", "member", "owner"):
        panel = call("audit", actor, method="GET")
        assert panel == dict(
            actor=actor,
            audit_page={"pending_count": 1},
            events=full["events"],
            sources=full["sources"],
        )
        assert [e["detail"] for e in panel["events"]] == list(
            map(str, range(129, 29, -1))
        )
        assert {s["summary"] for s in panel["sources"]} == {"文" * 512, None}
