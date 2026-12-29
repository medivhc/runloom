"""Produce a local review packet from an Issue-linked run. No network or Git writes."""

from contextlib import closing
import argparse
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import zipfile
import gate_logs
import ledger


def packet(db: Path, runs: Path, run: str, output: Path) -> dict:
    if not re.fullmatch("[a-f0-9]{12}", run):
        raise ValueError("Invalid run")
    root = runs / run
    source = root / "src"

    def git(*args):
        return subprocess.check_output(["git", "-C", source, *args])

    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row
        c.execute("begin")
        row = c.execute(
            """select r.history,t.id,i.repo,i.number,i.status,i.revision,i.approved_revision,
          d.target from runs r join tasks t on t.run=r.id
          join goals g on exists(select 1 from json_each(g.plan) where json_extract(value,'$.task')=t.id)
          join issue_feed i on i.goal=g.id
          join decisions d on d.run=r.id and d.choice is null where r.id=?""",
            (run,),
        ).fetchone()
        if (
            not row
            or row["status"] != "open"
            or row["revision"] != row["approved_revision"]
        ):
            raise ValueError("Expected current issue and pending decision")
        history = json.loads(row["history"])
        files = {}
        events = []
        for n, h in enumerate(history, 1):
            name = f"{n}-{ledger.files[h['phase']]}"
            raw = (root / name).read_bytes()
            cap = c.execute(
                "select digest,signal from captures where run=? and n=?", (run, n)
            ).fetchone()
            if (
                not cap
                or hashlib.sha256(raw).hexdigest() != cap["digest"]
                or h["report"].encode() != raw
            ):
                raise ValueError("Unverified report")
            events.append(
                dict(
                    phase=h["phase"],
                    model=h["model"],
                    verdict=h["verdict"],
                    signal=cap["signal"],
                    digest=cap["digest"],
                )
            )
        if not events or events[-1]["phase"] != "evidence":
            raise ValueError("Awaiting evidence")
        proof = (root / f"{len(events)}.proof.json").read_bytes()
        if not proof or not history[-1]["report"].endswith(
            "执行机验收记录 " + proof.decode()
        ):
            raise ValueError("Unbound proof")
        files["proof.json"] = proof
        stamp = json.loads(proof)
        for kind in ("acceptance", "regression"):
            name = f"{len(events)}.{kind}.log"
            if (
                hashlib.sha256(gate_logs.read(root / name)).hexdigest()
                != stamp[kind]["log_sha256"]
            ):
                raise ValueError("Gate log changed")
    base = (root / "base").read_text().strip()
    if not re.fullmatch("[a-f0-9]{40}", base) or git("status", "--porcelain"):
        raise ValueError("Unexpected baseline or uncommitted work")
    if stamp.get("revision") != base:
        raise ValueError("Unverified Git baseline")
    git("merge-base", "--is-ancestor", base, "HEAD")
    changed = git("diff", "--name-only", base, "HEAD").decode().splitlines()
    if not changed or not set(changed) <= stamp["files"].keys():
        raise ValueError("Outside approved files")
    for name, digest in stamp["files"].items():
        if hashlib.sha256(git("show", "HEAD:" + name)).hexdigest() != digest:
            raise ValueError("Source changed after testing")
    diff = git("diff", "--no-ext-diff", "--no-textconv", base, "HEAD")
    files["candidate.patch"] = diff
    info = dict(
        run=run,
        issue=f"{row['repo']}#{row['number']}",
        base=base,
        events=events,
        target=row["target"],
        status="pending_owner" if row["target"] == "done" else "incomplete",
        patch_sha256=hashlib.sha256(diff).hexdigest(),
    )
    files["status.json"] = json.dumps(info, indent=2).encode()
    files["REVIEW.md"] = (
        f"# {info['issue']}\n\nLocal draft only ({info['status']}). Pending decision target: {info['target']}.\n\n"
        + "\n".join(
            f"- {e['phase']} · {e['model']} · {e['verdict']} · {e['signal']}"
            for e in events
        )
        + "\n\nReview the diff, scope and evidence before sharing. No merge or publication performed.\n"
    ).encode()
    with (
        output.open("xb") as stream,
        zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z,
    ):
        for name, raw in files.items():
            z.writestr(name, raw)
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument("--run", required=True)
    parser.add_argument("--output", required=True, type=Path)
    print(json.dumps(packet(**vars(parser.parse_args()))))
