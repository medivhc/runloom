"""No live switch. Exercise the real snapshot, approval, journal and monitor paths."""

import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest

import release_pilot as release
import release_admission
import verify_endurance as endurance

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64


@pytest.fixture
def lab(tmp_path, monkeypatch):
    data = tmp_path / "pilot"
    data.mkdir()
    (data / "team.json").write_text(json.dumps({"owner": "local-fixture"}))
    with sqlite3.connect(data / "state.db") as db:
        db.executescript("""
        create table runs(lease text);
        create table agents(name text,seen real);
        create table operators(name text,seen text);
        create table decisions(choice text);
        insert into decisions values(null);
        """)
        release_admission.init(db.execute)
        db.execute("insert into agents values('worker',?)", (time.time(),))
        db.execute(
            "insert into operators values('coordinator',?)",
            (datetime.now(timezone.utc).isoformat(),),
        )
    db.close()
    folder = tmp_path / "candidate"
    monkeypatch.setattr(release, "identity", lambda *a, **kw: OLD)
    monkeypatch.setattr(release, "config_hash", lambda data: "fixed")
    monkeypatch.setattr(release, "check_image", lambda _: None)
    monkeypatch.setattr(release, "test_candidate", lambda _: None)
    monkeypatch.setattr(
        release, "verify_api_admission",
        lambda closed: assert_gate(data, closed),
    )
    monkeypatch.setattr(release.getpass, "getpass", lambda _: "local-fixture")
    monkeypatch.setattr(
        release, "docker", lambda *a, **kw: pytest.fail("unexpected Docker call")
    )
    digest = release.stage(folder, NEW, data)
    return folder, data, digest


def assert_gate(data, closed):
    assert (release_admission.read(data) is not None) == closed


def events(folder):
    return [
        json.loads(row)["event"]
        for row in (folder / "events.jsonl").read_text().splitlines()
    ]


def test_approval_rejects_drift_missing_owner_and_active_work(lab, monkeypatch):
    folder, data, digest = lab
    with pytest.raises(ValueError, match="digest"):
        release.apply(folder, data, "wrong")
    with monkeypatch.context() as drift:
        drift.setattr(release, "config_hash", lambda data: "changed")
        with pytest.raises(ValueError, match="configuration"):
            release.apply(*lab)
    with monkeypatch.context() as changed:
        changed.setattr(release.getpass, "getpass", lambda _: "member")
        with pytest.raises(PermissionError):
            release.apply(*lab)
    with release.maintenance(data), pytest.raises(BlockingIOError):
        release.apply(*lab)
    with sqlite3.connect(data / "state.db") as db:
        db.execute("insert into runs values('active')")
    db.close()
    with pytest.raises(ValueError, match="lease"):
        release.apply(*lab)
    assert events(folder) == ["preflight", "staged"]


def test_approved_rollout_and_owner_rollback(lab, monkeypatch):
    folder, data, digest = lab
    actions = []
    monkeypatch.setattr(release, "switch", lambda f, image, d: actions.append(image))
    release.apply(*lab)
    assert events(folder)[-3:] == ["approved", "healthy", "admission_opened"]
    with sqlite3.connect(folder / "before.db") as db:
        assert (
            db.execute(
                "select count(*) from decisions where choice is null"
            ).fetchone()[0]
            == 1
        )
    db.close()
    with pytest.raises(FileExistsError):
        release.apply(*lab)
    with sqlite3.connect(data / "state.db") as db:
        db.execute("insert into runs values('pending')")
    with pytest.raises(ValueError, match="lease"):
        release.apply(*lab, rollback=True)
    with db:
        db.execute("delete from runs")
    db.close()
    release.apply(*lab, rollback=True)
    assert actions == [NEW, OLD]
    assert events(folder)[-3:] == ["owner_rollback", "rolled_back", "admission_opened"]
    assert "local-fixture" not in (folder / "events.jsonl").read_text()


@pytest.mark.parametrize("fails_twice", [True, False])
def test_health_failure_reinstates_exact_image(lab, monkeypatch, fails_twice):
    folder, data, digest = lab
    actions = []

    def switch(f, image, d):
        actions.append(image)
        if fails_twice or image == NEW:
            raise TimeoutError

    monkeypatch.setattr(release, "switch", switch)
    with pytest.raises(TimeoutError):
        release.apply(*lab)
    assert actions == [NEW, OLD]
    if fails_twice:
        assert events(folder)[-2:] == ["switch_failed", "rollback_failed"]
        assert release_admission.read(data) == digest
    else:
        assert events(folder)[-3:] == ["switch_failed", "rolled_back", "admission_opened"]
        assert release_admission.read(data) is None


def test_persisted_health_and_outage(lab, monkeypatch):
    folder, data, _ = lab
    output = folder / "probe.jsonl"
    monkeypatch.setattr(endurance, "http_probe", lambda port: None)
    report = endurance.observe(output, data / "state.db", 8080, 0, 60)
    assert report["samples"] == 1 and not report["passed_24h"]
    row = json.loads(output.read_text())
    assert row["ok"] and row["pending"] == 1
    with sqlite3.connect(data / "state.db") as db:
        db.execute("update agents set seen=seen-40")
    db.close()
    with output.open("ab") as stream:
        stream.write(b'{"partial":')
    result = endurance.observe(output, data / "state.db", 8080, 0, 60)
    assert result["failures"] == 2 and result["samples"] == 3
    assert "local-fixture" not in output.read_text()


def test_simulated_windows_require_continuity(tmp_path):
    out = tmp_path / "time.jsonl"
    with out.open("w") as stream:
        for i in range(4321):
            print(
                json.dumps(dict(at=i * 60, interval=60, target="mock", ok=True)),
                file=stream,
            )
    assert endurance.summary(out)["passed_72h"]
    rows = out.read_text().splitlines()
    del rows[2000]
    out.write_text("\n".join(rows))
    result = endurance.summary(out)
    assert result["gaps"] == 1 and result["passed_24h"] and not result["passed_72h"]
