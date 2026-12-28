"""Bound trusted worker-side capture of untrusted offline gate output."""

import os
from pathlib import Path
import selectors
import re
import subprocess
import time

MAX_BYTES = 1024 * 1024
CHUNK = 64 * 1024


class GateOutputLimit(ValueError):
    """The gate emitted more than MAX_BYTES; its result must not be accepted."""


def read_log(log: Path) -> bytes:
    """Reject old/oversized output before and during a bounded read."""
    with log.open("rb") as stream:
        if os.fstat(stream.fileno()).st_size > MAX_BYTES:
            raise GateOutputLimit(f"Gate log exceeds {MAX_BYTES} bytes: {log.name}")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise GateOutputLimit(f"Gate log exceeds {MAX_BYTES} bytes: {log.name}")
    return data


def _cleanup(proc, name):
    # Stop our attached Docker client before removing the uniquely named container.
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)
    # --rm may already have removed the container. Don't assume that a
    # nonzero rm exit means success; confirm there is no exact name left.
    removed = subprocess.run(
        ["docker", "rm", "-f", name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=False,
    )
    if removed.returncode:
        remaining = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"name=^/{name}$"],
            capture_output=True,
            timeout=10,
            check=False,
        )
        if remaining.returncode or remaining.stdout.strip():
            raise RuntimeError("Could not confirm cleanup of gate container " + name)


def capture_gate(cmd: list[str], name: str, log: Path, timeout: float) -> int:
    """Stream merged output with a hard disk/memory bound and wall deadline.

    Gate commands must disable daemon-side persistence as well as worker-side
    logging; attached stdout/stderr still flows through the CLI pipe.
    """
    if (cmd[:2] != ["docker", "run"] or cmd.count("--log-driver=none") != 1
            or cmd.count("--name") != 1 or cmd.index("--name") + 1 >= len(cmd)
            or cmd[cmd.index("--name") + 1] != name
            or not re.fullmatch(r"runloom-[A-Za-z0-9-]+", name)):
        raise ValueError("Gate requires owned named Docker with logging disabled")
    deadline = time.monotonic() + timeout
    with log.open("wb") as stream:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            assert proc.stdout is not None
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                kept = 0
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0 or not selector.select(left):
                        raise subprocess.TimeoutExpired(cmd, timeout)
                    chunk = os.read(proc.stdout.fileno(), min(CHUNK, MAX_BYTES - kept + 1))
                    if not chunk:
                        break
                    space = MAX_BYTES - kept
                    stream.write(chunk[:space])
                    kept += min(space, len(chunk))
                    if len(chunk) > space:
                        raise GateOutputLimit(f"Gate log exceeds {MAX_BYTES} bytes: {log.name}")
            return proc.wait(timeout=max(0, deadline - time.monotonic()))
        except BaseException:
            _cleanup(proc, name)
            raise
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
