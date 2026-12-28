import pytest
from test_evolution import board, cycle


@pytest.fixture
def feed(board, monkeypatch):
    repo = "example/repo"
    monkeypatch.setenv("RUNLOOM_ISSUES_REPO", repo)
    return (
        board,
        repo,
        dict(
            number=2,
            revision="a" * 64,
            updated="2026-01-01T00:00:00Z",
            title="untrusted title",
        ),
    )


def test_feed_and_drift(feed):
    post, repo, x = feed
    for _ in range(2):
        post("issues/sync", "coordinator", repo=repo, items=[x])
    assert len(post("state")["issues"]) == 1
    data = dict(repo=repo, number=2, revision=x["revision"], scope="仅测试边界条件")
    post("issues/goal", "coordinator", 403, **data)
    key = post("issues/goal", **data)["goal"]
    post("issues/goal", "owner", 409, **data)
    cycle(post)
    state = post("state")
    assert (
        not state["tasks"] and x["title"] not in state["evolution"]["goals"][0]["plan"]
    )
    x.update(revision="b" * 64)
    post("issues/sync", "coordinator", repo=repo, items=[x])
    post("goals/resolve", "owner", 409, id=key, action="approve")
    post("issues/reconfirm", "member", 403, repo=repo, goal=key, revision=x["revision"])
    post("issues/reconfirm", repo=repo, goal=key, revision=x["revision"])
    post("goals/resolve", id=key, action="approve")
    assert len(post("state")["tasks"]) == 1
    post("heartbeat", "worker", projects=["Runloom"], routes={"default": "a"})
    post("issues/sync", "coordinator", repo=repo, items=[])
    assert not post("claim", "worker", projects=["Runloom"])
    post("issues/sync", "coordinator", repo=repo, items=[x])
    assert post("claim", "worker", projects=["Runloom"])


def test_fail_closed(feed):
    post, repo, x = feed
    post("issues/sync", "member", 403, repo=repo, items=[x])
    post("issues/sync", "coordinator", 422, repo=repo, items=[x, x])
    assert not post("state")["issues"]
    post("issues/sync", "coordinator", repo=repo, items=[x])
    post("issues/sync", "coordinator", repo=repo, items=[])
    post(
        "issues/goal",
        "owner",
        409,
        repo=repo,
        number=2,
        revision=x["revision"],
        scope="仅测试",
    )


def test_review_packet_rechecks_git_and_logs(feed, tmp_path, monkeypatch):
    import json
    import zipfile
    import project_edit
    import prepare_change
    import worker
    import go_review
    import verify_project

    post, repo, x = feed
    monkeypatch.setenv("RUNLOOM_ISSUES_PROJECT", "demo")
    post("issues/sync", "coordinator", repo=repo, items=[x])
    key = post(
        "issues/goal", repo=repo, number=2, revision=x["revision"], scope="仅测试输入"
    )["goal"]
    cycle(post)
    post("goals/resolve", id=key, action="approve")
    cfg = verify_project.setup(tmp_path, "sha256:" + "a" * 64)
    post("heartbeat", "worker", **worker.capabilities(cfg))
    monkeypatch.setattr(worker, "credential", lambda: "fixture")
    monkeypatch.setattr(go_review, "run", verify_project.generate)
    monkeypatch.setattr(go_review, "review", verify_project.review)

    def gate(sources, image, suite, log):
        log.write_bytes(b"ACCEPTANCE_OK\n")
        return dict(
            log=log.name,
            log_sha256=project_edit.digest(log.read_bytes()),
            suite_sha256=project_edit.digest(suite),
        )

    monkeypatch.setattr(project_edit, "gate", gate)
    runs = tmp_path / "runs"
    for phase in ("develop", "review", "evidence"):
        job = post("claim", "worker", projects=["demo"])
        assert job["phase"] == phase
        post("result", "worker", **worker.execute(job, cfg, runs))
    db = tmp_path / "state.db"
    run = job["run"]
    output = tmp_path / "review.zip"
    info = prepare_change.packet(db, runs, run, output)
    with zipfile.ZipFile(output) as archive:
        assert (
            json.loads(archive.read("status.json")) == info and info["target"] == "done"
        )
        assert b"pricing/invoice.py" in archive.read("candidate.patch")
    with pytest.raises(FileExistsError):
        prepare_change.packet(db, runs, run, output)
    post("issues/sync", "coordinator", repo=repo, items=[])
    with pytest.raises(ValueError, match="current issue"):
        prepare_change.packet(db, runs, run, tmp_path / "other.zip")
    post("issues/sync", "coordinator", repo=repo, items=[x])
    base = runs / run / "base"
    old = base.read_text()
    base.write_text("a" * 40)
    with pytest.raises(ValueError, match="baseline"):
        prepare_change.packet(db, runs, run, tmp_path / "other.zip")
    base.write_text(old)
    (runs / run / "3.acceptance.log").write_text("changed")
    with pytest.raises(ValueError, match="log changed"):
        prepare_change.packet(db, runs, run, tmp_path / "other.zip")
