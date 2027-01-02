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
        model=go_review.route,
        route_authority="worker-reported",
        history=[],
        task=dict(project="demo", grade="S", title="two modules"),
    )
    monkeypatch.setattr(go_review, "run", verify_project.generate)
    monkeypatch.setattr(go_review, "review", verify_project.review)
    monkeypatch.setattr(worker, "credential", lambda: "fixture")
    return cfg, job, tmp_path / "runs"


def fake_gate(sources, image, suite, log):
    log.write_text("ACCEPTANCE_OK")
    return dict(
        log=log.name,
        log_sha256=project_edit.digest(log.read_bytes()),
        suite_sha256=project_edit.digest(suite),
    )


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
        phase="review",
        model=go_review.alternate,
        history=[dict(result, phase="develop", report="developer-only")],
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


@pytest.mark.parametrize("allow", [False, True])
def test_suite_disclosure_only_in_authorized_evidence(sample, monkeypatch, allow):
    cfg, job, base = sample
    policy = cfg["project_edits"]["demo"]
    scripts = {r: Path(policy[r]).read_bytes() for r in ("acceptance", "regression")}
    if allow:
        policy["public_suite_sha256"] = {
            "acceptance": project_edit.digest(scripts["acceptance"])
        }

    def gate(sources, image, suite, log):
        proof = fake_gate(sources, image, suite, log)
        proof["log_sha256"] = project_edit.digest(log.read_bytes())
        return proof

    monkeypatch.setattr(project_edit, "gate", gate)
    for n, phase in enumerate(("develop", "review", "evidence"), 1):
        job.update(phase=phase, model=go_review.alternate if phase == "review" else go_review.route)
        result = worker.execute(job, cfg, base)
        assert result["verdict"] == "PASS"
        job["history"].append(dict(result, phase=phase))
        request = (base / job["run"] / f"{n}.prompt").read_bytes()
        assert scripts["regression"] not in request
        disclose = allow and phase == "evidence"
        assert (scripts["acceptance"] in request) == disclose
        assert ("原始输出".encode() in request) == disclose
        assert scripts["acceptance"] not in result["report"].encode()
        if phase == "evidence":
            assert b"NOT_RUN" in request and b"PARTIAL" in request


def test_disclosure_does_not_publish_wrapped_output_or_path(sample):
    cfg, job, base = sample
    script = b"print('ACCEPTANCE_OK')\n"
    sha = project_edit.digest(script)
    policy = dict(
        acceptance="/private/owner/path.py", public_suite_sha256={"acceptance": sha}
    )
    record = dict(
        suite_sha256=sha,
        log_sha256=project_edit.digest(b"private info\nACCEPTANCE_OK\n"),
    )
    public = project_edit.disclosure(
        policy, {"acceptance": script}, {"acceptance": record}
    )
    assert script.decode() in public
    assert "private" not in public and "原始输出" not in public
    record["suite_sha256"] = "bad"
    with pytest.raises(ValueError, match="receipt"):
        project_edit.disclosure(policy, {"acceptance": script}, {"acceptance": record})


@pytest.mark.parametrize("bad", ["mismatch", "oversize", "invalid", "unknown", "late"])
def test_unapproved_disclosure_fails_closed(sample, monkeypatch, bad):
    cfg, job, base = sample
    policy = cfg["project_edits"]["demo"]
    monkeypatch.setattr(project_edit, "gate", fake_gate)
    if bad == "late":
        result = worker.execute(job, cfg, base)
        assert result["verdict"] == "PASS"
        job.update(phase="evidence", model=go_review.route, history=[dict(result, phase="develop")])
    script = Path(policy["acceptance"])
    if bad == "oversize":
        script.write_bytes(b"x" * (project_edit.PUBLIC_SUITE_LIMIT + 1))
    if bad == "invalid":
        script.write_bytes(b"\xff")
    role = "extra" if bad == "unknown" else "acceptance"
    policy["public_suite_sha256"] = {
        role: "0" * 64
        if bad == "mismatch"
        else project_edit.digest(script.read_bytes())
    }

    def forbidden(*args):
        pytest.fail("model received unapproved request")

    monkeypatch.setattr(go_review, "run", forbidden)
    monkeypatch.setattr(go_review, "review", forbidden)
    result = worker.execute(job, cfg, base)
    assert result["verdict"] == "BLOCKED"


