"""Durable single-ledger release/claim interlock.

Only the trusted host release controller changes the gate. The API checks it in
the same SQLite write transaction that creates a worker lease. No timer may
reopen a crashed release automatically.
"""

from contextlib import closing
from pathlib import Path
import re
import sqlite3

PROTOCOL = 1


def init(q):
    q(
        """create table if not exists release_admission(
           singleton integer primary key check(singleton=1),
           protocol integer not null,digest text)"""
    )
    q("insert or ignore into release_admission values(1,?,null)", (PROTOCOL,))
    if q("select protocol from release_admission where singleton=1").fetchone()[0] != PROTOCOL:
        raise RuntimeError("Unsupported release admission protocol")


def gate(q):
    try:
        row = q("select protocol,digest from release_admission where singleton=1").fetchone()
    except sqlite3.OperationalError:
        raise ValueError("Running API does not support release admission") from None
    if not row or row[0] != PROTOCOL:
        raise ValueError("Unsupported release admission protocol")
    return row[1]


def view(q):
    return {"protocol": PROTOCOL, "closed": gate(q) is not None}


def read(data: Path):
    with closing(sqlite3.connect((data / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
        return gate(db.execute)


def set_gate(data: Path, digest: str, *, close: bool, resume=False):
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Invalid release admission digest")
    with closing(
        sqlite3.connect((data / "state.db").as_uri() + "?mode=rw", uri=True, timeout=10)
    ) as db:
        with db:
            db.execute("begin immediate")
            held = gate(db.execute)
            if close:
                if held is not None and (held != digest or not resume):
                    raise ValueError("Another or interrupted release holds admission")
            elif held != digest:
                raise ValueError("Release does not hold admission")
            if db.execute("select 1 from runs where lease is not null limit 1").fetchone():
                raise ValueError("Active lease")
            db.execute("update release_admission set digest=? where singleton=1",
                       (digest if close else None,))
