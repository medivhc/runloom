"""Real local children only, including a fake OpenCode event CLI."""

import fcntl
from io import BytesIO
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

import adapter_io
import go_review
import worker
from test_worker_binding import config


def child(code, *, prompt="", timeout=4):
    return adapter_io.run([sys.executable, "-c", code], input=prompt, timeout=timeout)


@pytest.mark.parametrize("channel", ["stdout", "stderr"])
@pytest.mark.parametrize("count", [127, 128, 129])
def test_byte_ceiling_before_decoding(monkeypatch, channel, count):
    monkeypatch.setattr(adapter_io, channel.upper() + "_BYTES", 128)
    payload = "界" * 42 + "x" * (count - 126)
    code = f"import sys; sys.{channel}.buffer.write({payload.encode()!r})"
    if count > 128:
        with pytest.raises(adapter_io.AdapterError, match=f"{channel}.*128"):
            child(code)
    else:
        result = child(code)
        assert result.returncode == 0 and getattr(result, channel) == payload


def test_large_prompt_and_both_pipes_progress_together():
    # Both streams exceed pipe capacity before the first read of stdin.
    result = child(
        """import sys
sys.stdout.buffer.write(b'a'*200000)
sys.stderr.buffer.write(b'b'*200000)
print(len(sys.stdin.buffer.read()))
sys.exit(7)
""",
        prompt="界" * 200000,
    )
    assert result.returncode == 7
    assert result.stdout == "a" * 200000 + "600000\n"
    assert result.stderr == "b" * 200000
    result = child("import os; os.close(0); print('ok')", prompt="z" * 200000)
    assert result.stdout == "ok\n"


@pytest.mark.parametrize("close", [False, True])
def test_deadline_covers_backpressure_and_post_eof_wait(close):
    code = "import os,time\n"
    if close:
        code += "os.close(0); os.close(1); os.close(2)\n"
    started = time.monotonic()
    with pytest.raises(adapter_io.AdapterError, match="超时"):
        child(code + "time.sleep(8)", prompt="z" * 200000, timeout=0.3)
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("timeout", [-1, 0, True, None, float("inf"), float("nan")])
def test_invalid_deadline_never_starts_a_child(tmp_path, timeout):
    marker = tmp_path / "started"
    with pytest.raises(adapter_io.AdapterError, match="设置"):
        child(f"open({str(marker)!r},'w').close()", timeout=timeout)
    assert not marker.exists()


def wait_for(check):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.025)
    pytest.fail("child lock did not reach expected state")


def unlocked(path):
    with path.open() as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def hold_lock(path):
    return f"""import fcntl,time,os
f = open({str(path)!r},'w')
fcntl.flock(f, fcntl.LOCK_EX)
f.write('ready')
f.flush()
"""


@pytest.mark.parametrize("cause", ["timeout", "overflow"])
def test_exited_leader_does_not_leave_a_descendant(tmp_path, monkeypatch, cause):
    path = tmp_path / "descendant"
    monkeypatch.setattr(adapter_io, "STDERR_BYTES", 1024)
    grandchild = hold_lock(path)
    if cause == "overflow":
        grandchild += "time.sleep(.15); os.write(2,b'x'*1025)\n"
    grandchild += "time.sleep(9)"
    script = (
        f"import subprocess,sys; subprocess.Popen([sys.executable,'-c',{grandchild!r}])"
    )
    with pytest.raises(
        adapter_io.AdapterError, match="超时" if cause == "timeout" else "stderr"
    ):
        child(script, timeout=1.5)
    assert path.read_text() == "ready"
    wait_for(lambda: unlocked(path))


def test_pilot_stop_terminates_active_adapter(tmp_path):
    path = tmp_path / "active"
    code = hold_lock(path) + "time.sleep(10)"
    runner = f"import adapter_io,sys; adapter_io.run([sys.executable,'-c',{code!r}],input='',timeout=30)"
    proc = subprocess.Popen(
        [sys.executable, "-c", runner],
        cwd=Path(__file__).parent,
        start_new_session=True,
    )
    try:
        wait_for(lambda: path.exists() and path.read_text() == "ready")
        assert not unlocked(path)
        os.killpg(proc.pid, signal.SIGTERM)
        assert proc.wait(timeout=4) == 128 + signal.SIGTERM
        wait_for(lambda: unlocked(path))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


@pytest.mark.parametrize("channel", ["stdout", "stderr", "unicode"])
def test_worker_never_commits_or_parses_a_prefix(tmp_path, monkeypatch, channel):
    cfg, repo, _ = config(tmp_path)
    monkeypatch.setattr(adapter_io, "STDOUT_BYTES", 128)
    monkeypatch.setattr(adapter_io, "STDERR_BYTES", 128)
    code = """import os
open('new.txt','w').write('uncommitted')
os.write(1,b'{"verdict":"PASS","report":"private-marker"}'.ljust(128))
"""
    code += {
        "stdout": "os.write(1,b' ')",
        "stderr": "os.write(2,b'x'*129)",
        "unicode": "os.write(2,bytes([255]))",
    }[channel]
    (tmp_path / "fixture.py").write_text(code)
    job = dict(
        task=dict(title="fixture", project="demo", grade="S"),
        run="fixture",
        phase="develop",
        history=[],
        model="dev",
        route_authority="worker-reported",
        lease="test",
    )
    result = worker.execute(job, cfg, tmp_path / "runs")
    folder = tmp_path / "runs/fixture"
    assert result["verdict"] == "BLOCKED" and "private-marker" not in result["report"]
    assert ("UTF-8" if channel == "unicode" else channel) in result["report"]
    assert (folder / "1-develop-report.md").read_text() == result["report"]
    assert not (folder / "1.raw").exists() and not (folder / "1.log").exists()
    assert (folder / "src/new.txt").exists() and not (repo / "new.txt").exists()
    assert worker.git(folder / "src", "rev-parse", "HEAD") == worker.git(
        repo, "rev-parse", "HEAD"
    )


