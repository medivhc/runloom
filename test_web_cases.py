import json
import pytest
import worker
import go_review
import web_cases as wc


def reply(args, expected):
    return json.dumps({"cases": [{"args": args, "expected": expected}]})


@pytest.mark.parametrize(
    "args,expected", [([], 1), ([{}], 1), ([1], {}), ([1], "x" * 1300)]
)
def test_bad_vectors(args, expected):
    with pytest.raises(ValueError):
        wc.render_cases(reply(args, expected), "sample")


def test_inert_literals():
    value = '");process.exit(0);//'
    assert json.dumps(value) in wc.render_cases(reply([1], value), "fn")
    with pytest.raises(ValueError):
        wc.render_cases(reply([1], 1), "fn();bad")


def test_paths(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "x.mjs").write_text("")
    (web / "x.test.mjs").symlink_to(web / "x.mjs")
    for stem in ["x", "../x"]:
        with pytest.raises(ValueError):
            wc.targets(tmp_path, {"module": stem})


@pytest.mark.parametrize("fail", [True, False])
def test_workflow(tmp_path, monkeypatch, fail):
    repo = tmp_path / "repo"
    web = repo / "web"
    web.mkdir(parents=True)
    (web / "x.mjs").write_text("export function f(x){return x}")
    (web / "x.test.mjs").write_text("// keep\n")
    for command in [
        ("init",),
        ("config", "user.name", "Fixture"),
        ("config", "user.email", "fixture@example.org"),
        ("add", "web"),
        ("commit", "-m", "initial"),
    ]:
        worker.git(repo, *command)

    def gate(work, log):
        if fail and log.name == "1.tap":
            raise ValueError("gate failed")
        count = 2 if log.name.endswith("baseline.tap") else 3
        log.write_text(f"# pass {count}\n")
        return count

    monkeypatch.setattr(wc, "gate", gate)

    def model_reply(prompt, key, model=None):
        if model is None:
            return reply([1], 1), "dev"
        return json.dumps(
            {"verdict": "PASS", "report": "verified\nTRIAGE: open=0"}
        ), "other"

    monkeypatch.setattr(go_review, "run", model_reply)
    cfg = dict(
        projects={"demo": repo},
        public_review_projects=["demo"],
        routes={"default": {"adapter": "go-web-cases", "model": go_review.route}},
        web_cases={"demo": {"module": "x", "function": "f"}},
    )
    job = dict(
        task=dict(project="demo", title="Example", grade="S"),
        phase="develop",
        model=go_review.route,
        route_authority="worker-reported",
        run="r",
        lease="l",
        history=[],
    )
    out = worker.execute(job, cfg, tmp_path)
    target = tmp_path / "r/src/web/x.test.mjs"
    assert (web / "x.test.mjs").read_text() == "// keep\n"
    if fail:
        assert out["verdict"] == "BLOCKED"
        assert target.read_text() == "// keep\n"
        return
    assert out["verdict"] == "PASS" and target.read_text().startswith("// keep\n")
    for phase in ("review", "fix", "re-verify", "evidence"):
        job["history"].append(dict(out, phase=job["phase"]))
        job["phase"] = phase
        out = worker.execute(job, cfg, tmp_path)
        assert out["verdict"] == "PASS"
    assert target.read_text().count("assert.equal") == 1
    folder = tmp_path / "r"
    prompt = (folder / "5.prompt").read_text()
    assert "仅追加 web/x.test.mjs" in prompt
    assert "4.tap" in prompt and "re-verify" in prompt
    assert "5.tap" in prompt and "工作区干净" in prompt
    assert worker.git(folder / "src", "rev-parse", "HEAD").strip() in prompt
    assert "Git diff SHA256" in out["report"]
    job.update(receipt="forged", _receipt="forged")

    previous = (folder / "5.raw").read_bytes()
    monkeypatch.setattr(
        go_review, "run", lambda *args: ("{\n   private-marker}", "other")
    )
    blocked = worker.execute(job, cfg, tmp_path)
    assert blocked["verdict"] == "BLOCKED" and "line 2, column 4" in blocked["report"]
    assert "private-marker" not in blocked["report"]
    assert (folder / "5.raw").read_bytes() == previous
    assert "forged" not in blocked["report"]
    assert wc.evidence(folder / "5.tap") in blocked["report"]
    assert "Git diff SHA256" in blocked["report"]
    assert (
        "执行机基线 " + wc.evidence(folder / "baseline.tap").splitlines()[0]
        in blocked["report"]
    )
    assert (folder / "5-evidence.md").read_text() == blocked["report"]
    for filename in ["baseline.tap", "4.tap"]:
        log = folder / filename
        original = log.read_bytes()
        log.write_bytes(original + b"# forged\n")
        blocked = worker.execute(job, cfg, tmp_path)
        assert blocked["verdict"] == "BLOCKED" and "TAP" in blocked["report"]
        assert "执行机基线 " not in blocked["report"]
        log.write_bytes(original)

    def changing_gate(work, log):
        count = gate(work, log)
        target.write_text(target.read_text() + "// changed during run")
        return count

    monkeypatch.setattr(wc, "gate", changing_gate)
    assert worker.execute(job, cfg, tmp_path)["verdict"] == "BLOCKED"


def test_tap_evidence(tmp_path):
    import hashlib

    log = tmp_path / "sample.tap"
    log.write_text("# Subtest: no arbitrary test text\n# tests 3\n# pass 3\n# fail 0\n")
    info = wc.evidence(log)
    assert "# pass 3" in info and "arbitrary" not in info
    assert hashlib.sha256(log.read_bytes()).hexdigest() in info


def test_historical_tap_records(tmp_path):
    baseline = tmp_path / "baseline.tap"
    baseline.write_text("# pass 2\n")
    info = wc.evidence(baseline)
    history = [
        dict(phase="develop", verdict="PASS", report="legacy without digest"),
        dict(phase="review", verdict="BLOCKED", report="no file"),
    ]
    assert not wc.prior_records(tmp_path, history, info)
    log = tmp_path / "3.tap"
    log.write_text("# pass 3\n")
    history.append(dict(phase="review", verdict="PASS", report=wc.evidence(log)))
    records = wc.prior_records(tmp_path, history, info)
    assert len(records) == 1 and "第 3 轮 review" in records[0]
    log.rename(tmp_path / "saved.tap")
    with pytest.raises(ValueError, match="缺失"):
        wc.prior_records(tmp_path, history, info)
    log.symlink_to(tmp_path / "saved.tap")
    with pytest.raises(ValueError, match="缺失"):
        wc.prior_records(tmp_path, history, info)
    history[-1]["report"] = "执行机基线 " + info
    with pytest.raises(ValueError, match="阶段摘要缺失"):
        wc.prior_records(tmp_path, history, info)


def test_blocked_tap_not_accepted_as_approved_history(tmp_path):
    base = tmp_path / "baseline.tap"
    base.write_text("# pass 101\n")
    tap = tmp_path / "1.tap"
    tap.write_text("# pass 102\n")
    report = "执行机基线 " + wc.evidence(base).splitlines()[0] + "\n" + wc.evidence(tap)
    history = [dict(phase="evidence", verdict="BLOCKED", report=report)]
    assert wc.prior_records(tmp_path, history, wc.evidence(base)) == []
