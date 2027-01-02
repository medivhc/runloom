"""Desensitized history verification and approved import."""

from datetime import datetime, timezone
import hashlib
import json
import sqlite3

import pytest
import migrate_history


def sample():
    t0 = "2026-12-01T00:00:00+00:00"
    t1 = "2026-12-01T00:01:00+00:00"
    history = [
        {
            "phase": "develop", "verdict": "PASS", "started": t0, "at": t1,
            "model": "demo", "report": "legacy report",
        }
    ]
    report_hash = hashlib.sha256(b"legacy report").hexdigest()
    export = {
        "desensitized": True,
        "projects": [{"name": "core", "paused": False, "worker": "legacy", "version": 1}],
        "tasks": [
            {
                "id": "old-task-1", "title": "legacy task", "project": "core",
                "grade": "S", "eta": 10, "dep": None, "status": "done",
                "created": t0,
            }
        ],
        "runs": [
            {
                "id": "old-run-1", "task": "old-task-1", "phase": "develop",
                "worker": "legacy", "started": t0, "history": history,
            }
        ],
        "evidence": [
            {
                "run": "old-run-1", "n": 1, "phase": "develop", "signal": "PASS",
                "at": t1, "digest": report_hash,
            }
        ],
    }
    return export


def replica(path, export):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        create table projects(name text primary key, paused integer, worker text, version integer);
        create table tasks(id text primary key, title, project, grade, eta, dep, status, created, run);
        create table runs(id text primary key, task, phase, worker, lease, started, history);
        create table captures(run text, n integer, phase text, signal text, at text, digest text);
        """
    )
    for p in export["projects"]:
        conn.execute("insert into projects values(?,?,?,?)",
                     (p["name"], int(p["paused"]), p["worker"], p["version"]))
    for t in export["tasks"]:
        conn.execute("insert into tasks values(?,?,?,?,?,?,?,?,?)",
                     (t["id"], t["title"], t["project"], t["grade"], t["eta"],
                      t["dep"], t["status"], t["created"], t["run"] if "run" in t else None))
    for r in export["runs"]:
        conn.execute("insert into runs values(?,?,?,?,?,?,?)",
                     (r["id"], r["task"], r["phase"], r["worker"], None,
                      r["started"], json.dumps(r["history"])))
    for e in export["evidence"]:
        conn.execute("insert into captures values(?,?,?,?,?,?)",
                     (e["run"], e["n"], e["phase"], e["signal"], e["at"], e["digest"]))
    conn.commit()
    return conn


def test_verify_and_apply_with_replica(tmp_path):
    export = sample()
    old = tmp_path / "old.db"
    conn = replica(old, export)
    conn.close()
    manifest, data = migrate_history.verify(export, old)
    assert manifest["counts"] == {
        "projects": 1, "tasks": 1, "runs": 1, "captures": 1,
    }
    assert manifest["replica"]["times"]["tasks"] == [
        "2026-12-01T00:00:00+00:00", "2026-12-01T00:00:00+00:00",
    ]
    assert manifest["source_digest"]
    mapped_task = manifest["mapping"]["tasks"]["old-task-1"]
    assert mapped_task == data["tasks"][manifest["mapping"]["tasks"]["old-task-1"]]["id"]
    target = tmp_path / "new.db"
    with pytest.raises(migrate_history.MigrationError, match="批准摘要"):
        migrate_history.apply(export, old, target, "wrong")
    assert not target.exists()
    done = migrate_history.apply(export, old, target, manifest["source_digest"])
    assert done["counts"] == manifest["counts"]
    with sqlite3.connect(target) as db:
        assert db.execute("select title from tasks").fetchone()[0] == "legacy task"
        history = json.loads(db.execute("select history from runs").fetchone()[0])
        assert history[0]["report"] == "legacy report"
        assert db.execute("select count(*) from captures").fetchone()[0] == 1
    with pytest.raises(migrate_history.MigrationError, match="非空"):
        migrate_history.apply(export, old, target, manifest["source_digest"])


def test_replica_mismatch_and_unsafe_export_rejected(tmp_path):
    export = sample()
    old = tmp_path / "old.db"
    conn = replica(old, export)
    conn.close()
    bad = tmp_path / "bad.db"
    conn = replica(bad, export)
    conn.execute("delete from tasks")
    conn.commit()
    conn.close()
    with pytest.raises(migrate_history.MigrationError, match="数量"):
        migrate_history.verify(export, bad)

    time_db = tmp_path / "time.db"
    conn = replica(time_db, export)
    conn.execute("update tasks set created='2026-12-02T00:00:00+00:00'")
    conn.commit()
    conn.close()
    with pytest.raises(migrate_history.MigrationError, match="时间范围"):
        migrate_history.verify(export, time_db)

    ref_db = tmp_path / "ref.db"
    conn = replica(ref_db, export)
    conn.execute("update tasks set project='ghost'")
    conn.commit()
    conn.close()
    with pytest.raises(migrate_history.MigrationError, match="无项目任务"):
        migrate_history.verify(export, ref_db)

    secret = sample()
    secret["tasks"][0]["title"] = "leak token=abcdef123456"
    with pytest.raises(migrate_history.MigrationError, match="敏感"):
        migrate_history.verify(secret, old)
    bad_digest = sample()
    bad_digest["evidence"][0]["digest"] = "0" * 64
    with pytest.raises(migrate_history.MigrationError, match="摘要"):
        migrate_history.normalize(bad_digest)


def test_cli_requires_approval_and_writes_manifest(tmp_path, capsys):
    export = sample()
    old = tmp_path / "old.db"
    conn = replica(old, export)
    conn.close()
    source = tmp_path / "export.json"
    source.write_text(json.dumps(export, ensure_ascii=False))
    manifest = tmp_path / "manifest.json"
    assert migrate_history.main([
        "--source", str(source), "--replica", str(old),
        "--manifest", str(manifest),
    ]) == 0
    data = json.loads(manifest.read_text())
    assert migrate_history.main([
        "--source", str(source), "--replica", str(old),
        "--target", str(tmp_path / "t.db"), "--apply",
    ]) == 1
    assert "approve" in capsys.readouterr().err
    assert migrate_history.main([
        "--source", str(source), "--replica", str(old),
        "--target", str(tmp_path / "t.db"),
        "--approve", data["source_digest"], "--apply",
    ]) == 0
