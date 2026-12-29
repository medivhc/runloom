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
        model=web_edit.go_review.route,
        route_authority="worker-reported",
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
    # Simulate a claim matching the new local label: adapter policy is a
    # separate guard, which this test must still exercise.
    job["model"] = "local"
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
    # Simulate a claim matching the new local label: adapter policy is a
    # separate guard, which this test must still exercise.
    job["model"] = "local"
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


@pytest.mark.parametrize("adapter", ["go-web-cases", "go-web-edit"])
@pytest.mark.parametrize("fault", ["syntax", "duplicate", "transport"])
def test_web_write_rejects_bad_reply(sample, monkeypatch, adapter, fault):
    job, cfg, root = sample
    cfg["routes"]["default"]["adapter"] = adapter
    if adapter == "go-web-cases":
        del cfg["web_edits"]
        cfg["web_cases"] = {"demo": {"module": "x", "function": "f"}}
        answer = r'{"cases":"private-marker","c\u0061ses":[{"args":[1],"expected":1}]}'

        def gate(work, log):
            count = 1 if log.name.endswith("baseline.tap") else 2
            log.write_text(f"# pass {count}\n")
            return count

        monkeypatch.setattr(web_edit.web_cases, "gate", gate)
    else:
        answer = r'{"before":"x=>x","after":"private-marker","aft\u0065r":"x=>x+1"}'
    reason = f"JSON, duplicate key, {len(answer)} characters"
    if fault == "syntax":
        answer = '{"private-marker":\n}'
        reason = f"JSON syntax, line 2, column 1, {len(answer)} characters"
    elif fault == "transport":
        reason = "Web model request failed"

    def fake_run(prompt, key):
        web_edit.go_review.usage.set({"input": 2, "output": 1})
        if fault == "transport":
            raise ValueError("private-marker " + key)
        return answer, "dev"

    monkeypatch.setattr(worker, "credential", lambda: "fixture-key")
    monkeypatch.setattr(web_edit.go_review, "run", fake_run)
    result = worker.execute(*sample)
    assert result["verdict"] == "BLOCKED"
    assert result["usage"] == {"input": 2, "output": 1}
    folder = root / "r"
    assert (folder / "1-develop-report.md").read_text() == result["report"]
    assert result["report"].endswith(reason)
    assert not (folder / "1.raw").exists() and not (folder / "1.tap").exists()
    assert not worker.git(folder / "src", "status", "--porcelain")
    assert (
        worker.git(folder / "src", "rev-parse", "HEAD").strip()
        == (folder / "base").read_text()
    )
    for token in (b"private-marker", b"fixture-key"):
        assert token not in json.dumps(result).encode()
        assert all(token not in f.read_bytes() for f in folder.iterdir() if f.is_file())


@pytest.mark.parametrize(
    "answer,reason",
    [
        (r'{"cases":[{"args":[1],"expected":0,"expected":1}]}', "duplicate key"),
        (r'{"cases":[{"args":["\ud800"],"expected":1}]}', "Unicode"),
        (r'{"cases":[{"args":[1],"expected":1}],"\udc00":0}', "Unicode"),
        ('{"cases":[{"args":[1],"expected":1}],"extra":1e999}', "non-finite"),
        ('{"cases":[{"args":[1],"expected":1,"extra":0}]}', "Invalid Web case"),
        ('{"cases":[{"args":[1]}]}', "Invalid Web case"),
        ('{"cases":[null]}', "Invalid Web case"),
        ("[]", "Invalid Web case"),
    ],
)
def test_strict_case_schema(answer, reason):
    with pytest.raises(ValueError, match=reason):
        web_edit.web_cases.render_cases(answer, "f")


@pytest.mark.parametrize(
    "answer,reason",
    [
        (r'{"before":"x","after":"\udc00"}', "Unicode"),
        ('{"before":"x","after":NaN}', "non-finite"),
        ("[" * 10000 + "]" * 10000, "invalid value or nesting"),
    ],
)
def test_strict_edit_schema(answer, reason):
    with pytest.raises(ValueError, match=reason):
        web_edit.apply_change("x", answer)


@pytest.mark.parametrize("cases", [True, False])
def test_web_utf8_limit_and_escaped_pair(cases):
    if cases:
        payload = r'{"cases":[{"args":["中文"],"expected":"\ud83d\ude80"}]}'

        def apply(text):
            return web_edit.web_cases.render_cases(text, "f")

        expected = '\ntest("f boundary regression", () => {\n  assert.equal(f("中文"), "🚀");\n});\n'
    else:
        payload = r'{"before":"中文","after":"\ud83d\ude80"}'

        def apply(text):
            return web_edit.apply_change("a中文b", text)

        expected = "a🚀b"
    padding = " " * (256 * 1024 - len(payload.encode()))
    assert apply("{" + padding + payload[1:]) == expected
    with pytest.raises(ValueError, match="exceeds 262144 bytes"):
        apply("{ " + padding + payload[1:])
