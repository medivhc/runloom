import json
from pathlib import Path

import pytest

import go_review
import project_edit
import verify_project
import worker


@pytest.fixture()
def sample(tmp_path, monkeypatch):
    cfg = verify_project.setup(tmp_path, "sha256:" + "a" * 64)
    job = dict(
        run="cross",
        lease="fixture",
        phase="develop",
        history=[],
        task=dict(project="demo", grade="S", title="two modules"),
    )
    monkeypatch.setattr(go_review, "run", verify_project.generate)
    monkeypatch.setattr(go_review, "review", verify_project.review)
    monkeypatch.setattr(worker, "credential", lambda: "fixture")
    return cfg, job, tmp_path / "runs"


def fake_gate(sources, image, suite, log):
    log.write_text("ACCEPTANCE_OK")
    return dict(log=log.name, suite_sha256=project_edit.digest(suite))


def test_cross_module_blind_review_and_policy_pin(sample, monkeypatch):
    cfg, job, base = sample
    monkeypatch.setattr(project_edit, "gate", fake_gate)
    folder = base / job["run"]
    result = worker.execute(job, cfg, base)
    assert result["verdict"] == "PASS"
    assert (
        len(worker.git(folder / "src", "diff", "--name-only", "HEAD~1").splitlines())
        == 2
    )
    assert not worker.git(cfg["projects"]["demo"], "status", "--porcelain")
    job.update(
        phase="review", history=[dict(result, phase="develop", report="developer-only")]
    )
    result = worker.execute(job, cfg, base)
    assert result["verdict"] == "PASS" and result["model"] == go_review.alternate
    prompt = (folder / "2.prompt").read_text()
    assert "developer-only" not in prompt and "suite_sha256" in prompt
    cfg["routes"]["review"]["adapter"] = "go-review"
    assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"
    cfg["routes"]["review"]["adapter"] = "go-project"
    Path(cfg["project_edits"]["demo"]["acceptance"]).write_text("changed")
    assert "policy changed" in worker.execute(job, cfg, base)["report"]


def test_independent_failure_preserves_all_sources(sample, monkeypatch):
    cfg, job, base = sample

    def reject(*args):
        if args[-1].name.endswith("acceptance.log"):
            raise ValueError("rejected")
        return fake_gate(*args)

    monkeypatch.setattr(project_edit, "gate", reject)
    result = worker.execute(job, cfg, base)
    assert result["verdict"] == "BLOCKED" and "rejected" in result["report"]
    work = base / job["run"] / "src"
    assert not worker.git(work, "status", "--porcelain")
    assert (
        worker.git(work, "rev-parse", "HEAD").strip()
        == cfg["project_edits"]["demo"]["revision"]
    )


@pytest.mark.parametrize(
    "name",
    [
        "../outside.py",
        "pricing/money.py",
        "pricing/input.mjs",
        "/etc/config.py",
        "suite.py",
    ],
)
def test_invalid_paths(sample, name):
    cfg, job, base = sample
    cfg["project_edits"]["demo"]["files"][1] = name
    assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"


def test_outside_edit_and_unapproved_project(sample, monkeypatch):
    cfg, job, base = sample
    with pytest.raises(ValueError):
        project_edit.candidate(
            {"a.py": "a"}, json.dumps({"b.py": {"before": "a", "after": "b"}})
        )
    monkeypatch.setattr(
        go_review, "run", lambda *args: pytest.fail("unexpected model request")
    )
    cfg["public_review_projects"] = []
    assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"


def test_public_javascript_with_independent_mjs_suites(tmp_path):
    work = tmp_path / "src"
    work.mkdir()
    (work / "widget.js").write_text("function ok(){return true}")
    (work / "math.mjs").write_text("export default 1")
    (tmp_path / "base").write_text("ref")
    for name in ("regression", "acceptance"):
        (tmp_path / f"{name}.mjs").write_text(
            f'// {name}\nconsole.log("ACCEPTANCE_OK")'
        )

    def git(_, op, *args):
        return args[-1] if op == "ls-files" else ""

    policy = dict(
        revision="ref",
        files=["widget.js", "math.mjs"],
        image="sha256:" + "a" * 64,
        regression=str(tmp_path / "regression.mjs"),
        acceptance=str(tmp_path / "acceptance.mjs"),
    )
    sources, suites, _ = project_edit.inputs(work, policy, tmp_path, git)
    assert set(sources) == set(policy["files"]) and set(suites) == {
        "regression",
        "acceptance",
    }
    with pytest.raises(ValueError):
        project_edit.inputs(
            work,
            dict(policy, acceptance=str(tmp_path / "acceptance.js")),
            tmp_path,
            git,
        )
