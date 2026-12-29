"""Request limits and explicit projections for dashboard consumers."""

from datetime import datetime, timezone
import json
from typing import Callable

from fastapi import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Scope, Receive, Send

REPORT_LIMIT = 256 * 1024
INGEST_LIMIT = 1024 * 1024


class BodyLimit:
    """Limit streamed bodies before FastAPI parses them, even without Content-Length."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        # JSON escape sequences can take six bytes per character.
        limit = (
            REPORT_LIMIT * 6 + 16384 if scope["path"] == "/api/result" else INGEST_LIMIT
        )
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if len(body) + len(message["body"]) > limit:
                return await JSONResponse({"detail": "请求体超过大小限制"}, 413)(
                    scope, receive, send
                )
            body.extend(message["body"])
            if not message.get("more_body"):
                break

        async def replay():
            nonlocal body
            if body is None:
                return await receive()
            data, body = bytes(body), None
            return {"type": "http.request", "body": data, "more_body": False}

        await self.app(scope, replay, send)


def check_report(body: dict) -> None:
    report = body.get("report")
    if not isinstance(report, str):
        raise HTTPException(422, "报告须为文本")
    try:
        size = len(report.encode("utf-8"))
    except UnicodeEncodeError:
        raise HTTPException(422, "报告包含无效 Unicode 字符")
    if size > REPORT_LIMIT:
        raise HTTPException(413, "报告超过 256 KiB")


def init(q: Callable) -> None:
    q(
        "create table if not exists dashboard_settings(name text primary key,value text not null)"
    )


def setting(q: Callable, name: str):
    row = q("select value from dashboard_settings where name=?", (name,)).fetchone()
    return json.loads(row[0]) if row else None


def configure(q: Callable, op: str, body: dict) -> bool | dict:
    if op == "viewer-access":
        value = body.get("allow")
        if type(value) is not bool:
            raise HTTPException(422, "请明确设置报告访问权限")
    else:
        limit = body.get("limit")
        if type(limit) not in (int, float) or not 0.000001 <= limit <= 1e12:
            raise HTTPException(422, "请输入有效的美元额度")
        start = datetime.now(timezone.utc)
        try:
            reset = datetime.fromisoformat(body["reset"])
            if reset.tzinfo is None or reset <= start:
                raise ValueError
            reset = reset.astimezone(timezone.utc)
        except (KeyError, ValueError, TypeError, OverflowError):
            raise HTTPException(422, "重置时间须为含时区的未来时间")
        value = dict(limit=limit, start=start.isoformat(), reset=reset.isoformat())
    q("insert or replace into dashboard_settings values(?,?)", (op, json.dumps(value)))
    return value


def stage_summaries(events):
    history = []
    for event in events:
        summary = {
            k: event.get(k)
            for k in ("phase", "model", "weak", "at", "started", "verdict", "usage")
        }
        summary["route_authority"] = event.get("route_authority", "worker-reported")
        summary["report_chars"] = len(event["report"])
        history.append(summary)
    return history


class Quota:
    def __init__(self, window):
        self.window = window
        self.used = 0.0
        self.missing = 0

    def add(self, at, usage):
        if self.window and self.window["start"] <= at < self.window["reset"]:
            cost = (usage or {}).get("usd")
            if cost is None:
                self.missing += 1
            else:
                self.used += cost

    def summary(self):
        if self.window:
            return dict(
                **self.window,
                used=self.used,
                missing=self.missing,
                percent=100 * self.used / self.window["limit"],
                expired=datetime.now(timezone.utc).isoformat() >= self.window["reset"],
            )


def summarize(runs: list[dict], window: dict | None) -> dict | None:
    quota = Quota(window)
    for run in runs:
        run["history"] = stage_summaries(json.loads(run["history"]))
        if window:
            for event in run["history"]:
                quota.add(event["at"], event["usage"])
    return quota.summary()
