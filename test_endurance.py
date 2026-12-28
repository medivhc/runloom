"""Synthetic clocks and private fixtures only. No external monitor I/O."""

from datetime import datetime, timezone
import json
import sqlite3

import pytest

import verify_endurance as monitor


def sample(at, **changes):
    return (
        json.dumps(dict(at=at, interval=300, target="fixture", ok=True) | changes)
        + "\n"
    )


def test_completed_window_is_not_fresh_forever(tmp_path):
    path = tmp_path / "availability.jsonl"
    end = 72 * 3600
    path.write_text("".join(sample(t) for t in range(0, end + 1, 300)))
    fresh = monitor.summary(path, now=end + 450)
    assert fresh["current_passed_72h"] and fresh["current_passed_24h"]
    assert (
        fresh["current_seconds"] == end and fresh["current_ok"] and not fresh["stale"]
    )
    for now in [end + 451, end - 1]:
        old = monitor.summary(path, now=now)
        assert old["sample_age_seconds"] == now - end
        assert old["stale"] and not old["current_ok"] and old["current_seconds"] == 0
        assert not old["current_passed_24h"] and not old["current_passed_72h"]
        assert old["historical_passed_24h"] and old["historical_passed_72h"]
        assert old["passed_72h"] and old["last_streak_seconds"] == end

    with path.open("a") as f:
        f.write(sample(end + 300, ok=False))
    down = monitor.summary(path, now=end + 301)
    assert (
        down["historical_passed_72h"] and not down["current_ok"] and not down["stale"]
    )
    assert down["failures"] == 1 and down["current_seconds"] == 0
    with path.open("a") as f:
        f.write(sample(end + 600))
    resumed = monitor.summary(path, now=end + 605)
    assert resumed["current_ok"] and not resumed["current_passed_24h"]
    assert resumed["current_seconds"] == 0 and resumed["historical_passed_72h"]


def test_unknown_or_invalid_tail_never_signals_current_health(tmp_path):
    path = tmp_path / "fixture.jsonl"
    path.touch()
    assert monitor.summary(path)["stale"]
    for invalid in [
        b"\xf0\x90",
        sample(20, ok=1).encode(),
        sample(20, worker_ttl=False).encode(),
    ]:
        path.write_bytes(sample(0).encode() + invalid)
        data = monitor.summary(path, now=21)
        assert data["failures"] == 1 and data["stale"] and not data["current_ok"]
        assert data["sample_age_seconds"] is None


def test_ttl_changes_reset_continuity(tmp_path):
    path = tmp_path / "fixture.jsonl"
    path.write_text(sample(0) + sample(300, worker_ttl=30) + sample(600, worker_ttl=80))
    data = monitor.summary(path, now=605)
    assert data["worker_ttl"] == 80 and data["gaps"] == 1
    assert data["current_seconds"] == 0 and data["longest_seconds"] == 300


@pytest.mark.parametrize("override,expected", [(None, 60), ("41", 41)])
def test_probe_matches_lease_timeout(tmp_path, monkeypatch, override, expected):
    monkeypatch.setenv("RUNLOOM_HEARTBEAT_INTERVAL", "20")
    monkeypatch.delenv("RUNLOOM_LEASE_TTL", raising=False)
    if override:
        monkeypatch.setenv("RUNLOOM_LEASE_TTL", override)
    monkeypatch.setattr(monitor, "http_probe", lambda port: None)
    monkeypatch.setattr(monitor.time, "time", lambda: 2000)
    db = tmp_path / "sample.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            create table agents(name,seen);
            create table operators(name,seen);
            create table runs(lease);
            create table decisions(choice);
        """)
        conn.execute("insert into agents values('worker',?)", (2001 - expected,))
        conn.execute(
            "insert into operators values('coordinator',?)",
            (datetime.fromtimestamp(1999, timezone.utc).isoformat(),),
        )
    up = monitor.probe(db, 8080)
    assert up["ok"] and up["worker_ttl"] == expected
    with conn:
        conn.execute("update agents set seen=seen-1")
    conn.close()
    assert not monitor.probe(db, 8080)["ok"]