def test_evidence_only_grant_bound_to_prior_run_and_stage(sample, monkeypatch):
    cfg, job, base = sample
    monkeypatch.setattr(project_edit, "gate", fake_gate)
    for phase in ("develop", "review", "evidence"):
        job.update(phase=phase, model=go_review.alternate if phase == "review" else go_review.route)
        result = worker.execute(job, cfg, base)
        assert result["verdict"] == "PASS"
        job["history"].append(dict(result, phase=phase))
    root = base / job["run"]
    script = Path(cfg["project_edits"]["demo"]["acceptance"]).read_bytes()
    assert script not in (root / "3.prompt").read_bytes()
    grant = dict(
        run=job["run"],
        stage_number=4,
        policy=(root / "project-policy.sha256").read_text(),
        public_suite_sha256={"acceptance": project_edit.digest(script)},
    )
    for changes in (
        dict(run="another"),
        dict(stage_number=5),
        dict(policy="changed"),
        dict(public_suite_sha256={"acceptance": "bad"}),
    ):
        cfg["evidence_retry_grants"] = {job["run"]: grant | changes}
        assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"
    cfg["evidence_retry_grants"] = {job["run"]: grant}
    result = worker.execute(job, cfg, base)
    assert result["verdict"] == "PASS"
    assert script in (root / "4.prompt").read_bytes()
    job["history"].append(dict(result, phase="evidence"))
    assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"


def test_bound_receipt_survives_review_error(sample, monkeypatch):
    cfg, job, root = sample
    monkeypatch.setattr(project_edit, "gate", fake_gate)
    for phase in ("develop", "review"):
        job.update(phase=phase, model=go_review.alternate if phase == "review" else go_review.route)
        r = worker.execute(job, cfg, root)
        assert r["verdict"] == "PASS"
        job["history"].append(dict(r, phase=phase))
    job.update(phase="evidence", model=go_review.route, receipt="fake", machine_record="fake")

    def timed_out(*a):
        raise TimeoutError("secret response")

    monkeypatch.setattr(go_review, "review", timed_out)
    result = worker.execute(job, cfg, root)
    folder = root / job["run"]
    assert result["verdict"] == "BLOCKED" and "secret" not in result["report"]
    assert result["report"].endswith(
        "执行机门禁摘要 " + (folder / "3.proof.json").read_text()
    )
    assert "fake" not in result["report"]

    def reject(*a):
        raise ValueError("gate rejected")

    monkeypatch.setattr(project_edit, "gate", reject)
    next_result = worker.execute(job, cfg, root)
    assert next_result["verdict"] == "BLOCKED"
    assert "执行机门禁摘要" not in next_result["report"]


@pytest.mark.parametrize("field", ["log", "suite_sha256", "log_sha256"])
def test_unbound_machine_gate_stops_before_model(sample, monkeypatch, field):
    cfg, job, root = sample
    monkeypatch.setattr(project_edit, "gate", fake_gate)
    first = worker.execute(job, cfg, root)
    assert first["verdict"] == "PASS"
    job.update(phase="review", model=go_review.alternate, history=[dict(first, phase="develop")])

    def missing(*args):
        data = fake_gate(*args)
        data.pop(field)
        return data

    monkeypatch.setattr(project_edit, "gate", missing)
    monkeypatch.setattr(
        go_review, "review", lambda *_: pytest.fail("sent invalid receipt")
    )
    r = worker.execute(job, cfg, root)
    assert r["verdict"] == "BLOCKED" and "Inconsistent gate receipt" in r["report"]
    assert worker.triage_open(r["report"]) == 1 and "执行机门禁摘要" not in r["report"]


