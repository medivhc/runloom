"""Pagination tests use real API transactions and synthetic historical rows only."""

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from test_access import api
from test_evolution import board


def test_live_history_page_keeps_global_metrics_and_dependency_context(board, tmp_path, record_property):
    board("quota", limit=1000, reset="2099-01-01T00:00:00Z")
    stamp = datetime.now(timezone.utc).isoformat()
    history = [
        dict(phase=phase, model="model-a", weak=False, at=stamp, started=stamp,
             verdict="PASS", report="example" * 200,
             usage=None if i == 1 else dict(input=10, output=5, usd=0.01))
        for i, phase in enumerate(("develop", "review", "evidence"))
    ]
    raw = json.dumps(history)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.executemany(
            "insert into tasks values(?,?,?,?,?,?,?,?,?)",
            [(f"t{i:04d}", f"historical {i}", "old-only" if i == 100 else "core", "S",
              5, "t0000" if i == 1 else None, "done", stamp, f"r{i:04d}")
             for i in range(1000)],
        )
        db.executemany(
            "insert into runs values(?,?,?,?,?,?,?)",
            [(f"r{i:04d}", f"t{i:04d}", "done", "worker", None, None, raw)
             for i in range(1000)],
        )
        db.execute("insert into tasks values(?,?,?,?,?,?,?,?,?)",
                   ("queued", "current", "core", "S", 1, "t0001", "queued", stamp, None))
        db.execute("insert into tasks values(?,?,?,?,?,?,?,?,?)",
                   ("waiting", "待决", "core", "S", 1, None, "awaiting_decision", stamp, "pending-run"))
        db.execute("insert into runs values(?,?,?,?,?,?,?)",
                   ("pending-run", "waiting", "review", "worker", None, None, "[]"))
        db.execute("insert into decisions values(?,?,?,?,?,?)",
                   ("pending-decision", "pending-run", "确认", "evidence", None, stamp))
        db.execute("insert into decisions values(?,?,?,?,?,?)",
                   ("archived-decision", "r0100", "完成", "done", "approve", stamp))
    legacy = board("state")
    first = board("state?limit=10")
    meta = first["history_page"]
    page_ids = [f"t{i:04d}" for i in range(999, 989, -1)]
    assert meta["selected_ids"] == page_ids
    assert set(meta["pinned_ids"]) == {"queued", "waiting"}
    assert set(meta["dependency_ids"]) == {"t0000", "t0001"}
    assert meta["missing_dependency_ids"] == []
    assert meta["totals"] == {"done": 1000, "queued": 1, "awaiting_decision": 1}
    assert meta["total_terminal"] == 1000 and meta["has_more"] and meta["next_before"] == "t0990"
    assert {t["id"] for t in first["tasks"]} == set(page_ids) | {"queued","waiting","t0000","t0001"}
    assert {r["id"] for r in first["runs"]} == {"r" + t[1:] for t in page_ids} | {"r0000","r0001","pending-run"}
    assert [d["id"] for d in first["decisions"]] == ["pending-decision"]
    assert first["quota"] == legacy["quota"]
    assert first["quota"]["used"] == pytest.approx(20)
    assert first["quota"]["missing"] == 1000
    assert meta["model_usage"] == [dict(
        model="model-a", total=3000, fail=0, input=20000, output=10000,
        usd=pytest.approx(20), input_reports=2000, output_reports=2000,cost_reports=2000,
    )]
    assert first["projects"] == legacy["projects"]
    assert "old-only" in {p["name"] for p in first["projects"]}
    assert "history_page" not in legacy and len(legacy["tasks"]) == 1002
    full_size = len(json.dumps(legacy, ensure_ascii=False).encode())
    compact_size = len(json.dumps(first, ensure_ascii=False).encode())
    assert compact_size < full_size / 20
    record_property("legacy_state_bytes", full_size)
    record_property("paged_state_bytes", compact_size)
    print("State payload bytes", full_size, compact_size)
    second = board("state?limit=10&before=t0990", "viewer")
    assert second["history_page"]["selected_ids"] == [f"t{i:04d}" for i in range(989,979,-1)]
    assert second["quota"] == first["quota"]
    assert "report" not in second["runs"][0]["history"][0]
    assert board("state?limit=10&before=t0000")["history_page"]["next_before"] is None
    board("state?limit=10&before=queued", "owner", 409)
    board("state?limit=10&before=missing", "owner", 409)
    board("state?limit=10", "worker", 403)


@pytest.mark.parametrize("query", [
    "limit=0", "limit=-1", "limit=101", "limit=01", "limit=1&limit=2",
    "before=cursor", "limit=1&before=", "limit=1&before=a&before=b",
])
def test_invalid_history_cursor_is_not_silently_ignored(board, query):
    board("state?" + query, "owner", 422)


