"""Prepare a deterministic reviewable knowledge file, never commit or push it."""

from pathlib import Path
import sqlite3
import json
from datetime import datetime, timezone, timedelta
import argparse
import subprocess
from delivery import atomic
from export_knowledge import snapshot


def render(db, project):
    active = {e["id"]: e for e in snapshot(db, project)["entries"]}
    cards = []
    for (
        key,
        author,
        summary,
        scope,
        status,
        source,
        proof,
        category,
        confidence,
        reviewer,
        at,
        supersedes,
    ) in db.execute(
        """select p.id,p.author,p.summary,p.scope,p.status,p.source,p.proof,
           k.category,k.confidence,k.reviewer,k.reviewed,k.supersedes
           from proposals p join knowledge_reviews k on p.id=k.entry
           where p.project=? and p.kind='knowledge' order by p.id""",
        (project,),
    ):
        if status != "active" or key not in active:
            cards.append(dict(id=key, status="stale" if status == "active" else status))
            continue
        expires = datetime.fromisoformat(at) + timedelta(days=90)
        if expires <= datetime.now(timezone.utc):
            cards.append(dict(id=key, status="stale"))
            continue
        if reviewer == author or not reviewer:
            raise ValueError("Review required")
        cards.append(
            dict(
                id=key,
                type=category,
                title=summary.split("。")[0][:100],
                body=summary,
                scope=[scope],
                status=status,
                evidence=[active[key]["evidence"]],
                provenance=dict(run=source, by=author, reviewed_by=reviewer, at=at),
                confidence=confidence,
                expires=expires.isoformat(),
                supersedes=supersedes,
            )
        )
    if set(active) - {x["id"] for x in cards}:
        raise ValueError("Missing independent knowledge review metadata")
    return dict(schema="runloom-knowledge-v1", project=project, entries=cards)


def prepare(db, project, root):
    root = root.resolve()
    target = root / "docs/knowledge/runloom.json"
    if (
        root
        != Path(
            subprocess.check_output(
                ["git", "-C", root, "rev-parse", "--show-toplevel"], text=True
            ).strip()
        ).resolve()
    ):
        raise ValueError("Expected repository root")
    if target.resolve() != target or any(
        p.is_symlink() for p in (target, target.parent, target.parent.parent)
    ):
        raise ValueError("Refuse symlink")
    data = render(db, project)
    if not data["entries"]:
        raise ValueError("No reviewed entries")
    if target.exists():
        previous = json.loads(target.read_text())
        if (
            previous.get("schema") != data["schema"]
            or previous.get("project") != project
        ):
            raise ValueError("Repository knowledge project mismatch")
        if subprocess.check_output(
            ["git", "-C", root, "status", "--porcelain", "--", target]
        ):
            raise ValueError("Review outstanding changes first")
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic(target, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("project")
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    args = parser.parse_args()
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("begin")
        print(prepare(db, args.project, args.repo))
