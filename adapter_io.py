"""Bounded, full-duplex transport for local Linux adapter processes."""

from contextlib import contextmanager, suppress
import math
import os
import selectors
import signal
import subprocess
import threading
import time

# Leave space for an escaped 256 KiB report and the OpenCode event envelope.
STDOUT_BYTES = 4 * 1024 * 1024
STDERR_BYTES = 1024 * 1024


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
    # A child may close all pipes and keep running.
    while True:
        try:
            proc.wait(timeout=interval())
            break
        except subprocess.TimeoutExpired:
            pass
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
        try:
            stdout, stderr = _exchange(proc, prompt, deadline, check)
        except BaseException:
            # No poll or wait before draining pipes. An exited leader remains
            # unreaped while its children hold descriptors, pinning the PGID.
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            raise
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