def test_empty_and_live_cursor(board, tmp_path):
    empty = board("state?limit=1")
    assert empty["tasks"] == empty["runs"] == empty["decisions"] == []
    assert empty["history_page"]["model_usage"] == []
    assert empty["history_page"]["next_before"] is None
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.executemany(
            "insert into tasks values(?, 'task', 'p', 'S', 1, ?, ?, ?, null)",
            [("y", "missing", "dropped", "b"), ("z", None, "done", "a"),
             ("x", "y", "failed", "b"), ("now", "x", "queued", "c")],
        )
    first = board("state?limit=1")["history_page"]
    assert first["selected_ids"] == ["y"] and first["next_before"] == "y"
    assert first["dependency_ids"] == ["x"]
    assert first["missing_dependency_ids"] == ["missing"]
    last = board("state?limit=2&before=y")["history_page"]
    assert last["selected_ids"] == ["x", "z"]
    assert not last["has_more"] and last["next_before"] is None
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("update tasks set status='queued' where id='y'")
    board("state?limit=1&before=y", "owner", 409)


def test_pending_terminal_orphan_and_cost_window(board, tmp_path):
    start, reset = "2090-01-01T00:00:00Z", "2091-01-01T00:00:00Z"
    window = dict(limit=50, start=start, reset=reset)
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(
            "insert into dashboard_settings values('quota',?)", (json.dumps(window),)
        )
        for run, project, at, cost in [
            ("a", "z", start, 0.1),
            ("b", "a", start, 0.2),
            ("c", "a", reset, 20),
            ("d", "a", start, None),
            ("e", "a", "2089-12-31", None),
            ("orphan", None, start, 0.3),
        ]:
            if project:
                db.execute(
                    "insert into tasks values(?, 't', ?, 'S', 1, ?, 'done', ?, ?)",
                    (run, project, "b" if run == "a" else None, start, run),
                )
            event = dict(
                phase="develop",
                at=at,
                started=at,
                model=run,
                verdict="FAIL",
                report="private marker",
                usage=dict(input=5, output=1),
            )
            if cost is not None:
                event["usage"]["usd"] = cost
            db.execute(
                "insert into runs values(?,?,'done','worker',null,null,?)",
                (run, run, json.dumps([event])),
            )
        for i, (run, choice) in enumerate(
            [
                ("a", None),
                ("b", "approve"),
                ("c", "approve"),
                ("orphan", None),
                ("orphan", "approve"),
            ]
        ):
            db.execute(
                "insert into decisions values(?, ?, 'check', 'review', ?, ?)",
                (str(i), run, choice, start),
            )
    full = board("state")
    page = board("state?limit=1")
    assert page["quota"] == full["quota"]
    assert page["quota"]["used"] == 0.1 + 0.2 + 0.3
    assert page["quota"]["missing"] == 1
    assert page["evolution"] == full["evolution"]
    assert [r["id"] for r in page["runs"]] == ["a", "b", "e", "orphan"]
    assert [d["id"] for d in page["decisions"]] == ["0", "1", "3", "4"]
    info = page["history_page"]
    assert info["pinned_ids"] == ["a"] and info["dependency_ids"] == ["b"]
    assert [m["model"] for m in info["model_usage"]] == [
        "a",
        "b",
        "c",
        "d",
        "e",
        "orphan",
    ]
    assert all(m["fail"] == 1 for m in info["model_usage"])
    assert "private marker" not in json.dumps(page)


def test_large_pinned_set_and_cyclic_dependencies(board, tmp_path):
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.executemany(
            "insert into tasks values(?, 't','p','S',1,?,'queued','x',null)",
            [(str(i), "a") for i in range(1100)],
        )
        db.executemany(
            "insert into tasks values(?, 't','p','S',1,?,'done','x',null)",
            [("a", "b"), ("b", "a"), ("c", None)],
        )
        db.executemany("insert into queue_order values(?,?)", [("2", 2), ("7", 1)])
    page = board("state?limit=1")
    assert [t["id"] for t in page["tasks"][:2]] == ["7", "2"]
    assert len(page["tasks"]) == 1103
    assert page["history_page"]["dependency_ids"] == ["a", "b"]


def test_paged_get_keeps_owner_annotations_private(api, tmp_path):
    from self_scope import PROJECT, WORKER

    call, client, _ = api
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute("insert into projects values(?,0,?,1)", (PROJECT, WORKER))
        db.execute(
            "insert into self_scope values(1,?)", (json.dumps({"stamp": "synthetic"}),)
        )
        db.execute(
            "insert into tasks values('t','test',?,'S',1,null,'queued','x',null)",
            (PROJECT,),
        )
    assert client.get("/api/state?limit=1").status_code == 401
    call("state?limit=1", "worker", 403, method="GET")
    for actor in ("owner", "member", "viewer"):
        full = call("state", actor, method="GET")
        page = call("state?limit=1", actor, method="GET")
        assert full["tasks"] == page["tasks"]
        assert bool(page["self_scope"]) == (actor == "owner")
        assert ("self_confirmation" in page["tasks"][0]) == (actor == "owner")


