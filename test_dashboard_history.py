"""Pagination tests use real API transactions and synthetic historical rows only."""

import json
import sqlite3
from datetime import datetime, timezone

import pytest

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


def test_missing_dependency_remains_explicit_in_projection():
    from dashboard_history import project
    tasks = [
        dict(id="active",status="queued",created="x",dep="missing",run=None),
        dict(id="old",status="done",created="a",dep=None,run=None),
    ]
    visible, _, _, info = project(tasks, [], [], 1, None)
    assert {t["id"] for t in visible} == {"active","old"}
    assert info["missing_dependency_ids"] == ["missing"]
