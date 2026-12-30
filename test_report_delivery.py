"""Worker boundary tests. No external adapters, models or project data."""

import json
import sys

import pytest

import api_policy
import delivery
import go_review
import ledger
import project_edit
import worker
from test_evolution import board
from test_project_edit import fake_gate, sample
from test_submissions import claim, prepare, submit
from test_worker_binding import config


def sized(size):
    prefix = "TRIAGE: open=0\nprivate-marker🚦\n"
    count, rest = divmod(size - len(prefix.encode()), 3)
    return prefix + "界" * count + "x" * rest


@pytest.mark.parametrize("phase", ["review", "re-verify", "evidence"])
@pytest.mark.parametrize("case", ["exact", "over", "surrogate"])
def test_report_boundary_and_replay(board, tmp_path, phase, case):
    cfg, _, _ = config(tmp_path)
    initial = prepare(board, "M" if phase == "re-verify" else "S")
    submit(board, initial, "dev")
    review = claim(board, "review")
    if phase != "review":
        submit(board, review, "peer", report="TRIAGE: open=1")
        decision = next(d for d in board("state")["decisions"] if not d["choice"])
        rework = phase == "re-verify"
        board(
            "decisions/" + decision["id"] + "/resolve",
            choice="request_fix" if rework else "approve",
        )
        if rework:
            submit(board, claim(board, "fix"), "dev")
    job = review if phase == "review" else claim(board, phase)
    text = sized(api_policy.REPORT_LIMIT + (case == "over"))
    if case == "surrogate":
        text = "TRIAGE: open=0\nprivate-marker\ud800"
    original = dict(verdict="PASS", report=text)
    raw = tmp_path / "result.json"
    raw.write_text(json.dumps(original))
    adapter = tmp_path / "adapter.py"
    adapter.write_text(
        "import sys\nfrom pathlib import Path\nprint(Path(sys.argv[1]).read_text())\n"
    )
    cfg["routes"]["default"] = dict(
        model=job["model"], command=[sys.executable, str(adapter), str(raw)]
    )
    result = worker.execute(job, cfg, tmp_path / "runs")
    folder = tmp_path / "runs" / job["run"]
    n = len(job["history"]) + 1
    assert result["run"] == job["run"] and result["lease"] == job["lease"]
    assert result["model"] == job["model"]
    assert (folder / f"{n}-{ledger.files[phase]}").read_text() == result["report"]
    rejected = list(folder.glob(f"{n}.report-rejected-*.json"))
    if case == "exact":
        assert result["verdict"] == "PASS" and result["report"] == text and not rejected
    else:
        assert result["verdict"] == "BLOCKED"
        assert "private-marker" not in json.dumps(result)
        assert ("256 KiB" if case == "over" else "Unicode") in result["report"]
        assert len(result["report"].encode()) < 1024
        assert len(rejected) == 1 and rejected[0].stat().st_mode & 0o777 == 0o600
        assert json.loads(rejected[0].read_bytes()) == original
        if phase != "evidence":
            assert worker.triage_open(result["report"]) == 1
        assert not (folder / "lessons.md").exists()
    path = delivery.stage(folder, job, result, "fixture")
    packet = json.loads(path.read_bytes())["body"]
    assert board("result", "worker", **packet)
    # Lost acknowledgement: replay the original outbox. Never rewrite the receipt.
    delivery.send(
        path, "fixture", worker.files, lambda op, body: board(op, "worker", **body)
    )
    assert not path.exists()
    history = board("runs/" + job["run"])["history"]
    assert len(history) == n and history[-1]["report"] == result["report"]
    if case != "exact":
        assert not (folder / ledger.files[phase]).exists()
        state = board("state")
        assert state["tasks"][0]["status"] == "awaiting_decision"
        assert [d["target"] for d in state["decisions"] if not d["choice"]] == [phase]
        assert board("claim", "worker", projects=["demo"]) is None


def test_oversized_development_never_commits_local_change(tmp_path):
    cfg, repo, marker = config(tmp_path)
    stub = tmp_path / "fixture.py"
    stub.write_text(stub.read_text().replace("'synthetic execution'", "'t'*262145"))
    job = dict(
        task=dict(title="check", project="demo", grade="S"),
        run="run",
        phase="develop",
        model="dev",
        route_authority="worker-reported",
        history=[],
        lease="lease",
    )
    result = worker.execute(job, cfg, tmp_path / "runs")
    work = tmp_path / "runs/run/src"
    assert result["verdict"] == "BLOCKED" and marker.exists()
    assert (work / "change.txt").is_file() and not (repo / "change.txt").exists()
    assert worker.git(work, "rev-parse", "HEAD") == worker.git(
        repo, "rev-parse", "HEAD"
    )


def test_assembled_report_includes_proof_in_limit(sample, monkeypatch):
    cfg, job, root = sample
    monkeypatch.setattr(project_edit, "gate", fake_gate)
    first = worker.execute(job, cfg, root)
    job.update(
        phase="review",
        model=go_review.alternate,
        history=[dict(first, phase="develop")],
    )

    def review(*args):
        go_review.usage.set(dict(input=13, output=23, usd=0))
        return dict(verdict="PASS", report=sized(api_policy.REPORT_LIMIT)), "peer"

    monkeypatch.setattr(go_review, "review", review)
    result = worker.execute(job, cfg, root)
    proof = (root / job["run"] / "2.proof.json").read_text()
    assert result["verdict"] == "BLOCKED" and result["session"] == "peer"
    assert result["usage"] == dict(input=13, output=23, usd=0)
    assert "private-marker" not in result["report"] and "256 KiB" in result["report"]
    assert result["report"].endswith("执行机门禁摘要 " + proof)
    (saved,) = (root / job["run"]).glob("2.report-rejected-*.json")
    assert json.loads(saved.read_bytes())["report"].endswith("执行机验收记录 " + proof)


def test_blocked_diagnostic_cannot_overflow_again(sample, monkeypatch):
    cfg, job, root = sample
    monkeypatch.setattr(project_edit, "gate", fake_gate)
    first = worker.execute(job, cfg, root)
    job.update(
        phase="review",
        model=go_review.alternate,
        history=[dict(first, phase="develop")],
    )

    def fail(*args, on_receipt, **kwargs):
        on_receipt("private-diagnostic" + "x" * api_policy.REPORT_LIMIT)
        raise TimeoutError("not public")

    monkeypatch.setattr(project_edit, "stage", fail)
    result = worker.execute(job, cfg, root)
    assert result["verdict"] == "BLOCKED" and worker.triage_open(result["report"]) == 1
    assert (
        "256 KiB" in result["report"] and "private-diagnostic" not in result["report"]
    )
    api_policy.check_report(result)
    (saved,) = (root / job["run"]).glob("2.report-rejected-*.json")
    assert "private-diagnostic" in json.loads(saved.read_bytes())["report"]


@pytest.mark.parametrize(
    "text,status", [(None, 422), (12, 422), ("\ud800", 422), ("x" * 262145, 413)]
)
def test_api_retains_wire_errors(text, status):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as rejected:
        api_policy.check_report({"report": text})
    assert rejected.value.status_code == status