def test_paged_state_decodes_global_history_once(board, tmp_path, monkeypatch):
    raw = json.dumps([dict(model="x", verdict="PASS", report="hidden")])
    with sqlite3.connect(tmp_path / "state.db") as db:
        for i in range(20):
            db.execute(
                "insert into tasks values(?, 't','p','S',1,null,'done','x',?)",
                (str(i), str(i)),
            )
            db.execute(
                "insert into runs values(?,?,'done','worker',null,null,?)",
                (str(i), str(i), raw),
            )
    original = json.loads
    seen = 0

    def counted(value, *args, **kwargs):
        nonlocal seen
        seen += value == raw
        return original(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", counted)
    page = board("state?limit=1")
    assert len(page["runs"]) == 1
    assert seen == 20


def test_page_and_context_share_the_ledger_transaction(board, tmp_path, monkeypatch):
    import dashboard_history

    related = dashboard_history.related
    calls = []

    def probe(q, tasks):
        assert q.__self__.in_transaction
        with sqlite3.connect(tmp_path / "state.db", timeout=0) as writer:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                writer.execute("begin immediate")
        calls.append(True)
        return related(q, tasks)

    monkeypatch.setattr(dashboard_history, "related", probe)
    board("state?limit=10")
    assert calls == [True]


def test_unknown_decision_waits_keep_compact_and_full_state_available(board, tmp_path):
    stamp = datetime.now(timezone.utc).isoformat()
    times = [None, "broken", "2025-02-29T03:00:00Z", "2025-02-01T03:00:00", "2099-01-01T00:00:00Z"]
    with sqlite3.connect(tmp_path / "state.db") as db:
        for index, value in enumerate(times):
            task, run = f"task{index}", f"run{index}"
            db.execute(
                "insert into tasks values(?,?,?,?,?,?,?,?,?)",
                (task, "核对", "demo", "S", 1, None, "awaiting_decision", stamp, run),
            )
            db.execute("insert into runs values(?,?,?,?,?,?,?)",
                       (run, task, "review", "worker", None, None, "[]"))
            db.execute("insert into decisions values(?,?,?,?,?,?)",
                       (f"decision{index}", run, "确认", "evidence", None, value))
    for endpoint in ("state?limit=1", "state"):
        state = board(endpoint)
        stats = state["evolution"]["diagnostics"][0]
        assert stats["pending"] == stats["decisions"] == stats["unknown_waits"] == len(times)
        assert stats["wait_s"] == 0
        assert len(state["decisions"]) == len(times)


def test_bad_resolution_times_do_not_hide_valid_waits(board, tmp_path):
    stamp = "2026-01-01T01:00:00+01:00"
    ends = [
        "2026-01-01T00:01:30Z",  # 90 seconds, despite different offsets
        "2026-01-01T00:00:00Z",  # a legitimate zero
        "2025-12-31T23:59:59Z",
        "2026-01-01T00:01:30",
        "invalid",
        None,
    ]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(
            "insert into tasks values('t','verify','demo','M',1,null,'done',?,'r')", (stamp,)
        )
        db.execute("insert into runs values('r','t','done','worker',null,null,'[]')")
        for i, end in enumerate(ends):
            db.execute(
                "insert into decisions values(?,'r','verify','done','approve',?)",
                (str(i), stamp),
            )
            if end is not None:
                db.execute("insert into resolution_times values(?,?)", (str(i), end))
        db.commit()
        before = list(db.iterdump())
        for endpoint in ("state?limit=1", "state"):
            stats, = board(endpoint)["evolution"]["diagnostics"]
            assert stats["decisions"] == 6 and stats["pending"] == 0
            assert stats["unknown_waits"] == 4 and stats["wait_s"] == 90
        assert before == list(db.iterdump())


@pytest.mark.parametrize("endpoint", ["state?limit=1", "state"])
def test_resolved_waits_use_one_utc_cutoff(board, tmp_path, monkeypatch, endpoint):
    import diagnostics

    class Clock(datetime):
        calls = 0

        @classmethod
        def now(cls, tz):
            assert tz is timezone.utc
            cls.calls += 1
            return cls(2026, 1, 1, tzinfo=tz)

    monkeypatch.setattr(diagnostics, "datetime", Clock)
    times = [
        ("2099-01-01T00:00:00Z", "2099-01-01T00:01:00Z"),  # both future
        ("2025-12-31T23:59:59Z", "2026-01-01T00:00:01Z"),  # future end
        ("2026-01-01T00:59:30+01:00", "2026-01-01T00:00:00Z"),  # exactly now
        ("2025-12-31T19:00:00-05:00", "2026-01-01T00:00:00Z"),  # zero
    ]
    with sqlite3.connect(tmp_path / "state.db") as db:
        db.execute(
            "insert into tasks values('t','check','demo','M',1,null,'done',?,'r')",
            (times[2][0],),
        )
        db.execute("insert into runs values('r','t','done','worker',null,null,'[]')")
        for i, (created, at) in enumerate(times):
            db.execute(
                "insert into decisions values(?,'r','check','done','approve',?)",
                (str(i), created),
            )
            db.execute("insert into resolution_times values(?,?)", (str(i), at))
        db.commit()
        before = list(db.iterdump())
        stats, = board(endpoint)["evolution"]["diagnostics"]
        assert stats["decisions"] == 4 and stats["pending"] == 0
        assert (stats["wait_s"], stats["unknown_waits"]) == (30, 2)
        assert Clock.calls == 1
        assert before == list(db.iterdump())
