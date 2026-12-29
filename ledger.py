"""Read-only cross-check of task state, evidence captures and local worker files."""

import argparse
from collections.abc import Mapping
from contextlib import closing, contextmanager, ExitStack
import hashlib
import json
import os
import sqlite3
import stat
from pathlib import Path
from datetime import datetime

files = dict(
    zip(
        "grill contract-review develop review fix re-verify product-review evidence".split(),
        "spec.md contract-review.md develop-report.md review.md fix-report.md reverify.md product-review.md evidence.md".split(),
    )
)
statuses = set("queued running blocked awaiting_decision done failed dropped".split())
phases = set(files) | {"queued", "merge", "done", "dropped"}
verdicts = set(
    "APPROVED APPROVED_WITH_NOTES CHANGES_REQUESTED BLOCKED PASS FAIL PARTIAL".split()
)


def add_root_options(parser):
    parser.add_argument(
        "--runs",
        action="append",
        help="shared root, or the default worker's root with --worker-runs",
    )
    parser.add_argument(
        "--worker-runs",
        action="append",
        metavar="WORKER=DIR",
        help="explicit worker root, repeat for additional workers",
    )


def parse_roots(parser, args, default=None):
    if len(args.runs or []) > 1:
        parser.error("--runs may be specified only once")
    if args.runs and not args.runs[0].strip():
        parser.error("--runs requires a non-empty directory")
    root = Path(args.runs[0]) if args.runs else None
    if not args.worker_runs:
        if not root and default is None:
            parser.error("supply --runs or --worker-runs")
        return root or default, None
    mappings = {}
    for value in args.worker_runs:
        worker, _, path = value.partition("=")
        if (
            not worker
            or not path.strip()
            or worker in mappings
            or (worker == "worker" and root)
        ):
            parser.error("expected one --worker-runs WORKER=DIR per worker")
        mappings[worker] = Path(path)
    return root, mappings


class EvidenceRoots:
    """Use a shared archive only when no per-worker configuration was given."""

    def __init__(self, root, worker_roots):
        self.shared = worker_roots is None
        self.paths = {}
        if self.shared:
            if root is None:
                raise ValueError("missing runs root")
            self.paths["worker"] = Path(root).resolve()
            return
        if not isinstance(worker_roots, Mapping):
            raise ValueError("worker roots must be a mapping")
        roots = dict(worker_roots)
        if root is not None:
            if "worker" in roots:
                raise ValueError("duplicate default worker root")
            roots["worker"] = root
        if not roots:
            raise ValueError("empty worker root map")
        for worker, folder in roots.items():
            if (
                not isinstance(worker, str)
                or not worker.isprintable()
                or worker != worker.strip()
                or any(c in worker for c in r"/\=")
                or (
                    worker != "worker"
                    and not (worker.startswith("worker:") and worker[7:].strip())
                )
            ):
                raise ValueError("invalid worker identity")
            if isinstance(folder, str) and not folder.strip():
                raise ValueError(f"{worker} empty evidence root")
            try:
                path = Path(folder).resolve(strict=True)
            except (OSError, TypeError, RuntimeError, ValueError) as exc:
                raise ValueError(f"{worker} invalid evidence root") from exc
            if not path.is_dir():
                raise ValueError(f"{worker} invalid evidence root")
            for other in self.paths.values():
                if (
                    path.is_relative_to(other)
                    or other.is_relative_to(path)
                    or path.samefile(other)
                ):
                    raise ValueError(f"{worker} overlapping evidence roots")
            self.paths[worker] = path

    def binding(self, row):
        """Check the author of every recorded phase before opening any files."""
        actor = "worker"
        if not self.shared:
            actor = row["worker"] if "worker" in row.keys() else None
            if actor not in self.paths:
                raise ValueError(f"{row['id']} unmapped worker {actor!r}")
        try:
            history = json.loads(row["history"])
            if not isinstance(history, list):
                raise ValueError()
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{row['id']} malformed history") from exc
        for n, event in enumerate(history, 1):
            if not isinstance(event, dict):
                raise ValueError(f"{row['id']}/{n} invalid evidence history")
            # Dispatch allows a change of worker only before the first result.
            # Older archives may omit 'by' entirely.
            if not self.shared and "by" in event and event["by"] != actor:
                raise ValueError(f"{row['id']}/{n} worker mismatch")
        return actor, history


