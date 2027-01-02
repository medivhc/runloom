"""Bounded, full-duplex transport for local Linux adapter processes."""

from contextlib import contextmanager, suppress
import math
import os
import selectors
import signal
import subprocess
import threading
import time

from command_policy import PolicyError

# Leave space for an escaped 256 KiB report and the OpenCode event envelope.
STDOUT_BYTES = 4 * 1024 * 1024
STDERR_BYTES = 1024 * 1024
_POLICY = None


def set_policy(policy):
    """Install a worker-local command policy; None restores transport-only use."""
    global _POLICY
    _POLICY = policy


class AdapterError(RuntimeError):
    """Fixed diagnostics only. Never include commands, prompts or child output."""


@contextmanager
def _termination():
    # The pilot sends SIGTERM to the worker group. Our child has a separate
    # session, so unwind through group cleanup before terminating the worker.
    stop = False

    def request_stop(*_):
        nonlocal stop
        stop = True

    def check():
        if stop:
            raise SystemExit(128 + signal.SIGTERM)

    install = (
        threading.current_thread() is threading.main_thread()
        and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    )
    if install:
        signal.signal(signal.SIGTERM, request_stop)
    try:
        yield check
    finally:
        if install:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            check()


def _exited(pid):
    # WNOWAIT keeps the leader's PID (and thus our private PGID) reserved.
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def _stop_group(proc):
    if proc.returncode is not None:
        return
    # Verify ownership even on a pipe error before the first exit check.
    # A lost child raises ECHILD, so no signal can follow that observation.
    _exited(proc.pid)
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def _exchange(proc, prompt, deadline, check):
    def interval():
        check()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AdapterError("适配器执行超时")
        return min(remaining, 0.25)

    streams = {
        proc.stdout: ("stdout", STDOUT_BYTES, bytearray()),
        proc.stderr: ("stderr", STDERR_BYTES, bytearray()),
    }
    with selectors.DefaultSelector() as poll:
        for stream in streams:
            poll.register(stream, selectors.EVENT_READ)
        if prompt:
            os.set_blocking(proc.stdin.fileno(), False)
            poll.register(proc.stdin, selectors.EVENT_WRITE)
        else:
            proc.stdin.close()
        while poll.get_map():
            for key, _ in poll.select(interval()):
                if key.fileobj is proc.stdin:
                    try:
                        sent = os.write(key.fd, prompt[:65536])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        sent = len(prompt)
                    prompt = prompt[sent:]
                    if not prompt:
                        poll.unregister(key.fd)
                        proc.stdin.close()
                    continue
                name, limit, output = streams[key.fileobj]
                chunk = os.read(key.fd, min(65536, limit + 1 - len(output)))
                if not chunk:
                    poll.unregister(key.fd)
                elif len(output) + len(chunk) > limit:
                    raise AdapterError(f"适配器 {name} 超过 {limit} 字节")
                else:
                    output.extend(chunk)
    # EOF can precede exit. Observe exit without reaping, even on success.
    while not _exited(proc.pid):
        time.sleep(min(interval(), 0.01))
    interval()
    try:
        return [
            data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            for _, _, data in streams.values()
        ]
    except UnicodeDecodeError:
        raise AdapterError("适配器输出不是有效的 UTF-8") from None


def run(args, *, input, timeout, cwd=None, env=None):
    """Return complete text streams or stop the group without parsing a prefix."""
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise AdapterError("适配器超时设置无效")
    original = args
    if _POLICY is not None:
        try:
            args = _POLICY.wrap(args, timeout)
        except PolicyError as exc:
            raise AdapterError(str(exc)) from None
    # The worker is the sole waiter for its adapters. Reject auto-reaping
    # and external SIGCHLD handlers before starting a private process group.
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise AdapterError("适配器要求默认 SIGCHLD 处理方式")
    deadline = time.monotonic() + timeout
    prompt = memoryview(input.encode("utf-8"))
    with (
        _termination() as check,
        subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            bufsize=0,
        ) as proc,
    ):
        owned = True
        try:
            stdout, stderr = _exchange(proc, prompt, deadline, check)
        except ChildProcessError:
            owned = False
            raise AdapterError("无法确认适配器子进程状态") from None
        finally:
            # A surviving sidecar might have redirected all its pipes.
            if owned:
                try:
                    _stop_group(proc)
                except ChildProcessError:
                    raise AdapterError("无法确认适配器子进程状态") from None
    return subprocess.CompletedProcess(original, proc.returncode, stdout, stderr)