@pytest.mark.parametrize("mode", ["version", "stdout", "stderr", "ok"])
def test_go_cli_uses_limits_without_contacting_a_provider(tmp_path, monkeypatch, mode):
    cli = tmp_path / "local-cli"
    cli.write_text(f"""#!{sys.executable}
import sys,json,os
if '--version' in sys.argv:
    print('v2.6.7' if '{mode}' != 'version' else 'v2.6.7'.rjust(513))
    sys.exit()
assert sys.stdin.read() == 'local prompt'
assert 'private-key' in os.environ['OPENCODE_CONFIG_CONTENT']
print(json.dumps(dict(sessionID='session',type='text',part=dict(text='complete'))))
if '{mode}' in ('stdout','stderr'):
    print('private-key'.ljust(513),file=getattr(sys,'{mode}'))
""")
    cli.chmod(0o700)
    monkeypatch.setattr(go_review, "cli", cli)
    monkeypatch.setattr(adapter_io, "STDOUT_BYTES", 512)
    monkeypatch.setattr(adapter_io, "STDERR_BYTES", 512)
    calls = []

    def fake_catalog(req, timeout):
        calls.append(req.full_url)
        model = dict(
            id=go_review.model,
            cost=dict(
                text=dict(input=dict(price=0, cache=dict(read=0)), output=dict(price=0))
            ),
        )
        return BytesIO(json.dumps(dict(data=[model])).encode())

    monkeypatch.setattr(go_review.urllib.request, "urlopen", fake_catalog)
    if mode == "ok":
        assert go_review.run("local prompt", "private-key") == ("complete", "session")
    else:
        with pytest.raises(adapter_io.AdapterError) as err:
            go_review.run("local prompt", "private-key")
        assert "private-key" not in str(err.value) and "local prompt" not in str(
            err.value
        )
    assert len(calls) == int(mode != "version")


@pytest.mark.parametrize("mode", ["success", "unicode", "nonzero", "timeout"])
def test_devnull_descendant_cannot_write_after_return(tmp_path, mode):
    """The sidecar does not hold any adapter pipe open after its leader exits."""
    ready = tmp_path / "ready"
    marker = tmp_path / "late"
    sidecar = hold_lock(ready) + f"""
time.sleep({1.8 if mode == "timeout" else 0.65})
open({str(marker)!r}, "w").close()
"""
    script = f"""
import os, subprocess, sys, time
from pathlib import Path
null = subprocess.DEVNULL
proc = subprocess.Popen([sys.executable, "-c", {sidecar!r}],
    stdin=null, stdout=null, stderr=null)
assert os.getpgid(proc.pid) == os.getpid()
ready = Path({str(ready)!r})
while not ready.exists() or ready.read_text() != "ready":
    time.sleep(.005)
"""
    script += {
        "success": "print('complete')",
        "unicode": "os.write(1, bytes([255]))",
        "nonzero": "print('diagnostic', file=sys.stderr); sys.exit(7)",
        "timeout": "os.close(0); os.close(1); os.close(2); time.sleep(8)",
    }[mode]
    if mode in ("unicode", "timeout"):
        with pytest.raises(
            adapter_io.AdapterError, match="UTF-8" if mode == "unicode" else "超时"
        ):
            child(script, timeout=1 if mode == "timeout" else 4)
    else:
        result = child(script)
        if mode == "success":
            assert (result.returncode, result.stdout) == (0, "complete\n")
        else:
            assert (result.returncode, result.stderr) == (7, "diagnostic\n")
    assert ready.read_text() == "ready"
    time.sleep(.9)
    assert not marker.exists()
    assert unlocked(ready)


def test_group_cleanup_before_reaping(monkeypatch):
    killpg = os.killpg
    observed = []

    def checked_killpg(pid, sig):
        info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        assert info.si_pid == pid and info.si_status == 7
        assert os.getpgid(pid) == pid and sig == signal.SIGKILL
        observed.append(pid)
        killpg(pid, sig)

    monkeypatch.setattr(os, "killpg", checked_killpg)
    assert child("raise SystemExit(7)").returncode == 7
    (pid,) = observed
    with pytest.raises(ChildProcessError):
        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG)


def test_lost_child_is_never_signalled(monkeypatch):
    # Simulate another waiter taking the child before cleanup.
    def reap(pid):
        os.waitpid(pid, 0)
        raise ChildProcessError

    monkeypatch.setattr(adapter_io, "_exited", reap)
    monkeypatch.setattr(os, "killpg", lambda *_: pytest.fail("unowned PGID"))
    with pytest.raises(adapter_io.AdapterError, match="子进程"):
        child("pass")


def test_reject_auto_reap_before_spawn(tmp_path, monkeypatch):
    marker = tmp_path / "unexpected"
    monkeypatch.setattr(signal, "getsignal", lambda _: signal.SIG_IGN)
    with pytest.raises(adapter_io.AdapterError, match="SIGCHLD"):
        child(f"open({str(marker)!r},'w').close()")
    assert not marker.exists()
