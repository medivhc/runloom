"""Append local pilot availability samples, with strict gap-aware elapsed windows."""

import argparse
from contextlib import closing
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import time
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

import leases


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def http_probe(port: int) -> None:
    opener = build_opener(ProxyHandler({}), NoRedirect())
    for path, kind in (
        ("/", "text/html"),
        ("/static/dashboard.css", "text/css"),
        ("/static/boot.js", "javascript"),
    ):
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
            if (
                response.status != 200
                or kind not in response.headers.get_content_type()
                or not response.read(1)
            ):
                raise ValueError("Unexpected application response")


def probe(db: Path, port: int) -> dict:
    http_probe(port)
    with closing(
        sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    ) as conn:
        q = conn.execute
        q("begin")
        integrity = q("pragma quick_check").fetchall() == [("ok",)]
        worker = q("select seen from agents where name='worker'").fetchone()
        planner = q("select seen from operators where name='coordinator'").fetchone()
        active = q("select count(*) from runs where lease is not null").fetchone()[0]
        pending = q("select count(*) from decisions where choice is null").fetchone()[0]
    ttl = leases.timeout()
    now = time.time()
    worker_age = now - worker[0] if worker and worker[0] else None
    planner_age = (
        now - datetime.fromisoformat(planner[0]).timestamp()
        if planner and planner[0]
        else None
    )
    return dict(
        ok=bool(
            integrity
            and worker_age is not None
            and 0 <= worker_age < ttl
            and planner_age is not None
            and 0 <= planner_age < 145
        ),
        integrity=integrity,
        worker_ttl=ttl,
        worker_age=worker_age,
        planner_age=planner_age,
        active=active,
        pending=pending,
    )


def summary(path: Path, *, now: float | None = None) -> dict:
    """Historical pass flags remain compatible; current_* additionally requires freshness."""
    start = previous = None
    failed = gaps = count = 0
    longest = current = 0
    with path.open("rb") as stream:
        for line in stream:
            count += 1
            try:
                row = json.loads(line)
                at, interval, target = row["at"], row["interval"], row["target"]
                ok = row["ok"]
                # Prior monitor versions used a fixed 30-second TTL.
                ttl = row.get("worker_ttl", 30)
                if (
                    type(ok) is not bool
                    or type(at) not in (float, int)
                    or not math.isfinite(at)
                    or type(interval) is not int
                    or not 1 <= interval <= 300
                    or type(ttl) is not int
                    or ttl < 1
                    or not isinstance(target, str)
                    or not target
                ):
                    raise ValueError
            except (KeyError, ValueError, TypeError, OverflowError):
                failed += 1
                previous = start = None
                current = 0
                continue
            if previous and (
                target != previous[1]
                or interval != previous[2]
                or ttl != previous[3]
                or not 0 < at - previous[0] <= interval * 1.5
            ):
                gaps += 1
                start = None
            if ok:
                if start is None:
                    start = at
                current = at - start
                longest = max(longest, current)
            else:
                failed += 1
                current = 0
                start = None
            previous = (at, target, interval, ttl, ok)
    if now is None:
        now = time.time()
    age = now - previous[0] if previous else None
    stale = not previous or not 0 <= age <= previous[2] * 1.5
    healthy = not stale and previous[4]
    live = current if healthy else 0
    return dict(
        last_sample_at=previous[0] if previous else None,
        sample_age_seconds=age,
        worker_ttl=previous[3] if previous else None,
        stale=stale,
        current_ok=healthy,
        current_seconds=live,
        current_passed_24h=live >= 86400,
        current_passed_72h=live >= 259200,
        historical_passed_24h=longest >= 86400,
        historical_passed_72h=longest >= 259200,
        samples=count,
        failures=failed,
        gaps=gaps,
        longest_seconds=longest,
        last_streak_seconds=current,
        passed_24h=longest >= 86400,
        passed_72h=longest >= 259200,
    )


def observe(output: Path, db: Path, port: int, hours: float, interval: int) -> dict:
    if not math.isfinite(hours) or hours < 0 or not 1 <= interval <= 300:
        raise ValueError("Invalid monitor duration or interval")
    if output.suffix != ".jsonl":
        raise ValueError("Expected a dedicated .jsonl log")
    fd = os.open(output, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "ab") as stream:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unsafe monitor output")
        if info.st_size:
            with output.open("rb") as previous:
                previous.seek(-1, os.SEEK_END)
                if previous.read() != b"\n":
                    stream.write(b"\n")  # preserve a torn final sample as failed
        deadline = time.monotonic() + hours * 3600
        while True:
            started = time.monotonic()
            sample = dict(
                at=time.time(), interval=interval, target=f"{db.resolve()}:{port}"
            )
            try:
                sample.update(probe(db, port))
            except Exception as exc:
                sample.update(ok=False, error=type(exc).__name__)
            sample["latency_ms"] = round(1000 * (time.monotonic() - started))
            stream.write(json.dumps(sample).encode() + b"\n")
            stream.flush()
            os.fsync(fd)
            if started >= deadline:
                return summary(output)
            time.sleep(max(0, started + interval - time.monotonic()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--hours", type=float, default=0, help="0 samples once")
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args()
    result = (
        summary(args.output)
        if args.summary
        else observe(
            args.output,
            args.db or args.output.with_name("state.db"),
            args.port,
            args.hours,
            args.interval,
        )
    )
    print(json.dumps(result))
