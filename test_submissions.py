"""Submission integrity, independent review and mandatory disposition gates."""

import pytest
from test_evolution import board  # noqa: F401
from verdicts import triage_open


def register(post, **changes):
    routes = {
        "default": "dev",
        "contract-review": "spec",
        "review": "peer",
        "re-verify": "verify",
    }
    routes.update(changes)
    post("heartbeat", "worker", projects=["demo"], routes=routes)


def claim(post, phase):
    job = post("claim", "worker", projects=["demo"])
    assert job["phase"] == phase
    return job


def submit(post, job, model, verdict="APPROVED", report="OK", code=200, **kwargs):
    return post(
        "result",
        "worker",
        code,
        run=job["run"],
        lease=job["lease"],
        session="test-" + str(len(job["history"])),
        model=model,
        verdict=verdict,
        report=report,
        **kwargs,
    )


def approve(post, target):
    item = next(d for d in post("state")["decisions"] if not d["choice"])
    assert item["target"] == target
    path = "decisions/" + item["id"] + "/resolve"
    post(path, "member", 403, choice="approve")
    post(path, "owner", choice="approve")
    assert any(
        e["event"] == "决策 · 批准 " + target and e["actor"] == "owner"
        for e in post("state")["events"]
    )


def prepare(post, grade="S", **routes):
    register(post, **routes)
    post("tasks", project="demo", grade=grade, title="coverage", eta=5)
    if grade != "S":
        submit(post, claim(post, "grill"), "dev")
        submit(post, claim(post, "contract-review"), "spec", "APPROVED_WITH_NOTES")
        approve(post, "develop")
    return claim(post, "develop")


def test_mismatched_model_fails_closed_and_audits(board):
    job = prepare(board)
    submit(board, job, "wrong", code=409)
    state = board("state")
    assert state["runs"][0]["history"] == []
    assert any(
        "模型路由不符" in e["event"] and e["detail"] == job["run"]
        for e in state["events"]
    )
    register(board, default="changed")
    for model in ("changed", "dev"):
        submit(board, job, model, code=409)
    register(board)
    submit(board, job, "dev", usage=dict(input=1, output=2, usd=True), code=422)
    submit(board, job, "dev")
    review = claim(board, "review")
    submit(board, review, "dev", report="TRIAGE: open=0", code=409)
    submit(board, review, "peer", report="TRIAGE: open=0")
    claim(board, "evidence")


@pytest.mark.parametrize("grade", ["M", "L"])
@pytest.mark.parametrize(
    "verdict", ["APPROVED", "APPROVED_WITH_NOTES", "CHANGES_REQUESTED"]
)
def test_review_routing(board, grade, verdict):
    job = prepare(board, grade)
    submit(board, job, "dev")
    submit(board, claim(board, "review"), "peer", verdict, "## TRIAGE\nOPEN: 0")
    if verdict == "CHANGES_REQUESTED":
        submit(board, claim(board, "fix"), "dev")
    verify = claim(board, "re-verify")
    review = next(h for h in verify["history"] if h["phase"] == "review")
    assert review["verdict"] == verdict and review["triage_open"] == 0
    assert not review["weak"]
    submit(board, verify, "verify", "APPROVED_WITH_NOTES")
    claim(board, "product-review" if grade == "L" else "evidence")


@pytest.mark.parametrize("phase", ["review", "re-verify"])
def test_same_model_requires_owner(board, phase):
    job = prepare(board, "M", **{phase: "dev"})
    submit(board, job, "dev")
    submit(
        board,
        claim(board, "review"),
        "dev" if phase == "review" else "peer",
        "APPROVED_WITH_NOTES",
        "TRIAGE: open=0",
    )
    if phase == "re-verify":
        submit(board, claim(board, "re-verify"), "dev")
    state = board("state")
    assert state["runs"][0]["history"][-1]["weak"] is True
    assert state["tasks"][0]["status"] == "awaiting_decision"
    assert "同模型" in state["decisions"][0]["reason"]
    assert not board("claim", "worker", projects=["demo"])
    target = "re-verify" if phase == "review" else "evidence"
    approve(board, target)
    claim(board, target)


def test_triage_required_and_owner_resolves_open_items(board):
    job = prepare(board)
    submit(board, job, "dev")
    review = claim(board, "review")
    for invalid in ["missing", "TRIAGE: open=-1", "TRIAGE: open=0\nTRIAGE: open=2"]:
        assert triage_open(invalid) is None
        submit(board, review, "peer", report=invalid, code=422)
    submit(board, review, "peer", report="## TRIAGE\n开放项：2")
    assert not board("claim", "worker", projects=["demo"])
    state = board("state")
    assert "2 个开放项" in state["decisions"][0]["reason"]
    approve(board, "evidence")
    submit(board, claim(board, "evidence"), "dev", "APPROVED_WITH_NOTES", "NOT_RUN")
    assert board("state")["decisions"][0]["target"] == "evidence"
