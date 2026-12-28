"""Bounded Go adapter: generate literal input/output cases for a public JS function."""

import hashlib
import json
import re
import subprocess
import uuid

import go_review

IMAGE = "node@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f"


def render_cases(response, fn):
    if not re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_$]*", fn):
        raise ValueError("Invalid function")
    cases = json.loads(response)["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= 16:
        raise ValueError("Expected 1–16 cases")
    lines = []
    for case in cases:
        args = case["args"]
        expected = case["expected"]
        if (
            not isinstance(args, list)
            or not 1 <= len(args) <= 6
            or not all(type(x) in (int, str, bool) or x is None for x in args)
        ):
            raise ValueError("Only primitive arguments supported")
        if type(expected) not in (int, str, bool) and expected is not None:
            raise ValueError("Only primitive expected values supported")

        def literal(value):
            return (
                json.dumps(value, ensure_ascii=False)
                .replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029")
            )

        line = f"  assert.equal({fn}({', '.join(map(literal, args))}), {literal(expected)});"
        if len(line) > 1200 or line in lines:
            raise ValueError("Duplicate or oversized assertion")
        lines.append(line)
    return (
        '\ntest("'
        + fn
        + ' boundary regression", () => {\n'
        + "\n".join(lines)
        + "\n});\n"
    )


def targets(work, setting):
    stem = setting["module"]
    if not re.fullmatch("[A-Za-z0-9_-]+", stem):
        raise ValueError("Invalid module")
    paths = [work / "web" / (stem + suffix) for suffix in (".mjs", ".test.mjs")]
    if any(not p.is_file() or p.resolve() != p.absolute() for p in paths):
        raise ValueError("Expected regular module and test files")
    return paths


def gate(work, log):
    name = "runloom-check-" + uuid.uuid4().hex
    cmd = [
        "docker",
        "run",
        "--pull=never",
        "--rm",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=1000:1000",
        "-v",
        f"{work}/web:/web:ro",
        "-w",
        "/web",
        IMAGE,
        "node",
        "--test",
        "--test-reporter=tap",
        "*.test.mjs",
    ]
    with log.open("wb") as f:
        try:
            result = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, timeout=90)
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, timeout=15
            )
            raise
    counts = dict(
        re.findall(
            r"^# (tests|pass|fail|skipped|todo|cancelled) (\d+)$",
            log.read_text(errors="replace"),
            re.M,
        )
    )
    if (
        result.returncode
        or not counts.get("tests")
        or int(counts["tests"]) < 1
        or counts.get("pass") != counts["tests"]
    ):
        raise ValueError("Web 门禁未通过，请查看 " + log.name)
    return int(counts["pass"])


def evidence(log):
    raw = log.read_bytes()
    stats = "\n".join(
        line
        for line in raw.decode(errors="replace").splitlines()
        if re.fullmatch(
            r"# (tests|pass|fail|cancelled|skipped|todo|duration_ms) [0-9.]+", line
        )
    )
    return f"{log.name} SHA256 {hashlib.sha256(raw).hexdigest()}\n{stats}"


def prior_records(folder, history, baseline):
    """Cross-check worker TAP digests against the reports returned by the ledger."""
    records = []
    anchor = baseline.splitlines()[0]
    for index, item in enumerate(history, 1):
        if item["verdict"] == "BLOCKED":
            continue
        report = item["report"]
        anchors = re.findall(
            r"^执行机基线 (baseline[.]tap SHA256 [a-f0-9]{64})$", report, re.M
        )
        if anchors and anchors[-1] != anchor:
            raise ValueError("TAP 基线摘要与历史报告不一致")
        log = folder / f"{index}.tap"
        expected = re.findall(rf"^{index}[.]tap SHA256 ([a-f0-9]{{64}})$", report, re.M)
        if not expected:
            if anchors:
                raise ValueError("TAP 阶段摘要缺失")
            continue
        if log.is_symlink() or not log.is_file():
            raise ValueError("TAP 历史记录缺失")
        digest = hashlib.sha256(log.read_bytes()).hexdigest()
        if digest != expected[-1]:
            raise ValueError("TAP 历史记录与阶段报告不一致")
        records.append(f"第 {index} 轮 {item['phase']} · {log.name} SHA256 {digest}")
    return records[-3:]


