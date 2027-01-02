"""Best-effort outbound webhook notifications via a transactional outbox.

Disabled unless RUNLOOM_NOTIFY_WEBHOOK is set to an http(s) URL without embedded
credentials. Redirects are never followed; payloads contain identifiers and
redacted reasons only, never tokens or report bodies.
"""

from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPSConnection
import json
import os
import sqlite3
from urllib.parse import urlsplit
import uuid

MAX_ATTEMPTS = 3
TIMEOUT = 3.0


def init(q):
    q(
        """create table if not exists notifications(
             id text primary key,
             key text unique not null,
             event text not null,
             payload text not null,
             created text not null,
             attempts integer not null default 0,
             status text not null default 'pending')"""
    )


def webhook():
    raw = os.getenv("RUNLOOM_NOTIFY_WEBHOOK", "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or any(ord(c) < 32 for c in raw)
    ):
        return None
    return dict(
        scheme=parts.scheme,
        host=parts.hostname,
        port=port,
        path=(parts.path or "/") + ("?" + parts.query if parts.query else ""),
    )


def _post(target, payload) -> bool:
    cls = HTTPSConnection if target["scheme"] == "https" else HTTPConnection
    port = target["port"] or (443 if target["scheme"] == "https" else 80)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    conn = None
    try:
        conn = cls(target["host"], port, timeout=TIMEOUT)
        conn.request(
            "POST",
            target["path"],
            body=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "runloom-notify/1",
            },
        )
        response = conn.getresponse()
        response.read(4096)
        return 200 <= response.status < 300
    except Exception:
        return False
    finally:
        if conn is not None:
            conn.close()


def enqueue(q, key: str, event: str, **payload) -> bool:
    """Reserve a notification key inside the caller's transaction (if configured)."""
    if webhook() is None:
        return False
    try:
        q(
            """insert into notifications(id,key,event,payload,created)
               values(?,?,?,?,?)""",
            (
                uuid.uuid4().hex,
                key,
                event,
                json.dumps(payload, ensure_ascii=False),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        return True
    except sqlite3.IntegrityError:
        return False


def quota(q, summary, now: str) -> int:
    """Queue at most one alert per threshold per quota window."""
    if not summary or summary.get("expired"):
        return 0
    percent = summary.get("percent", 0)
    for threshold in (95, 80):
        if percent >= threshold:
            return int(
                enqueue(
                    q,
                    f"quota:{summary['reset']}:{threshold}",
                    "quota",
                    threshold=threshold,
                    percent=round(percent, 1),
                    used=summary.get("used"),
                    limit=summary.get("limit"),
                    reset=summary.get("reset"),
                    missing=summary.get("missing", 0),
                )
            )
    return 0


def flush(q, now: str) -> dict:
    target = webhook()
    if target is None:
        return dict(configured=False, sent=0, failed=0, pending=0)
    items = q(
        """select id,event,payload from notifications
           where status='pending' and attempts<?
           order by created limit 20""",
        (MAX_ATTEMPTS,),
    ).fetchall()
    sent = failed = 0
    for item in items:
        payload = json.loads(item["payload"])
        payload["event"] = item["event"]
        ok = _post(target, payload)
        if ok:
            sent += 1
            q(
                "update notifications set attempts=attempts+1,status='sent' where id=?",
                (item["id"],),
            )
        else:
            failed += 1
            q(
                """update notifications
                   set attempts=attempts+1,
                       status=case when attempts+1>=? then 'failed' else 'pending' end
                   where id=?""",
                (MAX_ATTEMPTS, item["id"]),
            )
    pending = q(
        "select count(*) from notifications where status='pending'"
    ).fetchone()[0]
    return dict(configured=True, sent=sent, failed=failed, pending=pending)
