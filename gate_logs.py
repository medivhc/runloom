"""Bound host-side gate output and keep only complete, byte-exact transcripts."""

from contextlib import suppress
import os
import re
import selectors
import signal
import stat
import subprocess
import time
import uuid

import delivery

MAX_BYTES = 1 << 20
CLEANUP_SECONDS = 10


def _oversize(log):
    return ValueError(f"Gate log exceeds {MAX_BYTES} bytes: {log.name}")


def read(log):
    """Check the opened file, then cap the read too in case it grows."""
    fd = os.open(log, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular gate log")
        if info.st_size > MAX_BYTES:
            raise _oversize(log)
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise _oversize(log)
    return data


def text(log):
    return read(log).decode(errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def tap_stats(raw):
    """Only a bounded set of distinct top-level TAP summary fields.

    A single valid 1 MiB transcript can contain hundreds of thousands of
    bytes of forged/repeated summary lines. Never turn those into a 413
    submission or choose an attacker-controlled last value.
    """
    result = {}
    for line in raw.decode(errors="replace").splitlines():
        match = re.fullmatch(
            r"# (tests|pass|fail|cancelled|skipped|todo|duration_ms) ([0-9.]+)", line
        )
        if not match:
            continue
        key, value = match.groups()
        if key in result:
            raise ValueError(f"Duplicate TAP summary field: {key}")
        pattern = r"[0-9]{1,12}(?:\.[0-9]{1,9})?" if key == "duration_ms" else r"[0-9]{1,12}"
        if not re.fullmatch(pattern, value):
            raise ValueError(f"Invalid TAP summary field: {key}")
        result[key] = value
    return result


def _collect(proc, log, deadline):
    # A single deadline covers a silent pipe, a chatty pipe, and a child that
    # closes both output descriptors without exiting.
    data = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not selector.select(left):
                raise subprocess.TimeoutExpired(proc.args, 0)
            block = os.read(proc.stdout.fileno(), min(65536, MAX_BYTES + 1 - len(data)))
            if not block:
                break
            if len(data) + len(block) > MAX_BYTES:
                raise _oversize(log)
            data.extend(block)
    proc.wait(timeout=max(0, deadline - time.monotonic()))
    return data


def _stop(proc, container):
    # This child was started in its own session. Never signal our caller's
    # group or a PID that has already been reaped.
    if proc.returncode is None:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    if not container:
        return True
    # A successful rm confirms the unique container was removed. If the
    # client raced --rm, confirm the exact name is absent; never infer
    # success from a daemon error or unbounded output.
    try:
        removed = subprocess.run(
            ["docker", "rm", "-f", container],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=CLEANUP_SECONDS,
            check=False,
        )
        if removed.returncode == 0:
            return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        remaining = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"name=^/{container}$"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=CLEANUP_SECONDS,
            check=False,
        )
        return remaining.returncode == 0 and not remaining.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return False


def run(args, log, *, timeout, docker=None, cwd=None, env=None):
    """Return exit code. A failed test may still have a useful complete log."""
    if log.is_symlink() or (log.exists() and not log.is_file()):
        raise ValueError("Expected a regular gate log")
    # A retry must never parse stale success markers or a truncated prefix.
    delivery.atomic(log, b"")
    name = None
    if docker:
        name = f"runloom-{docker}-{uuid.uuid4().hex}"
        # Keep the foreground stream, disable the daemon's second copy.
        args = ["docker", "run", "--log-driver=none", "--name", name, *args]
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as proc:
        try:
            data = _collect(proc, log, deadline)
        except subprocess.TimeoutExpired:
            cleaned = _stop(proc, name)
            suffix = "" if cleaned else f"; cleanup unconfirmed: {name}"
            raise ValueError(f"Gate timed out after {timeout}s: {log.name}{suffix}") from None
        except BaseException as error:
            if not _stop(proc, name):
                suffix = f"cleanup unconfirmed: {name}"
                if isinstance(error, ValueError):
                    raise ValueError(f"{error}; {suffix}") from error
                error.add_note(suffix)
            raise
    delivery.atomic(log, data)
    return proc.returncode
