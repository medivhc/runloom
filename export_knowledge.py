"""Export one project's reviewed knowledge to stdout from a trusted local ledger."""

import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3


def snapshot(db, project):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    entries = []
    for key, summary, scope, run, proof, updated, history in db.execute(
        """select p.id,p.summary,p.scope,p.source,p.proof,p.updated,r.history
           from proposals p left join runs r on p.source=r.id
           where p.kind='knowledge' and p.status='active' and p.project=?
           and p.updated>=? order by p.id""",
        (project, cutoff),
    ):
        n, phase, digest = proof.split(":")
        report = json.loads(history)[int(n) - 1]
        if (
            report["phase"] != phase
            or hashlib.sha256(report["report"].encode()).hexdigest() != digest
        ):
            raise ValueError(f"证据不匹配，停止导出 {key}")
        entries.append(
            dict(
                id=key,
                summary=summary,
                scope=scope,
                verified_at=updated,
                evidence=dict(run=run, sequence=int(n), phase=phase, sha256=digest),
            )
        )
    return dict(schema=1, project=project, entries=entries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--db", type=Path, default=Path("data/state.db"))
    args = parser.parse_args()
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as database:
        print(
            json.dumps(snapshot(database, args.project), ensure_ascii=False, indent=2)
        )
