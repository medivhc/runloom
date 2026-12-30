"""Owner-directed fixes and independent re-verification on an isolated ledger."""

from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest
import worker
from test_evolution import board
from test_access import api
from test_submissions import approve, claim, prepare, register, submit

OPEN = "TRIAGE: open=1\n- [ ] rounding regression"
CLOSED = "TRIAGE: open=0\n- [x] rounding regression"


def pending(board):
    (item,) = [d for d in board("state")["decisions"] if not d["choice"]]
    return item


def request_path(item):
    return f"decisions/{item['id']}/resolve"


def open_review(board, grade="S"):
    submit(board, prepare(board, grade), "dev")
    job = claim(board, "review")
    submit(board, job, "peer", "APPROVED_WITH_NOTES", OPEN)
    return pending(board)


@pytest.mark.parametrize("grade", ["S", "M", "L"])
def test_return_and_recheck(board, grade):
    first = open_review(board, grade)
    assert first["can_request_fix"]
    assert board("runs/" + first["run"])["pending"][0]["id"] == first["id"]
    assert first["target"] == ("evidence" if grade == "S" else "re-verify")
    assert any(d.get("can_request_fix") for d in board("state?limit=1")["decisions"])
    for actor in ("member", "viewer", "worker", "coordinator"):
        board(request_path(first), actor, 403, choice="request_fix")
    assert not any(
        d.get("can_request_fix") for d in board("state", "member")["decisions"]
    )
    assert not board("claim", "worker", projects=["demo"])
    current = first
    for index in range(2):
        path = request_path(current)
        board(path, choice="request_fix")
        for choice in ("approve", "drop", "request_fix"):
            board(path, "owner", 409, choice=choice)
        fix = claim(board, "fix")
        assert fix["run"] == first["run"] and fix["history"][-1]["report"] == OPEN
        submit(board, fix, "dev")
        verify = claim(board, "re-verify")
        assert verify["triage_required"] is True
        ticket = str(index + 1) * 32
        for text in ("missing", "TRIAGE: open=0\n- [ ] still open", "TRIAGE: open=-1"):
            submit(
                board,
                verify,
                "verify",
                report=text,
                code=422,
                delivery=ticket,
                triage_required=False,
            )
        for _ in range(2):
            submit(
                board,
                verify,
                "verify",
                report=CLOSED if index else OPEN,
                delivery=ticket,
            )
        if not index:
            current = pending(board)
            assert current["can_request_fix"] and current["id"] != first["id"]
            assert board("runs/" + first["run"])["pending"][0]["id"] == current["id"]
            assert not board("claim", "worker", projects=["demo"])
            event = board("runs/" + first["run"])["history"][-1]
            assert event["signal"] == "TRIAGE" and event["triage_open"] == 1
    final = claim(board, "product-review" if grade == "L" else "evidence")
    assert final["run"] == first["run"] and final["history"][-1]["triage_open"] == 0
    state = board("state")
    assert len(state["tasks"]) == len(state["runs"]) == 1
    fixes = [d for d in state["decisions"] if d["choice"] == "request_fix"]
    assert len(fixes) == 2 and all(
        d["resolved"] and not d.get("can_request_fix") for d in fixes
    )
    assert (
        sum(
            e["event"] == "决策 · 退回修复" and e["detail"] == first["run"]
            for e in state["events"]
        )
        == 2
    )


def test_recheck_legacy_plain_prose_allowed_but_explicit_findings_must_be_resolved(
    board,
):
    submit(board, prepare(board, "M"), "dev")
    submit(board, claim(board, "review"), "peer", report=CLOSED)
    job = claim(board, "re-verify")
    submit(board, job, "verify", report="TRIAGE: open=0\n- [ ] unresolved", code=422)
    submit(board, job, "verify", report=OPEN)
    assert pending(board)["can_request_fix"]
    approve(board, "evidence")
    claim(board, "evidence")


