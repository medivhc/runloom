"""Pinned, public multi-module worktrees. Never execute candidate code on the host."""

from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

import go_review
from web_edit import apply_change


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def inputs(work: Path, policy: dict, folder: Path, git) -> tuple[dict, dict, str]:
    base = (folder / "base").read_text().strip()
    names = policy["files"]
    if (
        not isinstance(names, list)
        or not 1 <= len(names) <= 16
        or not all(isinstance(name, str) for name in names)
        or len(names) != len(set(names))
        or base != policy["revision"]
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", policy["image"])
        or git(work, "status", "--porcelain")
        or not set(git(work, "diff", "--name-only", base).splitlines()) <= set(names)
    ):
        raise ValueError("Invalid project policy, revision or unapproved changes")
    python = names[0].endswith(".py")
    sources = {}
    for name in names:
        path = work / name
        if (
            not re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.(?:py|mjs|js)", name, re.ASCII)
            or (path.suffix == ".py") != python
            or path.name in ("suite.py", "suite.mjs")
            or not path.is_file()
            or path.resolve() != path.absolute()
            or path.stat().st_size > 32000
            or git(work, "ls-files", "--", name).strip() != name
        ):
            raise ValueError("Invalid or untracked project source")
        sources[name] = path.read_bytes().decode()
    suites = {}
    for role in ("regression", "acceptance"):
        path = Path(policy[role])
        if (
            not path.is_absolute()
            or path.suffix != (".py" if python else ".mjs")
            or not path.is_file()
            or path.resolve() != path
            or path.is_relative_to(work.resolve())
            or not 0 < path.stat().st_size <= 64000
        ):
            raise ValueError("Require external test suite")
        suites[role] = path.read_bytes()
    if suites["regression"] == suites["acceptance"]:
        raise ValueError("Provide separate independent tests")
    stamp = digest(
        json.dumps(
            [policy, {k: digest(v) for k, v in suites.items()}], sort_keys=True
        ).encode()
    )
    return sources, suites, stamp


def candidate(sources: dict, answer: str) -> dict:
    edits = json.loads(answer)
    if not isinstance(edits, dict) or not edits or not set(edits) <= set(sources):
        raise ValueError("Expected changes to authorized files only")
    result = sources.copy()
    for name, edit in edits.items():
        result[name] = apply_change(sources[name], json.dumps(edit))
        if len(result[name].encode()) > 32000:
            raise ValueError("Oversized candidate")
    return result


def gate(sources: dict, image: str, suite: bytes, log: Path) -> dict:
    """Use a separate read-only snapshot and a fixed runner for each suite."""
    name = "runloom-project-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        root.chmod(0o755)
        for rel, data in sources.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            for parent in path.parents:
                if parent == root:
                    break
                parent.chmod(0o755)
            path.write_bytes(data.encode())
            path.chmod(0o444)
        python = next(iter(sources)).endswith(".py")
        cmd = ["python", "-B", "suite.py"] if python else ["node", "suite.mjs"]
        (root / cmd[-1]).write_bytes(suite)
        (root / cmd[-1]).chmod(0o444)
        args = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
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
            image,
            *cmd,
        ]
        try:
            with log.open("wb") as stream:
                proc = subprocess.run(
                    args, stdout=stream, stderr=subprocess.STDOUT, timeout=60
                )
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, timeout=10
            )
            raise
        raw = log.read_bytes()
        if proc.returncode or raw.rstrip().splitlines()[-1:] != [b"ACCEPTANCE_OK"]:
            raise ValueError("Independent gate failed: " + log.name)
        return dict(log=log.name, log_sha256=digest(raw), suite_sha256=digest(suite))


def stage(job, work, folder, policy, model, key, prompt, git):
    phase = job["phase"]
    write = phase in ("develop", "fix")
    if model not in (go_review.route, go_review.alternate) or (
        write and model != go_review.route
    ):
        raise ValueError("Unsupported project route")
    sources, suites, stamp = inputs(work, policy, folder, git)
    lock = folder / "project-policy.sha256"
    if not lock.exists() and phase in ("grill", "develop") and not job["history"]:
        lock.write_text(stamp)
    if not lock.exists() or lock.read_text() != stamp:
        raise ValueError("Project policy changed")
    n = len(job["history"]) + 1
    request = (
        prompt + "\nPublic source data:\n" + json.dumps(sources, ensure_ascii=False)
    )
    if len(request.encode()) > 90000:
        raise ValueError("Project context too large")
    prompt_file = folder / f"{n}.prompt"
    if phase in ("grill", "contract-review"):
        prompt_file.write_text(request)
        return go_review.review(phase, model, request, key)

    changes = sources
    if write:
        if phase == "develop":
            gate(
                sources,
                policy["image"],
                suites["regression"],
                folder / f"{n}.baseline.log",
            )
        request += (
            "\nOnly return one strict JSON object keyed by file path, e.g. "
            '{"a.py":{"before":"old","after":"new"},"b.py":{"before":"old","after":"new"}}. '
            "Each change replaces a unique substring exactly once. One replacement per modified file. "
            "Use only listed files. At most 60 lines and 4096 UTF-8 bytes per field. No tools or Markdown."
        )
        prompt_file.write_text(request)
        answer, session = go_review.run(request, key, model)
        changes = candidate(sources, answer)

    proof = dict(
        revision=policy["revision"],
        policy=stamp,
        files={k: digest(v.encode()) for k, v in changes.items()},
    )
    for role, suite in suites.items():
        proof[role] = gate(changes, policy["image"], suite, folder / f"{n}.{role}.log")
    receipt = json.dumps(proof, sort_keys=True)
    (folder / f"{n}.proof.json").write_text(receipt)
    if inputs(work, policy, folder, git) != (sources, suites, stamp):
        raise ValueError("Project changed during validation")
    if not write:
        request += (
            "\n执行机本阶段以独立断网容器分别运行回归和验收脚本，均返回 ACCEPTANCE_OK。"
            "以下为实测摘要。审阅代码和摘要，区分执行机测试与模型评审，未知项标 NOT_RUN。\n"
            + receipt
        )
        prompt_file.write_text(request)
        result, session = go_review.review(phase, model, request, key)
        result["report"] += "\n执行机验收记录 " + receipt
        return result, session

    changed = [k for k in sources if sources[k] != changes[k]]
    try:
        for path in changed:
            (work / path).write_bytes(changes[path].encode())
        if set(git(work, "diff", "HEAD", "--name-only").splitlines()) != set(changed):
            raise ValueError("Unexpected source changes")
        git(work, "commit", "-m", f"{phase} {job['run']}", "--", *changed)
    except Exception:
        for path in changed:
            (work / path).write_bytes(sources[path].encode())
        raise
    return dict(verdict="PASS", report="隔离回归与验收通过 " + receipt), session
