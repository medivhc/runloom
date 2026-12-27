from pathlib import Path
import json
import pytest
import go_review
import module_edit


def test_gate_before_writing(tmp_path, monkeypatch):
    work = tmp_path / "src"
    work.mkdir()
    src = work / "demo.py"
    src.write_text("x=1")
    tests = tmp_path / "test.py"
    tests.write_text("pass")
    policy = dict(module="demo.py", acceptance=str(tests), image="sha256:" + "a" * 64)

    def invoke():
        return module_edit.stage(
            dict(phase="develop", history=[]),
            work,
            tmp_path,
            policy,
            go_review.route,
            "dummy",
            "prompt",
            lambda *_: "",
        )

    monkeypatch.setattr(
        module_edit,
        "run",
        lambda *_: (json.dumps(dict(before="x=1", after="x=2")), "session"),
    )

    def fail(*args):
        raise ValueError("reject")

    monkeypatch.setattr(module_edit, "gate", fail)
    with pytest.raises(ValueError, match="reject"):
        invoke()
    assert src.read_text() == "x=1"
    monkeypatch.setattr(module_edit, "gate", lambda *_: "ok")
    invoke()
    assert src.read_text() == "x=2"
    tests.write_text("modified")
    with pytest.raises(ValueError, match="policy"):
        invoke()
    for name in ("../x.py", "acceptance.py", "demo.sh"):
        with pytest.raises(ValueError):
            module_edit.validate(work, dict(policy, module=name))


def test_go_routes_only(monkeypatch):
    with pytest.raises(ValueError):
        go_review.preflight("other/model")
    monkeypatch.setattr(
        go_review,
        "run",
        lambda a, b, c: (json.dumps(dict(verdict="PASS", report=c)), "test"),
    )
    for role in ("grill", "contract-review", "product-review"):
        assert (
            go_review.review(role, go_review.alternate, "x", "dummy")[0]["report"]
            == go_review.alternate
        )


def test_evidence_fingerprints_and_policy(tmp_path, monkeypatch):
    import hashlib

    work = tmp_path / "src"
    work.mkdir()
    (work / "demo.py").write_text("x=1")
    tests = tmp_path / "suite.py"
    tests.write_text("pass")
    policy = dict(module="demo.py", acceptance=str(tests), image="sha256:" + "a" * 64)
    stamp = hashlib.sha256(
        json.dumps(policy, sort_keys=True).encode() + tests.read_bytes()
    ).hexdigest()
    (tmp_path / "module-policy.sha256").write_text(stamp)

    def gate(source, policy, suite, log):
        log.write_text("ACCEPTANCE_OK")
        return hashlib.sha256(log.read_bytes()).hexdigest()

    monkeypatch.setattr(module_edit, "gate", gate)
    data = json.loads(module_edit.evidence(work, tmp_path, policy, 3))
    assert (
        data[0]["output"] == "ACCEPTANCE_OK"
        and data[0]["test_sha256"] == hashlib.sha256(tests.read_bytes()).hexdigest()
    )
    tests.write_text("changed")
    with pytest.raises(ValueError):
        module_edit.evidence(work, tmp_path, policy, 4)