@pytest.mark.parametrize("phase", ["weak", "blocked", "changes", "archive"])
def test_unrelated_decisions_cannot_be_repurposed(board, phase):
    submit(board, prepare(board, review="dev" if phase == "weak" else "peer"), "dev")
    job = claim(board, "review")
    if phase == "weak":
        submit(board, job, "dev", report=CLOSED)
    elif phase == "archive":
        submit(board, job, "peer", report=OPEN)
        approve(board, "evidence")
        submit(board, claim(board, "evidence"), "dev", report="verified fixture")
    else:
        submit(
            board,
            job,
            "peer",
            "BLOCKED" if phase == "blocked" else "CHANGES_REQUESTED",
            OPEN,
        )
    d = pending(board)
    assert not d.get("can_request_fix")
    board(request_path(d), "owner", 409, choice="request_fix", can_request_fix=True)
    assert pending(board) == d


def test_requires_original_worker_capability_and_retains_pause(board):
    d = open_review(board)
    board(
        "heartbeat",
        "worker",
        projects=["demo"],
        phases=["evidence"],
        routes={"default": "dev"},
    )
    board(request_path(d), "owner", 409, choice="request_fix")
    assert pending(board) == d
    register(board)
    board("agents/pause", name="worker", paused=True)
    board(request_path(d), choice="request_fix")
    assert not board("claim", "worker", projects=["demo"])
    board("agents/pause", name="worker", paused=False)
    assert claim(board, "fix")["run"] == d["run"]


def test_concurrent_approval_and_return_have_one_winner(api):
    board, client, team = api
    item = open_review(board)
    gate = Barrier(2)

    def resolve(choice):
        gate.wait(timeout=10)
        response = client.post(
            "/api/" + request_path(item),
            json={"choice": choice},
            headers={"Authorization": "Bearer " + team["owner"]},
        )
        return response.status_code, choice

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(resolve, ["approve", "request_fix"]))
    assert [code for code, _ in results] == [200, 409]
    winner = results[0][1]
    assert board("state")["decisions"][0]["choice"] == winner
    claim(board, "fix" if winner == "request_fix" else "evidence")


def test_worker_preserves_invalid_recheck_locally(board, tmp_path, monkeypatch):
    item = open_review(board)
    board(request_path(item), choice="request_fix")
    submit(board, claim(board, "fix"), "dev")
    job = claim(board, "re-verify")
    cfg = dict(
        projects={"demo": tmp_path},
        routes={"default": dict(model="verify", command=["stub"])},
    )
    monkeypatch.setattr(worker, "git", lambda *a: "fixture")

    def adapter(*args, **kwargs):
        assert (
            "TRIAGE: open=N" in kwargs["input"]
            and "rounding regression" in kwargs["input"]
        )
        from subprocess import CompletedProcess

        return CompletedProcess(
            args, 0, json.dumps(dict(report="unverified", verdict="PASS")), ""
        )

    monkeypatch.setattr(worker.adapter_io, "run", adapter)
    result = worker.execute(job, cfg, tmp_path)
    assert result["verdict"] == "BLOCKED" and "unverified" not in result["report"]
    (saved,) = (tmp_path / job["run"]).glob("*.triage-rejected-*.json")
    assert json.loads(saved.read_text())["report"] == "unverified"
    board("result", "worker", **result)
    assert pending(board)["target"] == "re-verify"


def test_return_cannot_bypass_weak_recheck_or_archive_gate(board):
    item = open_review(board)
    board(request_path(item), choice="request_fix")
    register(board, **{"re-verify": "dev"})
    submit(board, claim(board, "fix"), "dev")
    submit(board, claim(board, "re-verify"), "dev", report=CLOSED)
    weak = pending(board)
    assert "同模型" in weak["reason"] and not weak.get("can_request_fix")
    approve(board, "evidence")
    submit(
        board, claim(board, "evidence"), "dev", report="checked the rounding boundary"
    )
    assert pending(board)["target"] == "done"
    assert board("state")["tasks"][0]["status"] == "awaiting_decision"


def test_recheck_signals_survive_without_sharing_report(board):
    item = open_review(board)
    board(request_path(item), choice="request_fix")
    submit(board, claim(board, "fix"), "dev")
    submit(board, claim(board, "re-verify"), "verify", report="NOT_RUN\n" + OPEN)
    inbox = board("agent/inbox", "coordinator")
    event = next(e for e in inbox["captures"] if e["phase"] == "re-verify")
    assert event["signals"] == ["TRIAGE", "NOT_RUN"] and event["triage_open"] == 1
    assert "rounding regression" not in json.dumps(inbox)
    assert pending(board)["can_request_fix"]
