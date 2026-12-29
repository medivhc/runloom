"""Real Git worktrees. The gate and model are local fixtures."""

import io
import json

import pytest

import go_review
import project_edit
import self_scope
import self_worker
from test_self_worker import setup
import verify_project
import worker


@pytest.fixture
def prior(tmp_path, monkeypatch):
    cfg = setup(tmp_path, "sha256:" + "a" * 64)
    self_worker.bind_runs(tmp_path, cfg["url"])
    task = dict(
        id="abc", title="test", project=self_scope.PROJECT, grade="S", self_granted=True
    )
    task["self_binding"] = self_scope.binding(task, cfg["self_scope"])
    job = dict(
        run="f71223344556", phase="develop", history=[], lease="lease", task=task,
        model=go_review.route, route_authority="worker-reported",
    )

    def fake_gate(sources, image, suite, log):
        log.write_text("ACCEPTANCE_OK")
        return dict(
            log=log.name,
            log_sha256=project_edit.digest(log.read_bytes()),
            suite_sha256=project_edit.digest(suite),
        )

    monkeypatch.setattr(project_edit, "gate", fake_gate)
    monkeypatch.setattr(go_review, "run", verify_project.generate)
    monkeypatch.setattr(go_review, "review", verify_project.review)
    monkeypatch.setattr(worker, "credential", lambda: "fixture")
    for phase in ("develop", "review", "evidence"):
        job.update(phase=phase, model=go_review.alternate if phase == "review" else go_review.route)
        result = worker.execute(job, cfg, tmp_path / "runs")
        assert result["verdict"] == "PASS", result["report"]
        job["history"].append(dict(result, phase=phase, by=self_scope.WORKER))
    folder = tmp_path / "runs" / job["run"]
    original = (tmp_path / "acceptance.py").read_bytes()
    assert original not in (folder / "3.prompt").read_bytes()
    assert "evidence_retry_grants" not in cfg
    grant = dict(
        run=job["run"],
        stage_number=4,
        policy=cfg["self_scope"]["stamp"],
        public_suite_sha256=dict(acceptance=project_edit.digest(original)),
    )
    return cfg, job, folder, grant


def attach(root, cfg, g):
    stream = io.BytesIO(g if isinstance(g, bytes) else json.dumps(g).encode())
    self_worker.attach_grant(root, cfg, stream)


def test_scoped_once(tmp_path, prior):
    cfg, job, folder, grant = prior
    public = worker.capabilities(cfg)
    attach(tmp_path, cfg, grant)
    assert worker.capabilities(cfg) == public
    result = worker.execute(job, cfg, tmp_path / "runs")
    assert result["verdict"] == "PASS", result["report"]
    prompt = (folder / "4.prompt").read_bytes()
    assert (tmp_path / "acceptance.py").read_bytes() in prompt
    assert (tmp_path / "regression.py").read_bytes() not in prompt
    assert (folder / "project-policy.sha256").read_text() == grant["policy"]
    assert job["run"] not in cfg["evidence_retry_grants"]
    with pytest.raises(ValueError):
        attach(tmp_path, cfg, grant)


@pytest.mark.parametrize(
    "case",
    [
        "bool",
        "earlier",
        "later",
        "policy",
        "empty",
        "unknown",
        "wrong-hash",
        "path",
        "extra",
        "duplicate",
        "nested-duplicate",
        "large",
        "pending",
        "prompt",
        "proof",
        "artifacts",
        "symlink",
        "prior",
        "receipt",
        "suite",
        "moved",
        "blocked",
    ],
)
def test_reject_invalid_self_grant(tmp_path, prior, case):
    cfg, job, folder, g = prior
    if case == "bool":
        g["stage_number"] = True
    if case == "earlier":
        g["stage_number"] = 3
    if case == "later":
        g["stage_number"] = 5
    if case == "policy":
        g["policy"] = "0" * 64
    if case == "empty":
        g["public_suite_sha256"] = {}
    if case == "unknown":
        g["public_suite_sha256"]["anything"] = "0" * 64
    if case == "wrong-hash":
        g["public_suite_sha256"]["acceptance"] = "1" * 64
    if case == "path":
        g["run"] = "../test"
    if case == "extra":
        g["private-marker"] = "123"
    if case == "duplicate":
        g = ('{ "run":"private-marker",' + json.dumps(g)[1:]).encode()
    if case == "nested-duplicate":
        g = (
            json.dumps(g)
            .replace('"acceptance":', '"acceptance":"private-marker","acceptance":')
            .encode()
        )
    if case == "large":
        g = json.dumps(g).encode() + b" " * 5000
    if case == "pending":
        (folder / "pending.json").touch()
    if case == "prompt":
        (folder / "4.prompt").touch()
    if case == "proof":
        (folder / "4.proof.json").touch()
    if case == "artifacts":
        (folder / "4-evidence.md").touch()
    if case == "symlink":
        (folder / "4.prompt").symlink_to("not-created")
    if case == "prior":
        report = folder / "3-evidence.md"
        report.rename(tmp_path / "report")
        report.symlink_to(tmp_path / "report")
    if case == "receipt":
        (folder / "3.proof.json").write_text("{}")
    if case == "suite":
        (tmp_path / "acceptance.py").write_text("print('changed')")
    if case == "moved":
        (folder / "src/pricing/money.py").write_text("changed")
    if case == "blocked":
        (folder / "3-evidence.md").write_text("BLOCKED")
    with pytest.raises(ValueError) as caught:
        attach(tmp_path, cfg, g)
    assert "private-marker" not in str(caught.value)
    assert "evidence_retry_grants" not in cfg