def stage(job, work, folder, setting, model, key, prompt, git, *, on_receipt=None):
    phase = job["phase"]
    if (
        model not in (go_review.route, go_review.alternate)
        or (phase in ("develop", "fix") and model != go_review.route)
        or job["task"]["grade"] != "S"
        or phase not in ("develop", "review", "fix", "re-verify", "evidence")
    ):
        raise ValueError("Only S-grade web tests on the free route")
    source, target = targets(work, setting)
    base = (folder / "base").read_text().strip()
    rel = str(target.relative_to(work))
    original = git(work, "show", base + ":" + rel)
    if git(work, "status", "--porcelain") or git(
        work, "diff", "--name-only", base
    ).splitlines() not in ([], [rel]):
        raise ValueError("Unexpected workspace changes")
    if not target.read_text().startswith(original):
        raise ValueError("Existing tests must be preserved")
    n = len(job["history"]) + 1
    fn = setting["function"]
    context = (
        f"\n公开模块 {source.name}：\n{source.read_text()}\n原始测试：\n{original}"
    )
    if len(context) + len(prompt) > 80000:
        raise ValueError("Context too large")
    baseline = folder / "baseline.tap"
    if phase == "develop" and not baseline.exists():
        if git(work, "rev-parse", "HEAD").strip() != base:
            raise ValueError("Baseline must match original commit")
        pending = folder / f"{n}.baseline.tap"
        gate(work, pending)
        pending.replace(baseline)
    if baseline.is_symlink() or not baseline.is_file():
        raise ValueError("Missing baseline")
    baseline_info = evidence(baseline)
    verified_taps = prior_records(folder, job["history"], baseline_info)
    proof = ""
    before = int(re.findall(r"^# pass (\d+)$", baseline_info, re.M)[-1])
    if phase in ("develop", "fix"):
        request = (
            f"""You design regression cases for {fn}. Never use tools. Return strict JSON only, no fences.
Schema: {{"cases":[{{"args":[0,0],"expected":"exact return value"}}]}}. Use required input values and exact strings, no code. Generate all requested cases, including on revision.
Goal: {job["task"]["title"]}
Review feedback: {json.dumps([h["report"] for h in job["history"] if h["phase"] in ("review", "re-verify")], ensure_ascii=False)}
"""
            + context
        )
        from worker import learning_text

        request += "\n" + learning_text(job.get("learning", {}))
        (folder / f"{n}.prompt").write_text(request)
        text, session = go_review.run(request, key)
        code = render_cases(text, fn)
        prior = target.read_bytes()
        target.write_text(original + code)
        try:
            after = gate(work, folder / f"{n}.tap")
            if after != before + 1:
                raise ValueError("Expected one new test")
        except Exception:
            target.write_bytes(prior)
            raise
        report = f"{rel} 新增 {fn} 边界回归测试。"
        verdict = "PASS"
    else:
        head = git(work, "rev-parse", "HEAD").strip()
        after = gate(work, folder / f"{n}.tap")
        if after != before + 1:
            raise ValueError("Missing test")
        diff = git(work, "diff", base)
        if (
            git(work, "status", "--porcelain")
            or git(work, "rev-parse", "HEAD").strip() != head
            or git(work, "diff", "--name-only", base).splitlines() != [rel]
            or not target.read_text().startswith(original)
            or diff != (folder / f"{n}.diff").read_text()
            or evidence(baseline) != baseline_info
        ):
            raise ValueError("Web 验证期间代码或基线发生变化")
        proof = (
            f"执行机 Git 核查 · 基线 {base} · HEAD {head} · 工作区干净 · 仅追加 {rel}，原始测试完整。"
            f"\nGit diff SHA256 {hashlib.sha256(diff.encode()).hexdigest()}"
        )
        latest = evidence(folder / f"{n}.tap")
        request = (
            prompt
            + context
            + "\n"
            + proof
            + (
                "\n历史阶段分别执行，已核对各自 TAP 与账本摘要。\n"
                + "\n".join(verified_taps)
                if verified_taps
                else ""
            )
            + f"\n当前第 {n} 轮 {phase}。"
            + "\n以下为执行机本阶段在断网容器运行 node --test --test-reporter=tap *.test.mjs 的原始统计与文件摘要。"
            + "\n请按验收项核对执行机证据，区分执行机实测与模型审阅。无需模型再次执行命令，禁止声称自己执行。缺证据的验收项必须标 NOT_RUN 并返回 PARTIAL。\n"
            + baseline_info
            + "\n"
            + latest
        )
        (folder / f"{n}.prompt").write_text(request)
        if on_receipt:
            on_receipt(
                proof + "\n执行机基线 " + baseline_info.splitlines()[0] + "\n" + latest
            )
        data, session = go_review.review(phase, model, request, key)
        if (
            evidence(folder / f"{n}.tap") != latest
            or evidence(baseline) != baseline_info
        ):
            raise ValueError("TAP changed during review")
        report, verdict = data["report"], data["verdict"]
    return dict(
        verdict=verdict,
        report=report
        + ("\n" + proof if proof else "")
        + "\n执行机基线 "
        + baseline_info.splitlines()[0]
        + f"\n\n执行机记录 · {base[:10]} · Web {before} → {after}/{after} PASS · {n}.tap\n"
        + (latest if proof else evidence(folder / f"{n}.tap")),
    ), session