@contextmanager
def open_evidence(root, run, name):
    """Open only an ordinary file directly under the named run, without following links."""
    if (
        not isinstance(run, str)
        or not run.isalnum()
        or Path(name).name != name
        or name in ("", ".", "..")
    ):
        raise ValueError("unsafe evidence path")
    with ExitStack() as stack:
        directory = None
        for path in (root, run):
            directory = os.open(
                path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory
            )
            stack.callback(os.close, directory)
        if not stat.S_ISREG(
            os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode
        ):
            raise ValueError("unsafe evidence file")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags, dir_fd=directory)
        stack.callback(os.close, fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("unsafe evidence file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream


def _dependency_errors(tasks):
    """Each task has at most one outgoing edge. Walk each chain without recursion."""
    finished = set()
    for current in tasks:
        if current in finished:
            continue
        trail = set()
        while current not in finished:
            trail.add(current)
            dep = tasks[current]["dep"]
            if dep is None or dep == "":
                break
            if dep == current:
                yield f"{current} self dependency"
                break
            if dep not in tasks:
                yield f"{current} missing dependency"
                break
            if dep in trail:
                # The repeated vertex is on the cycle, unlike a possible leading tail.
                yield f"dependency cycle involves {dep}"
                break
            current = dep
        finished.update(trail)


def verify(path, root=None, *, worker_roots=None):
    errors = []
    results = []

    def expect(ok, msg):
        if not ok:
            errors.append(msg)

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        q = db.execute
        q("begin")
        expect(q("pragma quick_check").fetchone()[0] == "ok", "database integrity")
        queue = set()
        positions = {}
        for task_id, pos in q("select id, pos from queue_order"):
            queue.add(task_id)
            if type(pos) is not int or pos < 1:
                errors.append(f"queue_order invalid position for {task_id}")
            elif pos in positions:
                errors.append(
                    f"queue_order duplicate position {pos} for {positions[pos]} and {task_id}"
                )
            else:
                positions[pos] = task_id
        tasks = {t["id"]: t for t in q("select * from tasks")}
        expect(
            queue == {i for i, t in tasks.items() if t["status"] == "queued"},
            "queue membership",
        )
        errors.extend(_dependency_errors(tasks))
        runs = {r["id"]: r for r in q("select * from runs")}
        for i, t in tasks.items():
            expect(
                t["grade"] in ("S", "M", "L") and t["status"] in statuses,
                f"{i} grade/status",
            )
            if t["run"] or t["status"] not in ("queued", "blocked", "dropped"):
                expect(
                    t["run"] in runs and runs[t["run"]]["task"] == i,
                    f"{i} run reference",
                )
        try:
            roots = EvidenceRoots(root, worker_roots)
        except (ValueError, OSError, RuntimeError) as exc:
            return dict(
                ok=False,
                tasks=len(tasks),
                runs=len(runs),
                evidence=[],
                errors=errors + [str(exc)],
            )
        for i, r in runs.items():
            t = tasks.get(r["task"])
            if not t or t["run"] != i or not isinstance(i, str) or not i.isalnum():
                errors.append(f"{i} invalid task binding")
                continue
            try:
                actor, history = roots.binding(r)
            except ValueError as exc:
                errors.append(str(exc))
                continue
            directory = roots.paths[actor]
            expect(r["phase"] in phases, f"{i} phase")
            try:
                with open_evidence(directory, i, "TASK.md"):
                    pass
            except (OSError, ValueError):
                errors.append(f"{i} TASK.md missing or unsafe")
            pending = q(
                "select count(*) from decisions where run=? and choice is null", (i,)
            ).fetchone()[0]
            expect(pending == int(t["status"] == "awaiting_decision"), f"{i} decision")
            lease = r["lease"]
            if lease is not None:
                expect(
                    isinstance(lease, str)
                    and lease.strip()
                    and t["status"] == "running"
                    and r["started"],
                    f"{i} lease",
                )
            if t["status"] in ("done", "dropped") or r["phase"] in ("done", "dropped"):
                expect(t["status"] == r["phase"], f"{i} terminal state")
            captures = {
                c["n"]: c for c in q("select * from captures where run=?", (i,))
            }
            expect(len(history) == len(captures), f"{i} capture count")
            sessions = set()
            for n, h in enumerate(history, 1):
                name = f"{i}/{n}"
                try:
                    p = h["phase"]
                    expect(h["verdict"] in verdicts, name + " verdict")
                    expect(
                        h["session"] and h["session"] not in sessions, name + " session"
                    )
                    sessions.add(h["session"])
                    expect(
                        datetime.fromisoformat(h["started"])
                        <= datetime.fromisoformat(h["at"]),
                        name + " time",
                    )
                    file = f"{n}-{files[p]}"
                    digest = hashlib.sha256(h["report"].encode()).hexdigest()
                    c = captures[n]
                    expect(
                        c["digest"] == digest
                        and c["phase"] == p
                        and c["at"] == h["at"],
                        name + " capture mismatch",
                    )
                    with open_evidence(directory, i, file) as stream:
                        expect(
                            hashlib.file_digest(stream, "sha256").hexdigest() == digest,
                            name + " file mismatch",
                        )
                    results.append(
                        dict(
                            run=i,
                            file=file,
                            **({} if roots.shared else {"worker": actor}),
                            phase=p,
                            verdict=h["verdict"],
                            signal=c["signal"],
                            sha256=digest,
                        )
                    )
                except (KeyError, TypeError, ValueError, AttributeError, OSError) as e:
                    errors.append(
                        name + " invalid or missing evidence " + type(e).__name__
                    )
    return dict(
        ok=not errors, tasks=len(tasks), runs=len(runs), evidence=results, errors=errors
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path("data/state.db"))
    add_root_options(parser)
    args = parser.parse_args()
    root, mappings = parse_roots(parser, args, default=Path("runs"))
    try:
        report = verify(args.db, root, worker_roots=mappings)
    except (OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    raise SystemExit(int(not report["ok"]))
