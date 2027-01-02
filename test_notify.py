from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
import threading

import notify


class Capture(BaseHTTPRequestHandler):
    posts = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.posts.append(
            (self.path, json.loads(self.rfile.read(length)), self.headers.get("Content-Type"))
        )
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


def server():
    Capture.posts = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Capture)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


def test_decision_and_quota_webhook_outbox(tmp_path, monkeypatch):
    httpd = server()
    monkeypatch.setenv(
        "RUNLOOM_NOTIFY_WEBHOOK", "http://127.0.0.1:%d/hook?channel=team" % httpd.server_port
    )
    db = sqlite3.connect(tmp_path / "state.db")
    db.row_factory = sqlite3.Row
    notify.init(db.execute)
    assert notify.enqueue(db.execute, "decision:a", "decision", run="r1", target="develop", reason="ok")
    assert not notify.enqueue(db.execute, "decision:a", "decision", run="r1")
    assert notify.quota(
        db.execute,
        dict(percent=81.2, used=81.2, limit=100, reset="2027-02-01T00:00:00+00:00", missing=1, expired=False),
        "now",
    )
    assert not notify.quota(
        db.execute,
        dict(percent=82, used=82, limit=100, reset="2027-02-01T00:00:00+00:00", missing=1, expired=False),
        "now",
    )
    assert notify.quota(
        db.execute,
        dict(percent=96, used=96, limit=100, reset="2027-02-01T00:00:00+00:00", missing=2, expired=False),
        "now",
    )
    db.commit()
    first = notify.flush(db.execute, "now")
    db.commit()
    assert first == dict(configured=True, sent=3, failed=0, pending=0), first
    events = sorted(p["event"] for _, p, ctype in Capture.posts)
    assert events == ["decision", "quota", "quota"]
    assert all(ctype == "application/json" for _, _, ctype in Capture.posts)
    assert all(path == "/hook?channel=team" for path, _, _ in Capture.posts)
    decision = next(p for _, p, _ in Capture.posts if p["event"] == "decision")
    assert decision["run"] == "r1" and decision["target"] == "develop"
    thresholds = sorted(p["threshold"] for _, p, _ in Capture.posts if p["event"] == "quota")
    assert thresholds == [80, 95]
    assert notify.flush(db.execute, "now") == dict(configured=True, sent=0, failed=0, pending=0)
    httpd.shutdown()
    httpd.server_close()


def test_invalid_webhook_is_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNLOOM_NOTIFY_WEBHOOK", "https://user:secret@example.invalid/hook")
    db = sqlite3.connect(tmp_path / "state.db")
    notify.init(db.execute)
    assert not notify.enqueue(db.execute, "decision:a", "decision", run="r1")
    assert notify.flush(db.execute, "now") == dict(configured=False, sent=0, failed=0, pending=0)
