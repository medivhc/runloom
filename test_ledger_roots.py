"""Two real SQLite worker bindings, synthetic reports and isolated restore roots."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

import ledger
from verify_restore import rehearse


@pytest.fixture
def split(tmp_path):
    db = tmp_path / "state.db"
    a, b = tmp_path / "default", tmp_path / "研发 记录=2"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript("""
            create table tasks(id primary key, grade, status, dep, run);
            create table runs(id primary key, task, phase, worker, lease, started, history);
            create table decisions(run, choice);
            create table captures(run, n, phase, signal, digest, at);
            create table queue_order(id primary key, pos);
        """)
        for tag, actor, directory in [("a", "worker", a), ("b", "worker:runloom", b)]:
            folder = directory / tag
            folder.mkdir(parents=True)
            (folder / "TASK.md").write_text("Task " + tag)
            report = "Evidence " + tag
            (folder / "1-develop-report.md").write_text(report)
            now = "2026-01-01T00:00:00+00:00"
            event = dict(
                phase="develop",
                verdict="PASS",
                report=report,
                session=tag,
                started=now,
                at=now,
            )
            conn.execute("insert into tasks values(?,'S','done',null,?)", (tag, tag))
            conn.execute(
                "insert into runs values(?,?,'done',?,null,null,?)",
                (tag, tag, actor, json.dumps([event])),
            )
            conn.execute(
                "insert into captures values(?,1,'develop','PASS',?,?)",
                (tag, hashlib.sha256(report.encode()).hexdigest(), now),
            )
    return db, a, b


def cli(script, db, *args):
    return subprocess.run(
        [sys.executable, str(Path(__file__).with_name(script)), "--db", str(db), *args],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_legacy_and_multi_root_routing(split):
    db, a, b = split
    before = db.read_bytes()
    legacy = ledger.verify(db, a)
    assert not legacy["ok"] and len(legacy["evidence"]) == 1
    assert "worker" not in legacy["evidence"][0]
    roots = {"worker:runloom": b}
    checked = ledger.verify(db, a, worker_roots=roots)
    assert checked["ok"] and {r["worker"]: r["run"] for r in checked["evidence"]} == {
        "worker": "a",
        "worker:runloom": "b",
    }
    assert ledger.verify(db, None, worker_roots={"worker": a, **roots}) == checked
    p = cli("ledger.py", db, "--runs", a, "--worker-runs", f"worker:runloom={b}")
    assert p.returncode == 0 and json.loads(p.stdout) == checked
    assert db.read_bytes() == before


def test_never_borrow_same_run_from_another_worker(split):
    db, a, b = split
    roots = {"worker:runloom": b}
    (b / "b").rename(a / "b")
    assert ledger.verify(db, a)["ok"]  # older aggregate archive
    checked = ledger.verify(db, a, worker_roots=roots)
    assert not checked["ok"] and [e["run"] for e in checked["evidence"]] == ["a"]
    wrong = b / "b"
    wrong.mkdir()
    (wrong / "TASK.md").write_text("Task b")
    (wrong / "1-develop-report.md").write_text("Evidence a")
    mismatch = ledger.verify(db, a, worker_roots=roots)
    assert "b/1 file mismatch" in mismatch["errors"]
    with pytest.raises(ValueError, match="file mismatch"):
        rehearse(db, a, worker_roots=roots)


def test_moved_reports_and_changed_binding_disagree_with_history(split):
    db, a, b = split
    roots = {"worker:runloom": b}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("update runs set history=json_set(history,'$[0].by',worker)")
    assert ledger.verify(db, a, worker_roots=roots)["ok"]
    (b / "b").rename(a / "b")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("update runs set worker='worker' where id='b'")
    before = db.read_bytes()
    report = ledger.verify(db, a, worker_roots=roots)
    assert not report["ok"] and "b/1 worker mismatch" in report["errors"]
    assert [e["run"] for e in report["evidence"]] == ["a"]
    with pytest.raises(ValueError, match="b/1 worker mismatch"):
        rehearse(db, a, worker_roots=roots)
    assert ledger.verify(db, a)["ok"]  # A flat legacy archive makes no ownership claim.
    assert db.read_bytes() == before


@pytest.mark.parametrize("author", ["worker", None, ""])
def test_check_every_recorded_author_before_reading_files(split, author):
    db, a, b = split
    roots = {"worker:runloom": b}
    with closing(sqlite3.connect(db)) as conn, conn:
        event = json.loads(
            conn.execute("select history from runs where id='b'").fetchone()[0]
        )[0]
        history = [event, dict(event, by=author, session="retry")]
        conn.execute("update runs set history=? where id='b'", (json.dumps(history),))
    report = ledger.verify(db, a, worker_roots=roots)
    assert report["errors"] == ["b/2 worker mismatch"]
    with pytest.raises(ValueError, match="b/2 worker mismatch"):
        rehearse(db, a, worker_roots=roots)


def test_retry_without_history_can_change_worker(split):
    db, a, b = split
    roots = {"worker:runloom": b}
    (b / "b").rename(a / "b")
    (a / "b" / "1-develop-report.md").unlink()
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("delete from captures where run='b'")
        conn.execute("update tasks set status='running' where id='b'")
        conn.execute(
            """update runs set worker='worker', phase='develop', history='[]',
               lease='valid', started='2026-01-02T00:00:00+00:00' where id='b'"""
        )
    assert ledger.verify(db, a, worker_roots=roots)["ok"]
    with pytest.raises(ValueError, match="lease"):
        rehearse(db, a, worker_roots=roots)


@pytest.mark.parametrize("lease", ["", " ", 0, b""])
def test_invalid_non_null_lease_is_active_but_malformed(split, lease):
    db, a, b = split
    roots = {"worker:runloom": b}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("update tasks set status='running' where id='b'")
        conn.execute(
            """update runs set phase='review', lease=?,
               started='2026-01-02T00:00:00+00:00' where id='b'""",
            (lease,),
        )
        count = conn.execute(
            "select count(*) from runs where lease is not null"
        ).fetchone()[0]
        assert count == 1
    before = db.read_bytes()
    assert "b lease" in ledger.verify(db, a, worker_roots=roots)["errors"]
    with pytest.raises(ValueError, match="lease"):
        rehearse(db, a, worker_roots=roots)
    assert db.read_bytes() == before


def test_missing_and_ambiguous_bindings(split, tmp_path):
    db, a, b = split
    alias = tmp_path / "alias"
    alias.symlink_to(a, target_is_directory=True)
    for roots in (
        {},
        {"worker:other": b},
        {"worker": b},
        {"worker:runloom": a},
        {"worker:runloom": alias},
        {"worker:runloom": a / "a"},
        {"worker:runloom": db},
        {"worker:runloom": tmp_path / "absent"},
        {"worker:": b},
        {"worker:../x": b},
        {"owner": b},
    ):
        result = ledger.verify(db, a, worker_roots=roots)
        assert not result["ok"] and result["errors"], roots
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize("script", ["ledger.py", "verify_restore.py"])
def test_cli_rejects_duplicate_or_malformed_roots(split, script):
    db, a, b = split
    assert cli(script, db, "--runs", "").returncode == 2
    for options in [
        ["--runs", b],
        ["--worker-runs", f"worker={b}"],
        ["--worker-runs", "unknown"],
        ["--worker-runs", "worker:b="],
        ["--worker-runs", f"worker:b={a}", "--worker-runs", f"worker:b={b}"],
    ]:
        p = cli(script, db, "--runs", a, *options)
        assert p.returncode and "Traceback" not in p.stderr, (options, p.stderr)


@pytest.mark.parametrize("name", ["", "TASK.md", "1-develop-report.md"])
def test_nested_symlink_rejected(split, name):
    db, a, b = split
    original = b / "b" / name
    outside = a / "outside"
    original.rename(outside)
    original.symlink_to(outside, target_is_directory=not name)
    roots = {"worker:runloom": b}
    result = ledger.verify(db, a, worker_roots=roots)
    assert not result["ok"]
    with pytest.raises(ValueError, match="unsafe"):
        rehearse(db, a, worker_roots=roots)


def test_restore_separate_roots_read_only(split):
    db, a, b = split
    before = db.read_bytes()

    def files():
        return {p: p.read_bytes() for x in (a, b) for p in x.rglob("*") if p.is_file()}

    original = files()
    result = rehearse(db, a, worker_roots={"worker:runloom": b})
    assert result["ok"] and result["reports"] == 2 and result["runs"] == 2
    p = cli(
        "verify_restore.py",
        db,
        "--worker-runs",
        f"worker={a}",
        "--worker-runs",
        f"worker:runloom={b}",
    )
    assert p.returncode == 0 and json.loads(p.stdout) == result
    assert db.read_bytes() == before and files() == original


def test_copy_replacement_is_not_silently_accepted(split, monkeypatch):
    import shutil

    db, a, b = split
    original = shutil.copyfileobj

    def copy_then_swap(source, target):
        original(source, target)
        if str(target.name).endswith("TASK.md"):
            old = a / "a" / "TASK.md"
            replacement = a / "replacement"
            replacement.write_text("swapped")
            replacement.replace(old)

    monkeypatch.setattr(shutil, "copyfileobj", copy_then_swap)
    with pytest.raises(ValueError, match="Evidence changed"):
        rehearse(db, a, worker_roots={"worker:runloom": b})


def test_legacy_schema_and_bad_worker_root_types(split):
    db, a, b = split
    (b / "b").rename(a / "b")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("alter table runs drop column worker")
    assert rehearse(db, a)["ok"]
    assert ledger.verify(db, a)["ok"]
    assert "unmapped worker" in str(
        ledger.verify(db, a, worker_roots={"worker:runloom": b})["errors"]
    )
    for bad in [True, [(1, 2)], {"worker:runloom": " "}]:
        assert not ledger.verify(db, a, worker_roots=bad)["ok"]


def test_non_file_and_unknown_phase(split):
    db, a, b = split
    path = b / "b" / "1-develop-report.md"
    path.rename(b / "saved")
    path.mkdir()
    roots = {"worker": a, "worker:runloom": b}
    assert not ledger.verify(db, worker_roots=roots)["ok"]
    with pytest.raises(ValueError, match="unsafe"):
        rehearse(db, worker_roots=roots)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "update runs set history=? where id='b'",
            (json.dumps([{"phase": "../bad"}]),),
        )
    with pytest.raises(ValueError, match="invalid evidence history"):
        rehearse(db, worker_roots=roots)


def test_queue_cycle_across_states_preserves_worker_checks(split):
    db, a, b = split
    roots = {"worker:runloom": b}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("insert into tasks values('q','S','queued','b',null)")
        conn.execute("insert into queue_order values('q',1)")
        conn.execute("update tasks set dep='q' where id='b'")
    before = db.read_bytes()
    checked = ledger.verify(db, a, worker_roots=roots)
    assert not checked["ok"]
    assert len(checked["evidence"]) == 2
    assert any("dependency cycle" in e for e in checked["errors"])
    with pytest.raises(ValueError, match="dependency cycle"):
        rehearse(db, a, worker_roots=roots)
    (b / "b" / "1-develop-report.md").write_text("changed")
    errors = ledger.verify(db, a, worker_roots=roots)["errors"]
    assert any("dependency cycle" in e for e in errors)
    assert "b/1 file mismatch" in errors
    assert db.read_bytes() == before
