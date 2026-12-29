"""Small, offline gate transcripts. No real Docker or model requests."""

import hashlib
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

import gate_logs
import module_edit
import project_edit
import web_cases
import web_edit

TEST_FLAGS = ["--rm", "--pull=never", "--network=none", "--read-only", "dummy"]


@pytest.fixture
def local(tmp_path, monkeypatch):
    """Map the container CLI to an ordinary, short-lived local Python child."""
    state = SimpleNamespace(code="", calls=[], cleanup=[], processes=[])
    monkeypatch.setattr(gate_logs, "MAX_BYTES", 128)

    def create(command, **options):
        assert command[:4] == ["docker", "run", "--log-driver=none", "--name"]
        assert re.fullmatch("runloom-(check|project|module)-[0-9a-f]{32}", command[4])
        assert {"--rm", "--pull=never", "--network=none", "--read-only"} <= set(command)
        assert options["start_new_session"] and options["stdin"] == subprocess.DEVNULL
        state.calls.append(command)
        proc = subprocess.Popen([sys.executable, "-c", state.code], **options)
        state.processes.append(proc)
        return proc

    def remove(command, **options):
        assert command == ["docker", "rm", "-f", state.calls[-1][4]]
        assert options["stdout"] == options["stderr"] == subprocess.DEVNULL
        assert options["timeout"] == gate_logs.CLEANUP_SECONDS
        state.cleanup.append(command[3])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(
        gate_logs,
        "subprocess",
        SimpleNamespace(
            Popen=create,
            run=remove,
            PIPE=subprocess.PIPE,
            DEVNULL=subprocess.DEVNULL,
            STDOUT=subprocess.STDOUT,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    return state


def adapter(kind, tmp_path, log):
    if kind == "project":
        return project_edit.gate({"money.py": "pass"}, "fixture", b"test", log)
    if kind == "module":
        return module_edit.gate(
            "pass", {"module": "x.py", "image": "fixture"}, b"test", log
        )
    return web_cases.gate(tmp_path, log)


@pytest.mark.parametrize("kind", ["project", "module", "check"])
@pytest.mark.parametrize("size", [127, 128, 129])
def test_combined_output_boundary_and_digest(tmp_path, local, kind, size):
    end = b"# tests 1\r\n# pass 1\r\n" if kind == "check" else b"ACCEPTANCE_OK\n"
    raw = b"x" * (size - len(end) - 1) + b"\n" + end
    local.code = f"import os; os.write(1, {raw[:64]!r}); os.write(2, {raw[64:]!r})"
    log = tmp_path / "gate.log"
    log.write_bytes(end)  # a stale success must not survive a rejected retry
    if size > 128:
        with pytest.raises(ValueError, match="exceeds 128 bytes"):
            adapter(kind, tmp_path, log)
        assert log.read_bytes() == b"" and len(local.cleanup) == 1
    else:
        result = adapter(kind, tmp_path, log)
        assert not local.cleanup and log.read_bytes() == raw
        digest = hashlib.sha256(raw).hexdigest()
        if kind == "check":
            assert result == 1 and digest in web_cases.evidence(log)
        else:
            assert (result["log_sha256"] if kind == "project" else result) == digest
    assert len(local.processes) == 1 and local.processes[0].returncode is not None


@pytest.mark.parametrize("close", [True, False])
def test_timeout_covers_pipe_and_wait(tmp_path, local, close):
    local.code = (
        "import os,time\n"
        + ("os.close(1); os.close(2)\n" if close else "")
        + "time.sleep(2)"
    )
    log = tmp_path / "timeout.log"
    with pytest.raises(ValueError, match="timed out"):
        gate_logs.run(TEST_FLAGS, log, timeout=0.2, docker="module")
    assert len(local.cleanup) == 1 and local.processes[0].returncode is not None
    assert not log.read_bytes()


def test_limit_aborts_before_eof_and_preserves_no_false_pass(tmp_path, local, capsys):
    local.code = "import os,time; os.write(2,b'private'+b'x'*130); time.sleep(2)"
    with pytest.raises(ValueError, match="exceeds") as err:
        gate_logs.run(TEST_FLAGS, tmp_path / "output.log", timeout=1, docker="project")
    assert local.processes[0].returncode < 0 and len(local.cleanup) == 1
    assert "private" not in str(err.value)
    assert capsys.readouterr() == ("", "")


def test_complete_failed_log_still_available_for_review(tmp_path, local):
    local.code = "import sys; print('not ok 1 - f boundary regression\\nERR_ASSERTION\\n# fail 1');sys.exit(1)"
    (tmp_path / "web").mkdir()
    log = tmp_path / "test.tap"
    setting = {
        "module": "fixture",
        "function": "f",
        "review_cases": [{"args": [1], "expected": 1}],
    }
    assert web_edit.acceptance(tmp_path, setting, log) is False
    assert not local.cleanup and "ERR_ASSERTION" in gate_logs.text(log)
    local.code = "import os; os.write(1,b'x'*129)"
    with pytest.raises(ValueError, match="exceeds 128"):
        web_edit.acceptance(tmp_path, setting, log)
    assert log.read_bytes() == b""


def test_oversized_history_rejected_before_read(tmp_path, monkeypatch):
    assert gate_logs.MAX_BYTES == 1024**2
    path = tmp_path / "1.tap"
    with path.open("wb") as stream:
        stream.truncate(gate_logs.MAX_BYTES + 1)  # sparse, no payload
    factory = os.fdopen

    def guarded(*a, **kw):
        stream = factory(*a, **kw)
        stream.read = lambda *_: pytest.fail("opened oversized payload for reading")
        return stream

    history = [dict(verdict="PASS", phase="review", report="1.tap SHA256 " + "a" * 64)]
    with monkeypatch.context() as m:
        m.setattr(os, "fdopen", guarded)
        with pytest.raises(ValueError, match="exceeds 1048576"):
            web_cases.evidence(path)
        with pytest.raises(ValueError, match="exceeds 1048576"):
            web_cases.prior_records(tmp_path, history, "baseline")


def test_growing_log_and_symlinks(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.write_bytes(b"12345")
    monkeypatch.setattr(gate_logs, "MAX_BYTES", 4)
    with monkeypatch.context() as m:
        m.setattr(os, "fstat", lambda fd: SimpleNamespace(st_size=2, st_mode=0o100600))
        with pytest.raises(ValueError, match="exceeds 4 bytes"):
            gate_logs.read(target)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(OSError):
        gate_logs.read(link)
    with pytest.raises(ValueError, match="regular"):
        gate_logs.run(["unused"], link, timeout=1)
    assert target.read_bytes() == b"12345"


def test_collector_rejects_before_upload(tmp_path, monkeypatch):
    calls = []

    def git(args, **kw):
        calls.append(args[4])
        if args[4] == "add":
            test = Path(args[6]) / "web" / "f.test.mjs"
            test.parent.mkdir(parents=True)
            test.touch()

    def limit(args, log, **opts):
        assert args[:3] == ["node", "--test", "--test-reporter=tap"]
        assert opts["timeout"] == 180 and log.suffix == ".tap"
        raise ValueError("exceeds cap")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(subprocess, "check_output", lambda *_a, **_kw: "c" * 40)
    monkeypatch.setattr(subprocess, "run", git)
    monkeypatch.setattr(gate_logs, "run", limit)
    monkeypatch.setattr(sys, "argv", ["check_web.py", str(tmp_path)])
    with pytest.raises(ValueError, match="exceeds cap"):
        runpy.run_path(str(Path(__file__).with_name("check_web.py")))
    assert calls == ["add", "remove"]


def test_cleanup_error_preserves_gate_error(tmp_path, local, monkeypatch):
    local.code = "import os; os.write(1,b'X'*129)"

    def unavailable(cmd, **options):
        raise subprocess.TimeoutExpired(cmd, options["timeout"])

    monkeypatch.setattr(gate_logs.subprocess, "run", unavailable)
    with pytest.raises(ValueError, match="exceeds 128 bytes: .*; cleanup unconfirmed"):
        adapter("module", tmp_path, tmp_path / "test.log")
    assert local.processes[0].returncode is not None


def test_oversize_prior_evidence_cannot_authorize_retry(tmp_path, monkeypatch):
    import test_self_evidence

    cfg, _, folder, grant = test_self_evidence.prior.__wrapped__(tmp_path, monkeypatch)
    with (folder / "3.acceptance.log").open("wb") as f:
        f.truncate(gate_logs.MAX_BYTES + 1)
    with pytest.raises(ValueError, match="exceeds 1048576 bytes"):
        test_self_evidence.attach(tmp_path, cfg, grant)
    assert "evidence_retry_grants" not in cfg


def test_oversize_prior_log_stops_packet_before_git(tmp_path):
    from contextlib import closing
    import json
    import sqlite3
    import prepare_change

    job = "abc123456789"
    root = tmp_path / job
    root.mkdir()
    db = tmp_path / "state.db"
    proof = json.dumps({"acceptance": {"log_sha256": "a" * 64}})
    report = "执行机验收记录 " + proof
    event = dict(phase="evidence", model="fixture", verdict="PASS", report=report)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript("""
            create table tasks(id,run);
            create table runs(id,history);
            create table goals(id,plan);
            create table issue_feed(repo,number,status,revision,approved_revision,goal);
            create table decisions(run,target,choice);
            create table captures(run,n,digest,signal);
            insert into goals values('g','[{"task":"task"}]');
            insert into issue_feed values('fixture',1,'open','1','1','g');
        """)
        conn.execute("insert into tasks values('task',?)", (job,))
        conn.execute("insert into runs values(?,?)", (job, json.dumps([event])))
        conn.execute("insert into decisions values(?,'done',null)", (job,))
        conn.execute(
            "insert into captures values(?,1,?,'PASS')",
            (job, hashlib.sha256(report.encode()).hexdigest()),
        )
    (root / "1-evidence.md").write_text(report)
    (root / "1.proof.json").write_text(proof)
    with (root / "1.acceptance.log").open("wb") as f:
        f.truncate(gate_logs.MAX_BYTES + 1)
    out = tmp_path / "result.zip"
    with pytest.raises(ValueError, match="exceeds 1048576 bytes"):
        prepare_change.packet(db, tmp_path, job, out)
    assert not out.exists()



def test_absent_owned_container_after_auto_remove_is_confirmed(tmp_path, local, monkeypatch):
    local.code = "import os; os.write(1,b'X'*129)"
    seen = []

    def docker(cmd, **kw):
        seen.append(cmd)
        if cmd[1] == "rm":
            return SimpleNamespace(returncode=1)
        assert cmd == ["docker", "ps", "-aq", "--filter", f"name=^/{local.calls[-1][4]}$"]
        return SimpleNamespace(returncode=0, stdout=b"")

    monkeypatch.setattr(gate_logs.subprocess, "run", docker)
    with pytest.raises(ValueError, match="exceeds 128 bytes") as err:
        adapter("module", tmp_path, tmp_path / "test.log")
    assert "cleanup unconfirmed" not in str(err.value)
    assert len(seen) == 2


def test_present_owned_container_reports_unconfirmed_cleanup(tmp_path, local, monkeypatch):
    local.code = "import os; os.write(2,b'X'*129)"

    def docker(cmd, **kw):
        return SimpleNamespace(returncode=1) if cmd[1] == "rm" else SimpleNamespace(returncode=0, stdout=b"abc123")

    monkeypatch.setattr(gate_logs.subprocess, "run", docker)
    with pytest.raises(ValueError, match="exceeds 128 bytes: .*; cleanup unconfirmed"):
        adapter("module", tmp_path, tmp_path / "test.log")


def test_repeated_tap_summary_rejected_before_transport(tmp_path):
    path = tmp_path / "oversize-summary.tap"
    path.write_bytes(b"# pass 102\n" * 24555)
    assert 262144 < path.stat().st_size <= gate_logs.MAX_BYTES
    with pytest.raises(ValueError, match="Duplicate TAP summary"):
        web_cases.evidence(path)


def test_tap_summary_bound_unique_and_strict(tmp_path):
    raw = b"# tests 1\n# pass 1\n# fail 0\n# duration_ms 0.0123\n"
    assert gate_logs.tap_stats(raw)["duration_ms"] == "0.0123"
    with pytest.raises(ValueError, match="Invalid TAP"):
        gate_logs.tap_stats(b"# pass " + b"9" * 100 + b"\n")
    with pytest.raises(ValueError, match="Invalid TAP"):
        gate_logs.tap_stats(b"# tests 1.1\n")
    assert gate_logs.tap_stats(b"    # tests 100\n# tests 1\n")["tests"] == "1"
