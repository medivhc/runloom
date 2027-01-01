"""Reproducible project diagnostics, without model prompts, report text or tokens."""

import argparse
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from verdicts import triage_open, valid

ISSUES = {"NOT_RUN", "FAIL", "BLOCKED", "PARTIAL", "CHANGES_REQUESTED", "TRIAGE"}


def history(raw):
    try:
        stages = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return stages if isinstance(stages, list) else []


def describe(stage, phase, signal, digest):
    """Read-only labels. The stored signal remains the trial and ledger contract."""
    text = stage.get("report") if isinstance(stage, dict) else None
    try:
        verified = (
            isinstance(text, str)
            and text.strip()
            and stage.get("phase") == phase
            and valid(stage.get("verdict"))
            and hashlib.sha256(text.encode()).hexdigest() == digest
        )
    except UnicodeEncodeError:
        verified = False
    if not verified:
        return dict(signals=[signal], invalid_report=True)
    labels = [signal]
    result = dict(signals=labels)
    opened = None
    if phase in ("review", "re-verify"):
        opened = stage.get("triage_open")
        if type(opened) is not int or not 0 <= opened <= 99999999:
            opened = triage_open(text)
        result["triage_open"] = opened
    # An open count qualifies a change request, not a second review finding.
    if stage["verdict"] == "CHANGES_REQUESTED":
        if signal != "CHANGES_REQUESTED":
            labels.insert(0, "CHANGES_REQUESTED")
    elif opened and signal != "TRIAGE":
        labels.insert(0 if signal == "NOT_RUN" else 1, "TRIAGE")
    if "NOT_RUN" in text and "NOT_RUN" not in labels:
        labels.append("NOT_RUN")
    return result


def report(q, *, decode=None):
    now = datetime.now(timezone.utc)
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
        captures = {
            (run, n): (phase, signal, digest)
            for run, n, phase, signal, digest in q(
                """select c.run,c.n,c.phase,c.signal,c.digest
                   from captures c join tasks t on t.run=c.run
                   where t.project=? and c.signal not in ('PASS','LESSON')""",
                (project,),
            )
        }
        for i, raw in q(
            "select r.id,r.history from runs r join tasks t on t.run=r.id where t.project=?",
            (project,),
        ):
            runs += 1
            events = decode(i, raw) if decode else history(raw)
            for n, h in enumerate(events, 1):
                if not isinstance(h, dict) or not {
                    "phase",
                    "verdict",
                    "started",
                    "at",
                    "model",
                }.issubset(h):
                    continue
                if capture := captures.get((i, n)):
                    info = describe(h, *capture)
                    if not info.get("invalid_report"):
                        for label in info["signals"]:
                            if label in ISSUES:
                                signals[(h["phase"], label)].add(i)
                elapsed = datetime.fromisoformat(h["at"]) - datetime.fromisoformat(
                    h["started"]
                )
                phases[h["phase"]].append(max(0, elapsed.total_seconds()))
                verdicts[h["verdict"]] += 1
                fixes += h["phase"] == "fix"
                weak += bool(h.get("weak"))
                missing += isinstance(h.get("report"), str) and "NOT_RUN" in h["report"]
                model = usage[h["model"]]
                model["stages"] += 1
                if h.get("usage"):
                    for k in ("input", "output"):
                        model[k] += h["usage"][k]
                    model["token_samples"] += 1
                    if "usd" in h["usage"]:
                        model["cost_samples"] += 1
                        model["usd"] += h["usage"]["usd"]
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
            try:
                start = datetime.fromisoformat(created)
                end = datetime.fromisoformat(at) if at else now
                if start.tzinfo is None or end.tzinfo is None or not start <= end <= now:
                    unknown += 1
                    continue
                waits.append((end - start).total_seconds())
            except (TypeError, ValueError, OverflowError):
                # Keep the decision visible even if its timing is unusable.
                unknown += 1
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
