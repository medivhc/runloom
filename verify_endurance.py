"""Append local pilot availability samples, with strict gap-aware elapsed windows."""

import argparse
from contextlib import closing
from datetime import datetime
import fcntl
import json
import math
import os
import re
from pathlib import Path
import sqlite3
import stat
import time
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

import go_review
import leases
import ledger
import self_scope
from evolution import clean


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


def validate_workers(workers):
    if not isinstance(workers, dict) or any(
        not clean(name, 128)
        or not re.fullmatch(r"worker:[\w.-]+", name)
        or not clean(project, 80)
        or project != project.strip()
        or (name == self_scope.WORKER) != (project == self_scope.PROJECT)
        for name, project in workers.items()
    ):
        raise ValueError("Expected worker:NAME=PROJECT")
    if len(set(workers.values())) != len(workers):
        raise ValueError("A project cannot be bound to multiple workers")


def parse_args(parser):
    """Shared CLI for one-shot pilot checks, endurance recording and summaries."""
    parser.add_argument(
        "--require-worker",
        action="append",
        default=[],
        metavar="worker:NAME=PROJECT",
        help="Also require an online worker and an active project binding (repeatable)",
    )
    args = parser.parse_args()
    args.workers = {}
    for value in args.require_worker:
        name, _, project = value.partition("=")
        if name in args.workers:
            parser.error("Duplicate required worker")
        args.workers[name] = project
    try:
        validate_workers(args.workers)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def worker_check(name, project, agent, binding, scope, ttl):
    """Normalize owner API and read-only SQLite observations to the same statuses."""
    age = agent.get("age") if agent else None
    if agent is None:
        status = "missing"
    elif type(age) not in (int, float) or not math.isfinite(age):
        age, status = None, "no_heartbeat"
    elif not 0 <= age < ttl or not agent.get("online", True):
        status = "offline"
    elif agent["paused"]:
        status = "worker_paused"
    elif not binding or binding["worker"] != name:
        status = "not_bound"
    elif binding["paused"]:
        status = "project_paused"
    elif not isinstance(agent["projects"], list) or project not in agent["projects"]:
        status = "project_mismatch"
    elif name == self_scope.WORKER and (
        agent["projects"] != [project]
        or not isinstance(scope, dict)
        or not scope.get("files")
        or not scope.get("revision")
        or not scope.get("stamp")
    ):
        status = "invalid_self_scope"
    elif not isinstance(agent["routes"], dict) or not agent["routes"].get("default"):
        status = "route_mismatch"
    elif name == self_scope.WORKER and (
        agent["routes"].get("default") != go_review.route
        or any(
            agent["routes"].get(phase, agent["routes"]["default"])
            != (
                go_review.alternate
                if phase in ("review", "re-verify", "contract-review")
                else go_review.route
            )
            for phase in ledger.files
        )
    ):
        status = "route_mismatch"
    else:
        status = "ok"
    return dict(age=age, status=status)


def db_checks(q, workers, now, ttl):
    checks = {}
    for name, project in workers.items():
        row = q(
            "select seen,projects,routes,paused from agents where name=?", (name,)
        ).fetchone()
        agent = None
        if row:
            seen, projects, routes, paused = row
            agent = dict(
                age=now - seen if seen else None,
                projects=json.loads(projects),
                routes=json.loads(routes),
                paused=paused,
            )
        row = q(
            "select worker,paused from projects where name=?", (project,)
        ).fetchone()
        binding = dict(worker=row[0], paused=row[1]) if row else None
        scope = self_scope.current(q) if name == self_scope.WORKER else None
        checks[name] = worker_check(name, project, agent, binding, scope, ttl)
    return checks


def probe(db: Path, port: int, *, workers=None) -> dict:
    workers = {} if workers is None else workers
    validate_workers(workers)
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
        checks = db_checks(q, workers, now, ttl)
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
            and all(c["status"] == "ok" for c in checks.values())
        ),
        integrity=integrity,
        worker_ttl=ttl,
        worker_age=worker_age,
        planner_age=planner_age,
        active=active,
        pending=pending,
        **(dict(required_workers=workers, worker_checks=checks) if workers else {}),
    )


def summary(path: Path, *, now: float | None = None, workers=None) -> dict:
    """Historical pass flags remain compatible; current_* additionally requires freshness."""
    workers = {} if workers is None else workers
    validate_workers(workers)
    start = previous = None
    failed = gaps = count = excluded = 0
    longest = current = 0
    with path.open("rb") as stream:
        for line in stream:
            count += 1
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
                profile = row.get("required_workers", {})
                if "required_workers" in row:
                    validate_workers(profile)
                    if not profile:
                        raise ValueError
                if profile != workers:
                    excluded += 1
                    previous = start = None
                    current = 0
                    continue
                at, interval, target = row["at"], row["interval"], row["target"]
                ok = row["ok"]
                # Prior monitor versions used a fixed 30-second TTL.
                ttl = row.get("worker_ttl", None if workers and ok else 30)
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
                if not workers and "worker_checks" in row:
                    raise ValueError
                if workers and ok:
                    details = row["worker_checks"]
                    if (
                        row["integrity"] is not True
                        or type(row["worker_age"]) not in (int, float)
                        or not 0 <= row["worker_age"] < ttl
                        or type(row["planner_age"]) not in (int, float)
                        or not 0 <= row["planner_age"] < 145
                        or not isinstance(details, dict)
                        or details.keys() != workers.keys()
                        or any(
                            check["status"] != "ok"
                            or type(check["age"]) not in (int, float)
                            or not 0 <= check["age"] < ttl
                            for check in details.values()
                        )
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
        samples=count - excluded,
        **(
            dict(required_workers=workers, excluded=excluded)
            if workers or excluded
            else {}
        ),
        failures=failed,
        gaps=gaps,
        longest_seconds=longest,
        last_streak_seconds=current,
        passed_24h=longest >= 86400,
        passed_72h=longest >= 259200,
    )


def observe(
    output: Path, db: Path, port: int, hours: float, interval: int, *, workers=None
) -> dict:
    workers = {} if workers is None else workers
    validate_workers(workers)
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
            if summary(output, workers=workers).get("excluded"):
                raise ValueError("Worker scope changed. Use a separate .jsonl file")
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
            if workers:
                sample["required_workers"] = workers
            try:
                sample.update(probe(db, port, workers=workers))
            except Exception as exc:
                sample.update(ok=False, error=type(exc).__name__)
            sample["latency_ms"] = round(1000 * (time.monotonic() - started))
            stream.write(json.dumps(sample).encode() + b"\n")
            stream.flush()
            os.fsync(fd)
            if started >= deadline:
                return summary(output, workers=workers)
            time.sleep(max(0, started + interval - time.monotonic()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--hours", type=float, default=0, help="0 samples once")
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--summary", action="store_true")
    args = parse_args(parser)
    result = (
        summary(args.output, workers=args.workers)
        if args.summary
        else observe(
            args.output,
            args.db or args.output.with_name("state.db"),
            args.port,
            args.hours,
            args.interval,
            workers=args.workers,
        )
    )
    print(json.dumps(result))
