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
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def rehearse(db, runs=None, *, worker_roots=None):
    roots = ledger.EvidenceRoots(runs, worker_roots)
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        snapshot = root / "snapshot"
        snapshot.mkdir()
        saved = snapshot / "state.db"
        with (
            closing(
                sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
            ) as src,
            closing(sqlite3.connect(saved)) as dst,
        ):
            src.backup(dst)
            if dst.execute("pragma integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
            dst.row_factory = sqlite3.Row
            rows = dst.execute("select * from runs").fetchall()
            pending = dst.execute(
                "select count(*) from decisions where choice is null"
            ).fetchone()[0]
        # Only generated names become paths. Actor labels come from SQLite.
        folders = {
            actor: Path("runs") / str(index) for index, actor in enumerate(roots.paths)
        }
        for relative in folders.values():
            (snapshot / relative).mkdir(parents=True)
        for row in rows:
            run = row["id"]
            if row["lease"] is not None:
                raise ValueError("Active lease, retry when idle")
            if not isinstance(run, str) or not run.isalnum():
                raise ValueError("Unsafe run directory")
            actor, history = roots.binding(row)
            files = ["TASK.md"]
            try:
                for n, event in enumerate(history, 1):
                    files.append(f"{n}-{ledger.files[event['phase']]}")
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{run} invalid evidence history") from exc
            target = snapshot / folders[actor] / run
            target.mkdir(parents=True)
            for filename in files:
                try:
                    with (
                        ledger.open_evidence(
                            roots.paths[actor], run, filename
                        ) as source,
                        (target / filename).open("xb") as output,
                    ):
                        shutil.copyfileobj(source, output)
                    with ledger.open_evidence(
                        roots.paths[actor], run, filename
                    ) as source:
                        original = hashlib.file_digest(source, "sha256").hexdigest()
                except (OSError, ValueError) as exc:
                    raise ValueError(
                        f"Missing or unsafe evidence file {run}/{filename}"
                    ) from exc
                if original != digest(target / filename):
                    raise ValueError("Evidence changed during snapshot")

        restored = root / "restored"
        shutil.copytree(snapshot, restored)
        for file in snapshot.rglob("*"):
            if file.is_file() and digest(file) != digest(
                restored / file.relative_to(snapshot)
            ):
                raise ValueError("Restore checksum mismatch")
        restored_roots = {
            actor: restored / relative for actor, relative in folders.items()
        }
        if roots.shared:
            report = ledger.verify(restored / "state.db", restored_roots["worker"])
        else:
            report = ledger.verify(
                restored / "state.db", None, worker_roots=restored_roots
            )
        if not report["ok"]:
            raise ValueError("Restored ledger mismatch: " + str(report["errors"]))
        return dict(
            ok=True,
            tasks=report["tasks"],
            runs=report["runs"],
            reports=len(report["evidence"]),
            pending=pending,
            snapshot_sha256=digest(saved),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    ledger.add_root_options(parser)
    args = parser.parse_args()
    root, mappings = ledger.parse_roots(parser, args)
    try:
        report = rehearse(args.db, root, worker_roots=mappings)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
