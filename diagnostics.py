"""Reproducible project diagnostics, without model prompts, report text or tokens."""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median


def report(q):
    result = []
    for (project,) in q("select distinct project from tasks order by project"):
        phases = defaultdict(list)
        verdicts = Counter()
        signals = defaultdict(set)
        usage = defaultdict(
            lambda: dict(
                stages=0, input=0, output=0, usd=0, cost_samples=0, token_samples=0
            )
        )
        runs = 0
        weak = 0
        fixes = 0
        missing = 0
        for i, history in q(
            "select r.id,r.history from runs r join tasks t on t.run=r.id where t.project=?",
            (project,),
        ):
            runs += 1
            for h in json.loads(history):
                elapsed = datetime.fromisoformat(h["at"]) - datetime.fromisoformat(
                    h["started"]
                )
                phases[h["phase"]].append(max(0, elapsed.total_seconds()))
                verdicts[h["verdict"]] += 1
                fixes += h["phase"] == "fix"
                weak += bool(h.get("weak"))
                missing += "NOT_RUN" in h["report"]
                model = usage[h["model"]]
                model["stages"] += 1
                if h.get("usage"):
                    for k in ("input", "output"):
                        model[k] += h["usage"][k]
                    model["token_samples"] += 1
                    if "usd" in h["usage"]:
                        model["cost_samples"] += 1
                        model["usd"] += h["usage"]["usd"]
        for i, phase, sig in q(
            "select c.run,c.phase,c.signal from captures c join tasks t on t.run=c.run where t.project=? and c.signal in ('FAIL','NOT_RUN','BLOCKED','PARTIAL','CHANGES_REQUESTED')",
            (project,),
        ):
            signals[(phase, sig)].add(i)
        waits = []
        unknown = 0
        pending = 0
        for created, choice, at in q(
            "select d.created,d.choice,r.at from decisions d join tasks t on t.run=d.run left join resolution_times r on d.id=r.id where t.project=?",
            (project,),
        ):
            if choice and not at:
                unknown += 1
                continue
            pending += not choice
            end = datetime.fromisoformat(at) if at else datetime.now(timezone.utc)
            waits.append(
                max(0, (end - datetime.fromisoformat(created)).total_seconds())
            )
        for m in usage.values():
            if not m["cost_samples"]:
                m["usd"] = None
            if not m["token_samples"]:
                m["input"] = m["output"] = None
        durations = sorted(
            [
                dict(
                    phase=k,
                    count=len(v),
                    median_s=round(median(v), 2),
                    total_s=round(sum(v), 2),
                )
                for k, v in phases.items()
            ],
            key=lambda d: -d["total_s"],
        )
        result.append(
            dict(
                project=project,
                runs=runs,
                stages=sum(verdicts.values()),
                verdicts=verdicts,
                phases=durations,
                weak=weak,
                fixes=fixes,
                not_run=missing,
                decisions=len(waits) + unknown,
                pending=pending,
                wait_s=round(sum(waits)),
                unknown_waits=unknown,
                models=usage,
                repeated=[
                    dict(phase=p, signal=s, runs=sorted(ids))
                    for (p, s), ids in signals.items()
                    if len(ids) > 1
                ],
            )
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=Path("data/state.db"))
    args = parser.parse_args()
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("begin")
        print(json.dumps(report(db.execute), ensure_ascii=False, indent=2))