def test_subscription_project_pipeline_pins_backend_and_never_reads_api_key(sample, monkeypatch, tmp_path):
    cfg, job, base = sample
    cli = tmp_path / "existing-opencode"
    cli.write_text("fixture")
    dev, reviewer = "opencode-go/deepseek-v4.1-flash", "opencode-go/iceman-contributor-free"
    subscription = dict(cli=str(cli), version="v2.5.1", developer=dev, reviewer=reviewer)
    cfg["project_subscriptions"] = {"demo": subscription}
    def route(model):
        return dict(adapter="opencode-project-subscription", model=model)
    cfg["routes"] = {"default": route(dev), "review": route(reviewer), "evidence": route(reviewer)}
    job["model"] = dev
    import adapter_io
    import command_policy
    # The actual worker transport must allow the pinned CLI, not require an
    # unrestricted host command route or a direct API credential.
    try:
        policy = command_policy.install(cfg)
        policy.check([str(cli), "--version"])
    finally:
        adapter_io.set_policy(None)
    monkeypatch.setattr(project_edit, "gate", fake_gate)
    monkeypatch.setattr(worker, "credential", lambda: pytest.fail("API credential accessed"))
    monkeypatch.setattr(go_review, "run", lambda *_: pytest.fail("direct API generation"))
    monkeypatch.setattr(go_review, "review", lambda *_: pytest.fail("direct API review"))
    calls = []

    def generate(model, prompt, path, version):
        assert (model, path, version) == (dev, str(cli), "v2.5.1")
        assert "Public source data" in prompt and "unique substring" in prompt
        calls.append(model)
        return verify_project.generate()

    def review(model, prompt, path, version):
        assert (model, path, version) == (reviewer, str(cli), "v2.5.1")
        assert "suite_sha256" in prompt and "developer-only" not in prompt
        calls.append(model)
        return verify_project.review("review")

    monkeypatch.setattr(go_review, "subscription_text", generate)
    monkeypatch.setattr(go_review, "subscription_report", review)
    first = worker.execute(job, cfg, base)
    assert first["verdict"] == "PASS", first["report"]
    folder = base / job["run"]
    assert (folder / "project-subscription.sha256").is_file()
    assert len(worker.git(folder / "src", "diff", "--name-only", "HEAD~1").splitlines()) == 2
    job.update(phase="review", model=reviewer,
               history=[dict(first, phase="develop", report="developer-only")])
    subscription["version"] = "v2.5.2"
    assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"
    assert calls == [dev]
    subscription["version"] = "v2.5.1"
    second = worker.execute(job, cfg, base)
    assert second["verdict"] == "PASS", second["report"]
    assert "review_scores" in (folder / "2.prompt").read_text()
    assert calls == [dev, reviewer]
    # Even with an altered local route and removed config an existing run
    # cannot fall back to direct API credentials or a different adapter.
    del cfg["project_subscriptions"]
    cfg["routes"]["review"] = dict(adapter="go-project", model=go_review.alternate)
    job["model"] = go_review.alternate
    assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"
    assert calls == [dev, reviewer]
    assert not worker.git(cfg["projects"]["demo"], "status", "--porcelain")


def test_subscription_project_rejects_same_model_and_missing_configuration(sample, tmp_path):
    cfg, job, base = sample
    job["model"] = "opencode-go/deepseek-v4.1-flash"
    cfg["routes"]["default"] = dict(adapter="opencode-project-subscription", model=job["model"])
    assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"
    cli = tmp_path / "existing-opencode"
    cli.write_text("fixture")
    cfg["project_subscriptions"] = {"demo": dict(
        cli=str(cli), version="v2.5.1", developer=job["model"], reviewer=job["model"]
    )}
    assert worker.execute(job, cfg, base)["verdict"] == "BLOCKED"
    assert not (base / job["run"] / "src").exists()
