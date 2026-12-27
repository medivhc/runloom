"""Owned by the verifier. Copy as acceptance.py alongside candidate ledger.py."""

import hashlib
from pathlib import Path
import sqlite3
import tempfile
from ledger import verify


def check(label, records, invalid=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / "state.db"
        with sqlite3.connect(db) as conn:
            conn.executescript("""
              CREATE TABLE queue_order(id TEXT PRIMARY KEY,pos);
              CREATE TABLE tasks(id TEXT PRIMARY KEY,dep TEXT,grade,status,run);
              CREATE TABLE runs(id TEXT PRIMARY KEY);
            """)
            conn.executemany(
                "insert into queue_order values(?,?)",
                [(i, pos) for i, pos, _ in records],
            )
            conn.executemany(
                "insert into tasks values(?,?,'S','queued',null)",
                [(i, dep) for i, _, dep in records],
            )
        conn.close()
        digest = hashlib.sha256(db.read_bytes()).digest()
        report = verify(db, root)
        assert digest == hashlib.sha256(db.read_bytes()).digest(), label
        if invalid:
            assert report["ok"] is False and any(
                any(i in e for i in invalid) for e in report["errors"]
            ), label
        else:
            assert report["ok"] is True, label
        print(label, "PASS")


if __name__ == "__main__":
    check("empty", [])
    check("gaps", [("T1", 1, None), ("T2", 9, ""), ("T3", 11, "T1")])
    for value in (0, -1, None, 1.25, "1"):
        check("invalid position " + repr(value), [("T1", value, None)], ["T1"])
    check("duplicate position", [("T1", 1, None), ("T2", 1, "T1")], ["T1", "T2"])
    check("missing", [("T1", 1, "T2")], ["T1"])
    check("self", [("T1", 1, "T1")], ["T1"])
    check("cycle", [("T1", 1, "T2"), ("T2", 2, "T1")], ["T1", "T2"])
    chain = [(f"T{i}", i + 1, f"T{i + 1}" if i < 9999 else None) for i in range(10000)]
    check("deep chain", chain)
    chain[-1] = ("T9999", 10000, "T9998")
    check("deep cycle", chain, ["T9998", "T9999"])
    print("ACCEPTANCE_OK")