@pytest.mark.parametrize(
    "fault",
    [
        "history",
        "author",
        "phase",
        "binding",
        "approval",
        "suite",
        "source",
        "after-send",
    ],
)
def test_claim_rechecks_approval_before_single_disclosure(
    tmp_path, prior, fault, monkeypatch
):
    cfg, job, folder, g = prior
    attach(tmp_path, cfg, g)
    if fault == "history":
        job["history"][-1]["report"] += "changed"
    if fault == "author":
        job["history"][-1]["by"] = "worker"
    if fault == "phase":
        job["history"][-1]["phase"] = "review"
    if fault == "binding":
        job["task"]["self_binding"] = "stale"
    if fault == "approval":
        job["task"]["self_granted"] = False
    if fault == "source":
        src = folder / "src"
        (src / "pricing/money.py").write_text("changed")
        worker.git(src, "commit", "-am", "change after reviewer grant")
    if fault == "suite":
        (tmp_path / "regression.py").write_text("changed")
    calls = []

    def stop(phase, model, prompt, key):
        calls.append(prompt)
        raise TimeoutError()

    monkeypatch.setattr(go_review, "review", stop)
    result = worker.execute(job, cfg, tmp_path / "runs")
    assert result["verdict"] == "BLOCKED"
    if fault == "after-send":
        assert len(calls) == 1
        assert (tmp_path / "acceptance.py").read_text() in calls[0]
        assert job["run"] not in cfg["evidence_retry_grants"]
        with pytest.raises(ValueError):
            attach(tmp_path, cfg, g)
        before = {p.name: p.read_bytes() for p in folder.glob("4.*") if p.is_file()}
        first = (folder / "4-evidence.md").read_bytes()
        retry = worker.execute(job, cfg, tmp_path / "runs")
        assert len(calls) == 1 and retry["verdict"] == "BLOCKED"
        assert all(
            (folder / name).read_bytes() == content for name, content in before.items()
        )
        assert (folder / "4.first-report.md").read_bytes() == first
    else:
        assert not calls


def test_explicit_startup_registers_grant_once(tmp_path, monkeypatch, prior):
    cfg, job, folder, grant = prior
    reached = []
    monkeypatch.setenv("RUNLOOM_SELF_TOKEN", "standin")
    monkeypatch.setattr(worker, "cfg", None, raising=False)
    monkeypatch.setattr(go_review, "preflight", lambda model: None)
    monkeypatch.setattr(go_review, "credential", lambda: "fixture")
    monkeypatch.setattr(worker, "serve", lambda: reached.append(worker.cfg))
    monkeypatch.chdir(tmp_path)
    import os

    previous = os.umask(0o077)
    try:
        self_worker.main(tmp_path, grant_stream=io.BytesIO(json.dumps(grant).encode()))
    finally:
        os.umask(previous)
    assert len(reached) == 1
    assert reached[0]["evidence_retry_grants"] == {job["run"]: grant}
    assert worker.capabilities(reached[0]) == worker.capabilities(cfg)
    assert "evidence_retry_grants" not in self_worker.configuration(tmp_path, "standin")


@pytest.mark.parametrize("name", ["3.acceptance.log", "3.regression.log"])
def test_previous_gate_log_bound(tmp_path, prior, name):
    cfg, job, folder, grant = prior
    path = folder / name
    path.write_text("out of date")
    with pytest.raises(ValueError):
        attach(tmp_path, cfg, grant)
    path.rename(tmp_path / "raw")
    (tmp_path / "raw").write_text("ACCEPTANCE_OK")
    path.symlink_to(tmp_path / "raw")
    with pytest.raises(ValueError):
        attach(tmp_path, cfg, grant)


@pytest.mark.parametrize(
    "name",
    [
        "3.acceptance.log",
        "3.proof.json",
        "3-evidence.md",
        "4.prompt",
        "pending.json",
        "4.regression.log",
        "4.diff",
    ],
)
def test_grant_revalidated_before_any_prompt(tmp_path, prior, monkeypatch, name):
    cfg, job, folder, g = prior
    attach(tmp_path, cfg, g)
    (folder / name).write_text("not original")
    monkeypatch.setattr(go_review, "review", lambda *_: pytest.fail("unapproved call"))
    result = worker.execute(job, cfg, tmp_path / "runs")
    assert result["verdict"] == "BLOCKED"
    assert (folder / name).read_text() == "not original"
    assert not cfg["evidence_retry_grants"]
    assert not (folder / "4.disclosure.json").exists()


def test_dont_forward_prior_disclosure_in_quoted_history(tmp_path, prior, monkeypatch):
    cfg, job, folder, g = prior
    attach(tmp_path, cfg, g)
    prompts = []
    marker = "secret previous disclosure in a reviewer quote"

    def answer(phase, model, prompt, key):
        prompts.append(prompt)
        return dict(
            verdict="PARTIAL",
            report="NOT_RUN\n"
            + marker
            + "\n"
            + (tmp_path / "acceptance.py").read_text(),
        ), "fixture"

    monkeypatch.setattr(go_review, "review", answer)
    for n in range(2):
        result = worker.execute(job, cfg, tmp_path / "runs")
        assert result["verdict"] == "PARTIAL"
        job["history"].append(dict(result, phase="evidence", by=self_scope.WORKER))
    assert marker in (folder / "4-evidence.md").read_text()
    assert marker not in prompts[1]
    assert json.dumps((tmp_path / "acceptance.py").read_text())[1:-1] not in prompts[1]
