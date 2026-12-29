"""Single-module source changes with independent, operator-owned acceptance tests."""

import hashlib
import json
import re
import tempfile
from pathlib import Path

import gate_logs
import go_review
import web_cases


def apply_change(source, payload):
    change = go_review.parse_response(payload, web=True)
    if not isinstance(change, dict) or set(change) != {"before", "after"}:
        raise ValueError("Expected one exact replacement")
    old, new = change["before"], change["after"]
    for value in (old, new):
        if (
            not isinstance(value, str)
            or not value.strip()
            or "\0" in value
            or len(value.encode()) > 4096
            or len(value.splitlines()) > 60
        ):
            raise ValueError("Empty or oversized source change")
    if old == new or source.count(old) != 1:
        raise ValueError("Replacement must match once and change source")
    return source.replace(old, new, 1)


def acceptance(work, setting, log):
    # Only a private copy sees the additional tests. No host commands come from the model.
    fn = setting["function"]
    cases = web_cases.render_cases(json.dumps({"cases": setting["review_cases"]}), fn)
    test = (
        'import { test } from "node:test";\nimport assert from "node:assert/strict";\n'
        + f'import {{ {fn} }} from "./{setting["module"]}.mjs";\n'
        + cases
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        web = root / "web"
        web.mkdir()
        for path in (work / "web").glob("*.mjs"):
            if path.is_symlink() or not path.is_file():
                raise ValueError("Unexpected module type")
            if not path.name.endswith(".test.mjs"):
                (web / path.name).write_bytes(path.read_bytes())
        (web / "runloom.test.mjs").write_text(test)
        (log.with_suffix(".mjs")).write_text(test)
        try:
            count = web_cases.gate(root, log)
        except ValueError:
            text = gate_logs.text(log)
            if (
                re.search(
                    r"^not ok 1 - " + re.escape(fn) + r" boundary regression$",
                    text,
                    re.M,
                )
                and "ERR_ASSERTION" in text
                and re.search(r"^# fail 1$", text, re.M)
            ):
                return False
            raise
        if count != 1:
            raise ValueError("Invalid acceptance test count")
    return True


def stage(job, work, folder, setting, model, key, prompt, git, *, on_receipt=None):
    phase = job["phase"]
    if (
        model not in (go_review.route, go_review.alternate)
        or (phase in ("develop", "fix") and model != go_review.route)
        or job["task"]["grade"] != "S"
        or phase not in {"develop", "review", "fix", "re-verify", "evidence"}
    ):
        raise ValueError("Only S-grade changes on the free route")
    source, _ = web_cases.targets(work, setting)
    rel = str(source.relative_to(work))
    base = (folder / "base").read_text().strip()
    if (
        base != setting["revision"]
        or git(work, "status", "--porcelain")
        or git(work, "diff", "--name-only", base).splitlines() not in ([], [rel])
    ):
        raise ValueError("Unapproved revision, file or workspace changes")
    prior = source.read_bytes()
    if len(prior) > 48000 or len(prompt) > 64000:
        raise ValueError("Source context too large")
    n = len(job["history"]) + 1
    path = folder / f"{n}.tap"
    extra = folder / f"{n}.acceptance.tap"
    policy = json.dumps(setting, sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256(policy.encode()).hexdigest()
    manifest = folder / "source-policy.sha256"
    if not manifest.exists() and phase == "develop":
        web_cases.render_cases(
            json.dumps({"cases": setting["review_cases"]}), setting["function"]
        )
        manifest.write_text(fingerprint)
    if manifest.read_text() != fingerprint:
        raise ValueError("Acceptance policy changed during run")
    baseline = folder / "baseline.tap"
    if not baseline.exists():
        if phase != "develop" or git(work, "rev-parse", "HEAD").strip() != base:
            raise ValueError("Missing baseline")
        pending = folder / f"{n}.baseline.tap"
        web_cases.gate(work, pending)
        pending.replace(baseline)
    before = int(re.findall(r"^# pass (\d+)$", gate_logs.text(baseline), re.M)[-1])
    context = f"\nSource file {rel}:\n" + prior.decode()
    write = phase in ("develop", "fix")
    if write:
        feedback = [
            h["report"] for h in job["history"] if h["phase"] in ("review", "re-verify")
        ]
        request = (
            "Return ONLY strict JSON with exactly two string keys before and after. "
            "Replace one unique existing fragment in the given file. No tools, paths, fences or commands. "
            "Both strings must be non-empty and at most 60 lines. Keep unrelated code intact.\n"
            + json.dumps(
                {"goal": job["task"]["title"], "feedback": feedback}, ensure_ascii=False
            )
            + context
        )
        from worker import learning_text

        request += "\n" + learning_text(job.get("learning", {}))
        (folder / f"{n}.prompt").write_text(request)
        reply, session = go_review.run_web(request, key)
        updated = apply_change(prior.decode(), reply)
        if updated.encode() == git(work, "show", base + ":" + rel).encode():
            raise ValueError("Change would leave no implementation")
    try:
        if write:
            source.write_bytes(updated.encode())
        if web_cases.gate(work, path) != before:
            raise ValueError("Web test count changed")
        passed = True if phase == "develop" else acceptance(work, setting, extra)
        if write and not passed:
            raise ValueError("Fix failed acceptance")
    except Exception:
        if write:
            source.write_bytes(prior)
        raise
    proof = f"{rel} · {base[:10]} · Web {before}/{before} PASS\n" + web_cases.evidence(
        path
    )
    if phase != "develop":
        proof += (
            "\n独立验收 "
            + ("PASS" if passed else "FAIL")
            + "\n"
            + web_cases.evidence(extra)
        )
    if write:
        report = {"verdict": "PASS", "report": "已修改指定模块。"}
    else:
        request = (
            prompt
            + context
            + "\n执行机实际运行的门禁证据（模型仅核查材料）：\n"
            + proof
            + "\n验收用例："
            + extra.with_suffix(".mjs").read_text()
        )
        if not passed:
            request += "\n验收断言失败，列出修复建议。"
        (folder / f"{n}.prompt").write_text(request)
        if on_receipt:
            on_receipt(proof)
        report, session = go_review.review(phase, model, request, key)
        if not passed:
            # A passing model verdict cannot override a failing independent check.
            report = {
                "verdict": "CHANGES_REQUESTED" if phase == "review" else "FAIL",
                "report": "独立验收失败，必须修复。\n"
                + extra.with_suffix(".mjs").read_text()
                + "\n"
                + report["report"],
            }
    report["report"] += "\n\n" + proof
    return report, session
