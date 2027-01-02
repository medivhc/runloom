"""Single worker per run directory. Save the exact submission before network I/O."""

import hashlib
import json
import os
import time
import urllib.error
import uuid


REPORT_LIMIT = 256 * 1024


class UnconfirmedReceipt(RuntimeError):
    """A successful HTTP response did not acknowledge this submission."""


def report_error(report):
    """One wire contract for the API and the standalone worker."""
    if not isinstance(report, str):
        return 422, "报告须为文本"
    try:
        size = len(report.encode("utf-8"))
    except UnicodeEncodeError:
        return 422, "报告包含无效 Unicode 字符"
    if size > REPORT_LIMIT:
        return 413, "报告超过 256 KiB"
    return None


def atomic(path, data):
    temp = path.with_name("." + uuid.uuid4().hex + ".tmp")
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def stage(folder, job, result, url):
    packet = dict(
        destination=url,
        phase=job["phase"],
        body={**result, "delivery": uuid.uuid4().hex},
    )
    path = folder / "pending.json"
    if path.exists():
        raise RuntimeError("Unresolved submission")
    atomic(path, json.dumps(packet, ensure_ascii=False).encode())
    return path


def digest(body):
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def send(path, url, files, call, *, on_pending=None):
    packet = json.loads(path.read_bytes())
    body = packet["body"]
    if (
        packet["destination"] != url
        or body.get("run", path.parent.name) != path.parent.name
        or packet["phase"] not in files
    ):
        raise ValueError("Pending result scope mismatch")
    if on_pending is not None:
        # Restart recovery may renew only an explicitly scoped original lease.
        run, lease = body.get("run"), body.get("lease")
        if run != path.parent.name or not isinstance(lease, str) or not lease:
            raise ValueError("Pending result lease missing or invalid")
        on_pending(dict(run=run, lease=lease))
    for delay in (1, 2, 4, 8, None):
        try:
            ack = call("result", body)
            # Valid JSON alone is not an acknowledgement. The server only
            # returns true for this delivery, or historical for a prior phase.
            # Keep the exact outbox packet and delivery ID on uncertain replies.
            if ack is not True and ack != "historical":
                raise UnconfirmedReceipt("Submission acknowledgement missing or invalid")
            break
        except urllib.error.HTTPError as exc:
            # Immutable outbox entries cannot heal a conflict or validation error.
            if exc.code in (409, 413, 422):
                path.rename(path.with_name("unconfirmed-" + body["delivery"] + ".json"))
                print(
                    f"Submission rejected (HTTP {exc.code}); isolated result",
                    path.parent.name,
                    flush=True,
                )
                return
            if exc.code < 500 or delay is None:
                raise
        except (OSError, json.JSONDecodeError, UnconfirmedReceipt):
            if delay is None:
                raise
        time.sleep(delay)
    if body["verdict"] != "BLOCKED" and ack != "historical":
        atomic(path.parent / files[packet["phase"]], body["report"].encode())
    path.unlink()
