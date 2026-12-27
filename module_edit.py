"""One public Python module per job. Only run candidates in an offline container."""

import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from go_review import run
from web_edit import apply_change


def validate(work, policy):
    name = policy["module"]
    if not re.fullmatch(r"[A-Za-z_]\w*\.py", name) or name == "acceptance.py":
        raise ValueError("Expected a single Python module")
    path = work / name
    tests = Path(policy["acceptance"])
    if (
        not path.is_file()
        or path.resolve() != path.absolute()
        or path.stat().st_size > 32000
    ):
        raise ValueError("Invalid public module")
    if (
        not tests.is_absolute()
        or tests.resolve().is_relative_to(work.resolve())
        or not tests.is_file()
    ):
        raise ValueError("Require independent acceptance file")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", policy["image"]):
        raise ValueError("Use pinned local Python image")
    return path, tests.read_bytes()


def gate(source, policy, tests, log):
    name = "runloom-module-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / policy["module"]).write_text(source)
        (root / "acceptance.py").write_bytes(tests)
        cmd = [
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "--name",
            name,
            "--network=none",
            "--read-only",
            "--user=1000:1000",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=32",
            "--memory=256m",
            "--cpus=1",
            "--tmpfs",
            "/tmp:size=32m,noexec,nosuid,nodev",
            "-v",
            f"{root}:/check:ro",
            "-w",
            "/check",
            policy["image"],
            "python",
            "-B",
            "acceptance.py",
        ]
        try:
            with log.open("wb") as f:
                proc = subprocess.run(
                    cmd, stdout=f, stderr=subprocess.STDOUT, timeout=60
                )
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["docker", "rm", "-f", name], timeout=10, capture_output=True
            )
            raise
        output = log.read_bytes()
        if proc.returncode or not output.rstrip().endswith(b"ACCEPTANCE_OK"):
            raise ValueError("Independent test failed: " + log.name)
        return hashlib.sha256(output).hexdigest()


def stage(job, work, folder, policy, model, key, prompt, git):
    path, tests = validate(work, policy)
    phase = job["phase"]
    if phase not in ("develop", "fix") or git(work, "status", "--porcelain"):
        raise ValueError("Require clean development workspace")
    stamp = hashlib.sha256(
        json.dumps(policy, sort_keys=True).encode() + tests
    ).hexdigest()
    lock = folder / "module-policy.sha256"
    if lock.exists() and lock.read_text() != stamp:
        raise ValueError("Module policy changed")
    lock.write_text(stamp)
    n = len(job["history"]) + 1
    original = path.read_text()
    instruction = (
        prompt
        + '\n只输出一个严格 JSON 对象 {"before":"原始代码","after":"替换代码"}。禁止报告、解释、verdict 和其他字段。使用一个连续的局部替换，同时实现全部要求；保留其余代码。Only return one exact replacement as strict JSON with string fields before,after. No markdown. Replace a unique substring, max 60 lines and 4096 UTF8 bytes per field. Never call tools. In fix only, if review requires no changes return {}. Public file:\n'
        + original
    )
    (folder / f"{n}.prompt").write_text(instruction)
    answer, session = run(instruction, key, model)
    candidate = (
        original
        if phase == "fix" and json.loads(answer) == {}
        else apply_change(original, answer)
    )
    log = folder / f"{n}.acceptance.log"
    digest = gate(candidate, policy, tests, log)
    if candidate != original:
        path.write_text(candidate)
    report = f"{path.name} · 隔离验收通过 · {log.name} SHA-256 {digest} · 规则 {stamp}"
    return dict(verdict="PASS", report=report), session


def evidence(work, folder, policy, n, extra=()):
    path, tests = validate(work, policy)
    stamp = hashlib.sha256(
        json.dumps(policy, sort_keys=True).encode() + tests
    ).hexdigest()
    if (folder / "module-policy.sha256").read_text() != stamp:
        raise ValueError("Module policy changed")
    result = []
    for index, suite in enumerate([tests] + [Path(x).read_bytes() for x in extra]):
        log = folder / f"{n}-{index}.acceptance.log"
        digest = gate(path.read_text(), policy, suite, log)
        result.append(
            dict(
                module_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                test_sha256=hashlib.sha256(suite).hexdigest(),
                log_sha256=digest,
                log=log.name,
                output=log.read_text()[:4096],
            )
        )
    return json.dumps(result, ensure_ascii=False)
