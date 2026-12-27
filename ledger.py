"""Read-only cross-check of task state, evidence captures and local worker files."""

import argparse
import hashlib
import json
import sqlite3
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


def verify(path, root):
    errors = []
    results = []

    def expect(ok, msg):
        if not ok:
            errors.append(msg)

    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        q = db.execute
        q("begin")
        expect(q("pragma quick_check").fetchone()[0] == "ok", "database integrity")
        queue = [x[0] for x in q("select id from queue_order")]
        tasks = {t["id"]: t for t in q("select * from tasks")}
        expect(
            set(queue) == {i for i, t in tasks.items() if t["status"] == "queued"},
            "queue membership",
        )
        runs = {r["id"]: r for r in q("select * from runs")}
        for i, t in tasks.items():
            expect(
                t["grade"] in ("S", "M", "L") and t["status"] in statuses,
                f"{i} grade/status",
            )
            expect(not t["dep"] or t["dep"] in tasks, f"{i} missing dependency")
            if t["run"] or t["status"] not in ("queued", "blocked", "dropped"):
                expect(
                    t["run"] in runs and runs[t["run"]]["task"] == i,
                    f"{i} run reference",
                )
        for i, r in runs.items():
            t = tasks.get(r["task"])
            if not t or t["run"] != i or not i.isalnum():
                errors.append(f"{i} invalid task binding")
                continue
            folder = root / i
            expect(r["phase"] in phases, f"{i} phase")
            expect((folder / "TASK.md").is_file(), f"{i} TASK.md missing")
            pending = q(
                "select count(*) from decisions where run=? and choice is null", (i,)
            ).fetchone()[0]
            expect(pending == int(t["status"] == "awaiting_decision"), f"{i} decision")
            expect(
                not r["lease"] or (t["status"] == "running" and r["started"]),
                f"{i} lease",
            )
            if t["status"] in ("done", "dropped") or r["phase"] in ("done", "dropped"):
                expect(t["status"] == r["phase"], f"{i} terminal state")
            captures = {
                c["n"]: c for c in q("select * from captures where run=?", (i,))
            }
            try:
                history = json.loads(r["history"])
                if not isinstance(history, list):
                    raise ValueError()
            except (ValueError, TypeError):
                errors.append(f"{i} malformed history")
                continue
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
                    file = folder / f"{n}-{files[p]}"
                    digest = hashlib.sha256(h["report"].encode()).hexdigest()
                    c = captures[n]
                    expect(
                        c["digest"] == digest
                        and c["phase"] == p
                        and c["at"] == h["at"],
                        name + " capture mismatch",
                    )
                    expect(
                        hashlib.sha256(file.read_bytes()).hexdigest() == digest,
                        name + " file mismatch",
                    )
                    results.append(
                        dict(
                            run=i,
                            file=file.name,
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
    parser.add_argument("--runs", type=Path, default=Path("runs"))
    args = parser.parse_args()
    report = verify(args.db, args.runs)
    print(json.dumps(report, indent=2))
    raise SystemExit(int(not report["ok"]))
