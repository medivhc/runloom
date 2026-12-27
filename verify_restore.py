"""Rehearse restoring a SQLite snapshot and archived reports in private scratch space."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile

import ledger


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rehearse(db, runs):
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        snapshot = root / "snapshot"
        snapshot.mkdir()
        saved = snapshot / "state.db"
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(saved)) as dst:
            src.backup(dst)
            if dst.execute("pragma integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
            rows = dst.execute("select id, history, lease from runs").fetchall()
            pending = dst.execute(
                "select count(*) from decisions where choice is null"
            ).fetchone()[0]
        for run, history, lease in rows:
            if lease:
                raise ValueError("Active lease, retry when idle")
            if not run.isalnum() or (runs / run).is_symlink():
                raise ValueError("Unsafe run directory")
            files = ["TASK.md"]
            for n, event in enumerate(json.loads(history), 1):
                files.append(f"{n}-{ledger.files[event['phase']]}")
            target = snapshot / "runs" / run
            target.mkdir(parents=True)
            for filename in files:
                source = runs / run / filename
                if source.is_symlink() or not source.is_file():
                    raise ValueError("Missing or unsafe evidence file")
                shutil.copyfile(source, target / filename)
                if digest(source) != digest(target / filename):
                    raise ValueError("Evidence changed during snapshot")

        restored = root / "restored"
        shutil.copytree(snapshot, restored)
        for file in snapshot.rglob("*"):
            if file.is_file() and digest(file) != digest(restored / file.relative_to(snapshot)):
                raise ValueError("Restore checksum mismatch")
        report = ledger.verify(restored / "state.db", restored / "runs")
        if not report["ok"]:
            raise ValueError("Restored ledger mismatch: " + str(report["errors"]))
        return dict(ok=True, tasks=report["tasks"], runs=report["runs"],
                    reports=len(report["evidence"]), pending=pending,
                    snapshot_sha256=digest(saved))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(rehearse(args.db, args.runs), indent=2))
