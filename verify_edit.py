"""Fault injection: real Git, API and Node containers, deterministic model fixtures."""

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import worker

ROOT = Path(__file__).resolve().parent
PROJECT = "nexus-next-pilot"


def simulate(src, directory, output):
    cfg = json.loads((ROOT / "worker.edit.example.json").read_text())
    revision = cfg["web_edits"][PROJECT]["revision"]
    repo = directory / "repo"
    worker.git(src, "clone", "--no-hardlinks", "--no-checkout", str(src), str(repo))
    worker.git(repo, "checkout", "--detach", revision)
    worker.git(repo, "config", "user.name", "Runloom test")
    worker.git(repo, "config", "user.email", "test@example.org")
    cfg["projects"][PROJECT] = repo
    os.environ["RUNLOOM_LEASE_TTL"] = "900"
    os.environ["DATA"] = str(directory / "service")
    import app

    client = TestClient(app.app)

    def post(path, actor="worker", code=200, **args):
        r = client.post(
            "/api/" + path,
            json=args,
            headers={"Authorization": "Bearer " + app.team[actor]},
        )
        assert r.status_code == code, r.text
        return r.json()

    title = (
        "R139 提取 secondsLeft 剩余毫秒变量 remainingMs，保持原有舍入、分钟边界与文案。"
    )
    post("heartbeat", **worker.capabilities(cfg))
    post("tasks", "member", title=title, grade="S", project=PROJECT, eta=5)
    original = "const s = Math.max(0, Math.round((deadlineMs - now) / 1000));"
    faulty = "const remainingMs = deadlineMs - now;\n  const s = Math.max(0, Math.floor(remainingMs / 1000));"
    changes = iter(
        [
            (original, faulty, "dev"),
            ("Math.floor(remainingMs / 1000)", "Math.round(remainingMs / 1000)", "fix"),
        ]
    )

    def generate(prompt, key):
        old, new, session = next(changes)
        if session == "fix":
            assert "59500" in prompt
        return json.dumps({"before": old, "after": new}), session

    def reviewer(phase, model, prompt, key):
        # Deliberately wrong PASS in review: the independent assertion must win.
        return dict(verdict="PASS", report="模拟评审通过\nTRIAGE: open=0"), phase

    with patch("go_review.run", generate), patch("go_review.review", reviewer):
        for phase in ["develop", "review", "fix", "re-verify", "evidence"]:
            job = post("claim", projects=[PROJECT])
            assert job["phase"] == phase, job["phase"]
            out = worker.execute(job, cfg, directory / "runs")
            print(phase, out["verdict"], flush=True)
            assert out["verdict"] == (
                "CHANGES_REQUESTED" if phase == "review" else "PASS"
            ), out["report"]
            if phase == "re-verify":
                post("result", code=409, **dict(out, session="fix"))
            post("result", **out)
    state = post("state", "owner")
    assert (
        state["decisions"][0]["target"] == "done"
        and state["tasks"][0]["status"] == "awaiting_decision"
    )
    assert not post("claim", projects=[PROJECT])
    folder = directory / "runs" / job["run"]
    work = folder / "src"
    assert (
        worker.git(work, "diff", "--name-only", revision).strip() == "web/questions.mjs"
    )
    assert not worker.git(repo, "status", "--porcelain")
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "README.txt",
            f"R139 · {revision}\n受控故障演练，模型结果为固定输入。Git、阶段转换和 Docker 测试实际执行。2.acceptance.tap 为预期失败。未合并。",
        )
        for f in folder.iterdir():
            if f.suffix in (".tap", ".diff", ".mjs"):
                z.write(f, f.name)
        z.writestr(
            "phases.json",
            json.dumps(
                [
                    dict(phase=h["phase"], verdict=h["verdict"], session=h["session"])
                    for h in post("runs/" + job["run"], "owner")["history"]
                ],
                indent=2,
            ),
        )
        z.writestr("final.patch", worker.git(work, "diff", revision))
    print("Approval pending; original checkout unchanged")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        simulate(Path(sys.argv[1]).resolve(), Path(tmp), Path(sys.argv[2]))
