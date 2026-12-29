"""Read-only public issue feed. GitHub content is never a trusted task description."""

import argparse
import hashlib
import http.client
import json
import os
import re
import time
from datetime import datetime
from urllib.request import HTTPRedirectHandler, Request, build_opener

import evolution

PAGE_BYTES = 8 * 1024 * 1024
PAGE_SECONDS = 40
REPO = re.compile(r"[a-zA-Z0-9_-]{1,39}/[a-zA-Z0-9_.-]{1,100}")


class _NoRedirect(HTTPRedirectHandler):
    """A renamed or redirected source needs explicit reconfiguration."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


urlopen = build_opener(_NoRedirect()).open


def repository() -> str:
    repo = os.getenv("RUNLOOM_ISSUES_REPO", "")
    if not REPO.fullmatch(repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError("Set RUNLOOM_ISSUES_REPO=owner/repository")
    return repo


def init(q):
    q("""create table if not exists issue_feed(
    repo text, number integer, title text, revision text, updated text,
    status text, goal text, approved_revision text, primary key(repo,number))""")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_number(_value):
    raise ValueError("Invalid JSON number")


def _page(response):
    """Reject incomplete pages rather than mark unseen issues absent."""
    if getattr(response, "status", 200) != 200 or response.headers.get("Content-Range") is not None:
        raise ValueError("Partial or invalid issue response")
    if (
        hasattr(response.headers, "get_all")
        and len(response.headers.get_all("Content-Length") or []) > 1
    ):
        raise ValueError("Ambiguous issue page length")
    length = response.headers.get("Content-Length")
    if length is not None and (
        response.headers.get("Transfer-Encoding") is not None
        or not re.fullmatch(r"[0-9]{1,16}", length)
        or int(length) > PAGE_BYTES
    ):
        raise ValueError("Invalid issue page length")
    raw = bytearray()
    deadline = time.monotonic() + PAGE_SECONDS
    # HTTPResponse.read(n) can wait for n bytes under a trickle; read1
    # returns available data and lets our deadline run between socket reads.
    read = response.read1 if isinstance(response, http.client.HTTPResponse) else response.read
    while len(raw) <= PAGE_BYTES:
        if time.monotonic() >= deadline:
            raise ValueError("Issue page time limit exceeded")
        chunk = read(min(65536, PAGE_BYTES + 1 - len(raw)))
        if time.monotonic() >= deadline:
            raise ValueError("Issue page time limit exceeded")
        if not chunk:
            break
        raw.extend(chunk)
    if len(raw) > PAGE_BYTES or (length is not None and len(raw) != int(length)):
        raise ValueError("Oversized or incomplete issue page")
    data = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_number)
    if (
        not isinstance(data, list)
        or len(data) > 100
        or not all(isinstance(x, dict) for x in data)
    ):
        raise ValueError("Invalid issue page")
    return data


def _updated(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value
    ):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def fetch(repo: str) -> list[dict]:
    if repo != repository():
        raise ValueError("Unexpected source")
    result = []
    seen = set()
    for page in range(1, 11):
        url = f"https://api.github.com/repos/{repo}/issues?state=open&per_page=100&page={page}"
        with urlopen(
            Request(url, headers={"Accept": "application/vnd.github+json"}), timeout=20
        ) as resp:
            data = _page(resp)
        for item in data:
            number = item.get("number")
            is_pr = "pull_request" in item
            if (
                type(number) is not int
                or not 0 < number < 2**53
                or number in seen
                or item.get("state") != "open"
                or (is_pr and not isinstance(item["pull_request"], dict))
                or not isinstance(item.get("html_url"), str)
            ):
                raise ValueError("Invalid or duplicate issue page entry")
            seen.add(number)
            resource = "pull" if is_pr else "issues"
            if item["html_url"].lower() != f"https://github.com/{repo}/{resource}/{number}".lower():
                raise ValueError("Issue repository mismatch")
            if is_pr:
                continue
            title = item.get("title")
            updated = item.get("updated_at")
            if (
                not isinstance(title, str)
                or not _updated(updated)
                or (item.get("body") is not None and not isinstance(item["body"], str))
            ):
                raise ValueError("Invalid issue fields")
            digest = hashlib.sha256(
                json.dumps([number, title, updated, item.get("body")]).encode()
            ).hexdigest()
            result.append(
                dict(
                    number=number,
                    revision=digest,
                    updated=updated,
                    title=title if evolution.clean(title, 256) else "[标题已过滤]",
                )
            )
        if len(data) < 100:
            return result
    raise ValueError("Too many pages, refusing partial snapshot")


def overview(q) -> list[dict]:
    return [
        dict(row)
        for row in q(
            """select * from issue_feed
        where repo=? order by status='open' desc,number desc""",
            (os.getenv("RUNLOOM_ISSUES_REPO", ""),),
        )
    ]


def handle(q, actor: str, op: str, b: dict) -> dict:
    check = evolution.check
    role = actor.split(":")[0]
    check(role == ("coordinator" if op == "issues/sync" else "owner"), "权限不足", 403)
    try:
        repo = repository()
    except ValueError:
        check(False, "尚未配置 Issue 来源", 409)
    check(repo == b.get("repo"), "来源已变化")
    if op == "issues/sync":
        items = b.get("items")
        check(isinstance(items, list) and len(items) <= 1000, "无效快照", 422)
        seen = set()
        for x in items:
            check(
                isinstance(x, dict)
                and type(x.get("number")) is int
                and 0 < x["number"] < 2**53
                and x["number"] not in seen
                and evolution.clean(x.get("title"), 256)
                and _updated(x.get("updated"))
                and isinstance(x.get("revision"), str)
                and re.fullmatch("[0-9a-f]{64}", x["revision"]),
                "无效条目",
                422,
            )
            seen.add(x["number"])
            q(
                """insert into issue_feed values(?,?,?,?,?,'open',null,null)
            on conflict(repo,number) do update set title=excluded.title,revision=excluded.revision,
            updated=excluded.updated,status='open' where excluded.updated>=issue_feed.updated""",
                (repo, x["number"], x["title"], x["revision"], x["updated"]),
            )
        for row in overview(q):
            if row["number"] not in seen:
                q(
                    "update issue_feed set status='absent' where repo=? and number=?",
                    (repo, row["number"]),
                )
        evolution.audit(q, actor, "同步公开 Issue", f"{repo} · {len(seen)}")
        return dict(count=len(seen))
    check(op == "issues/goal", "未知操作", 404)
    check(type(b.get("number")) is int and 0 < b["number"] < 2**53, "编号无效", 422)
    row = q(
        "select * from issue_feed where repo=? and number=?", (repo, b["number"])
    ).fetchone()
    check(
        row
        and row["status"] == "open"
        and row["revision"] == b.get("revision")
        and not row["goal"],
        "已关联或来源变化，请刷新",
    )
    check(evolution.clean(b.get("scope"), 850), "请填写可信范围和验收条件", 422)
    project = os.getenv("RUNLOOM_ISSUES_PROJECT", "Runloom")
    goal = evolution.goal_action(
        q,
        actor,
        "goals",
        dict(
            project=project,
            goal=f"{repo} #{row['number']} · {b['scope']}",
            external=False,
        ),
    )
    q(
        "update issue_feed set goal=?,approved_revision=revision where repo=? and number=?",
        (goal, repo, row["number"]),
    )
    evolution.audit(q, actor, "关联自研目标", goal)
    return dict(goal=goal)


def sync(call, reader=fetch):
    repo = repository()
    return call("issues/sync", dict(repo=repo, items=reader(repo)))


if __name__ == "__main__":
    import coordinator

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    while True:
        print(json.dumps(sync(coordinator.request)), flush=True)
        if not args.watch:
            break
        time.sleep(600)


def guard(q, op: str, body: dict) -> None:
    if op not in ("goals/accept", "goals/replan") and not (
        op == "goals/resolve" and body.get("action") == "approve"
    ):
        return
    if not isinstance(body.get("id"), str):
        return
    row = q("select * from issue_feed where goal=?", (body["id"],)).fetchone()
    if row:
        evolution.check(
            row["repo"] == os.getenv("RUNLOOM_ISSUES_REPO")
            and row["status"] == "open"
            and row["approved_revision"] == row["revision"],
            "Issue 已变化，请重新核对来源后确认",
        )


def reconfirm(q, actor: str, body: dict) -> bool:
    evolution.check(actor.split(":")[0] == "owner", "仅负责人可确认", 403)
    evolution.check(
        all(isinstance(body.get(k), str) for k in ("goal", "revision", "repo")),
        "信息不全",
        422,
    )
    evolution.check(body["repo"] == os.getenv("RUNLOOM_ISSUES_REPO"), "来源变化")
    changed = q(
        """update issue_feed set approved_revision=revision
        where goal=? and repo=? and revision=? and approved_revision!=revision and status='open'""",
        (body["goal"], body["repo"], body["revision"]),
    ).rowcount
    evolution.check(changed == 1, "快照已变化")
    evolution.audit(
        q, actor, "复核 Issue 来源版本", body["goal"] + " " + body["revision"]
    )
    return True


def held_tasks(q) -> set[str]:
    """Use the same transaction as claim. Never revoke work already in flight."""
    return {
        row[0]
        for row in q(
            """
        select json_extract(s.value,'$.task')
        from issue_feed i join goals g on i.goal=g.id, json_each(g.plan) s
        where i.status!='open' or i.revision!=i.approved_revision or i.repo!=?
    """,
            (os.getenv("RUNLOOM_ISSUES_REPO", ""),),
        )
    }
