import json

import pytest
import web_edit
import worker


@pytest.mark.parametrize(
    "change",
    [
        {"before": "a", "after": "b"},
        {"before": "ab", "after": "ab"},
        {"before": "missing", "after": "b"},
        {"before": "ab", "after": "b", "path": "outside"},
        {"before": "ab", "after": "x" * 4097},
        {"before": "ab", "after": "x\n" * 61},
        {"before": "ab", "after": "\x00"},
        {"before": "ab", "after": []},
    ],
)
def test_reject_bad_change(change):
    with pytest.raises(ValueError):
        web_edit.apply_change("aab", json.dumps(change))


@pytest.fixture
def sample(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    web = repo / "web"
    web.mkdir(parents=True)
    (web / "x.mjs").write_text("export const f=x=>x;\n")
    (web / "x.test.mjs").write_text("// fixed\n")
    for command in [
        ("init",),
        ("config", "user.name", "Fixture"),
        ("config", "user.email", "fixture@example.org"),
        ("add", "web"),
        ("commit", "-m", "initial"),
    ]:
        worker.git(repo, *command)
    settings = dict(
        module="x",
        revision=worker.git(repo, "rev-parse", "HEAD").strip(),
        function="f",
        review_cases=[dict(args=[2], expected=2)],
    )
    cfg = dict(
        projects={"demo": repo},
        public_review_projects=["demo"],
        web_edits={"demo": settings},
        routes={
            "default": {"adapter": "go-web-edit", "model": web_edit.go_review.route}
        },
    )
    job = dict(
        task=dict(project="demo", title="Example", grade="S"),
        phase="develop",
        run="r",
        lease="l",
        history=[],
    )

    def gate(root, log):
        log.write_text("# tests 1\n# pass 1\n")
        return 1

    monkeypatch.setattr(web_edit.web_cases, "gate", gate)
    monkeypatch.setattr(
        web_edit.go_review,
        "run",
        lambda *a: ('{"before":"x=>x","after":"x=>x+1"}', "dev"),
    )
    return job, cfg, tmp_path


def test_source_only_and_policy_pin(sample):
    job, cfg, base = sample
    data = worker.execute(*sample)
    assert data["verdict"] == "PASS"
    work = base / "r/src"
    assert worker.git(work, "diff", "--name-only", "HEAD~1").strip() == "web/x.mjs"
    job["history"].append(dict(data, phase="develop"))
    job["phase"] = "review"
    cfg["web_edits"]["demo"]["review_cases"][0]["expected"] = 3
    result = worker.execute(*sample)
    assert result["verdict"] == "BLOCKED" and "policy changed" in result["report"]


def test_rollback(sample, monkeypatch):
    def fail(root, log):
        if log.name == "1.tap":
            raise ValueError("failed gate")
        log.write_text("# pass 1\n")
        return 1

    monkeypatch.setattr(web_edit.web_cases, "gate", fail)
    assert worker.execute(*sample)["verdict"] == "BLOCKED"
    assert not worker.git(sample[-1] / "r/src", "status", "--porcelain")


def test_no_fallback(sample):
    job, cfg, base = sample
    cfg["routes"]["default"] = {"model": "local", "command": ["never-execute"]}
    result = worker.execute(*sample)
    assert result["verdict"] == "BLOCKED" and "禁止切换" in result["report"]


def test_revision_pin(sample):
    job, cfg, base = sample
    cfg["web_edits"]["demo"]["revision"] = "changed"
    assert worker.execute(*sample)["verdict"] == "BLOCKED"
    assert not (base / "r/baseline.tap").exists()


def test_removing_config_cannot_change_adapter_mid_run(sample):
    job, cfg, base = sample
    data = worker.execute(*sample)
    assert data["verdict"] == "PASS"
    job["history"].append(dict(data, phase="develop"))
    job["phase"] = "review"
    del cfg["web_edits"]
    cfg["routes"]["default"] = {"model": "local", "command": ["never-execute"]}
    result = worker.execute(*sample)
    assert result["verdict"] == "BLOCKED" and "禁止切换" in result["report"]


@pytest.mark.parametrize("passed", [True, False])
def test_edit_review_timeout_preserves_gate_receipt(sample, monkeypatch, passed):
    job, cfg, root = sample
    first = worker.execute(*sample)
    assert first["verdict"] == "PASS"
    job.update(phase="review", history=[dict(first, phase="develop")])

    def gate(work, setting, log):
        log.write_text(
            "private log\n# tests 1\n# " + ("pass" if passed else "fail") + " 1\n"
        )
        log.with_suffix(".mjs").write_text("// independent")
        return passed

    def timeout(*args):
        raise TimeoutError("private response")

    monkeypatch.setattr(web_edit, "acceptance", gate)
    monkeypatch.setattr(web_edit.go_review, "review", timeout)
    r = worker.execute(*sample)
    assert r["verdict"] == "BLOCKED"
    assert worker.triage_open(r["report"]) == 1 and "private" not in r["report"]
    assert "独立验收 " + ("PASS" if passed else "FAIL") in r["report"]
    assert web_edit.web_cases.evidence(root / "r/2.tap") in r["report"]


def test_invalid_review_body_is_not_saved_even_after_gates(sample, monkeypatch):
    job, cfg, root = sample
    job.update(phase="review", history=[dict(worker.execute(*sample), phase="develop")])

    def accept(work, setting, log):
        log.write_text("# pass 1\n")
        log.with_suffix(".mjs").write_text("// approved input")
        return True

    monkeypatch.setattr(web_edit, "acceptance", accept)
    monkeypatch.setattr(
        web_edit.go_review,
        "review",
        lambda *a: (
            {"verdict": "PASS", "report": "private answer missing count"},
            "other",
        ),
    )
    r = worker.execute(*sample)
    assert r["verdict"] == "BLOCKED" and worker.triage_open(r["report"]) == 1
    assert "private answer" not in r["report"] and not (root / "r/2.raw").exists()
    assert "独立验收 PASS" in r["report"]
