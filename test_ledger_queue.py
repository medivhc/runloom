"""Read-only ledger checks on synthetic SQLite queues, without an API or worker."""

from contextlib import closing
from itertools import product
import sqlite3

import pytest

import ledger


def populate(conn, records):
    # Match the untyped position and dependency columns in app.py.
    conn.executescript("""
        create table queue_order(id primary key, pos);
        create table tasks(id primary key, dep, grade, status, run);
        create table runs(id primary key);
    """)
    conn.executemany(
        "insert into queue_order values(?,?)", ((i, p) for i, p, _ in records)
    )
    conn.executemany(
        "insert into tasks values(?,?,'S','queued',null)",
        ((i, d) for i, _, d in records),
    )


@pytest.mark.parametrize("pos", [None, 0, -1, 1.0, 1.25, "1", b"1"])
def test_position_must_be_a_positive_stored_integer(tmp_path, pos):
    db = tmp_path / "state.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        populate(conn, [("bad", pos, None)])
    report = ledger.verify(db, tmp_path)
    assert not report["ok"]
    assert report["errors"] == ["queue_order invalid position for bad"]


def test_duplicates_and_missing_membership_are_independent(tmp_path):
    db = tmp_path / "state.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        populate(conn, [("one", 9, ""), ("two", 9, "one"), ("other", 11, None)])
        conn.execute("delete from queue_order where id='other'")
    errors = ledger.verify(db, tmp_path)["errors"]
    assert "queue membership" in errors
    assert any("duplicate position" in e and "one" in e and "two" in e for e in errors)


def test_long_chain_tail_and_read_only(tmp_path):
    db = tmp_path / "state.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        populate(
            conn,
            [(str(i), 2 * i + 1, str(i + 1)) for i in range(9999)]
            + [("9999", 20001, None)],
        )
    before = db.read_bytes()
    assert ledger.verify(db, tmp_path)["ok"]
    assert db.read_bytes() == before
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("update tasks set dep='9998' where id='9999'")
    before = db.read_bytes()
    report = ledger.verify(db, tmp_path)
    assert not report["ok"]
    assert report["errors"] in (
        ["dependency cycle involves 9998"],
        ["dependency cycle involves 9999"],
    )
    assert db.read_bytes() == before


def reference(edges):
    """Independent transitive closure, with no implicit zero-length paths."""
    reachable = {(a, b) for a, b in edges.items() if b in edges}
    for via in edges:
        reachable |= {
            (i, j)
            for i in edges
            for j in edges
            if (i, via) in reachable and (via, j) in reachable
        }
    errors = set()
    cycles = set()
    for i, dep in edges.items():
        if dep == "missing":
            errors.add(f"{i} missing dependency")
        elif dep == i:
            errors.add(f"{i} self dependency")
        elif (i, i) in reachable:
            cycles.add(
                frozenset(
                    j for j in edges if (i, j) in reachable and (j, i) in reachable
                )
            )
    return errors, cycles


def test_every_four_task_dependency_graph(tmp_path):
    db = tmp_path / "state.db"
    ids = "ABCD"
    valid = invalid = 0
    with closing(sqlite3.connect(db)) as conn:
        populate(conn, [(i, n, None) for n, i in enumerate(ids, 1)])
        for deps in product((None, "", "missing", *ids), repeat=len(ids)):
            with conn:
                conn.executemany("update tasks set dep=? where id=?", zip(deps, ids))
            expected, cycles = reference(dict(zip(ids, deps)))
            before = db.read_bytes()
            report = ledger.verify(db, tmp_path)
            assert db.read_bytes() == before
            assert report["ok"] == (not expected and not cycles), deps
            if report["ok"]:
                valid += 1
            else:
                invalid += 1
            messages = report["errors"]
            assert expected.issubset(messages), deps
            assert len(messages) == len(expected) + len(cycles), deps
            for cycle in cycles:
                assert any(
                    f"dependency cycle involves {i}" in messages for i in cycle
                ), deps
    assert (valid, invalid) == (432, 1969)
