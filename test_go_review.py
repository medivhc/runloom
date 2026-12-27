import json
from types import SimpleNamespace
import pytest
import go_review as g


def event(text="hello", session="s1", kind="text"):
    return json.dumps(dict(type=kind, sessionID=session, part={"text": text}))


def parse(*events):
    return g.parse_events(
        SimpleNamespace(returncode=0, stdout="\n".join(events)), "private-value"
    )


def test_assemble():
    assert parse(event("a"), event("b")) == ("ab", "s1")


@pytest.mark.parametrize(
    "extra",
    [
        event(kind="error"),
        event(kind="tool_use"),
        event(session="s2"),
        event("private-value"),
        "not-json",
    ],
)
def test_reject(extra):
    with pytest.raises(ValueError):
        parse(event(), extra)


def test_guard(monkeypatch):
    monkeypatch.setattr(g, "run", lambda *args: pytest.fail("called provider"))
    for phase, route in [("develop", g.route), ("review", "paid")]:
        with pytest.raises(ValueError):
            g.review(phase, route, "", "")


def test_validate(monkeypatch):
    monkeypatch.setattr(
        g, "run", lambda *args: ('{"report":"ok","verdict":"PASS"}', "s1")
    )
    assert g.review("review", g.route, "", "")[0]["report"] == "ok"
    monkeypatch.setattr(
        g, "run", lambda *args: ('{"report":"  ","verdict":"PASS"}', "s1")
    )
    with pytest.raises(ValueError):
        g.review("review", g.route, "", "")


def test_worker_route(tmp_path, monkeypatch):
    from worker import execute, git

    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(
        repo,
        "-c",
        "user.email=test@example.org",
        "-c",
        "user.name=test",
        "commit",
        "--allow-empty",
        "-m",
        "init",
    )
    job = dict(
        run="example",
        lease="token",
        history=[],
        phase="review",
        task=dict(title="sample", project="demo", grade="S"),
    )
    cfg = dict(
        projects={"demo": repo},
        routes={"default": {}, "review": dict(adapter="go-review", model=g.route)},
    )
    monkeypatch.setattr(g, "run", lambda *args: pytest.fail("unauthorized call"))
    assert execute(job, cfg, tmp_path)["verdict"] == "BLOCKED"
    cfg["public_review_projects"] = ["demo"]
    monkeypatch.setattr(
        g, "run", lambda *args: ('{"report":"missing summary","verdict":"PASS"}', "s1")
    )
    malformed = execute(job, cfg, tmp_path)
    assert malformed["verdict"] == "BLOCKED"
    assert "TRIAGE: open=1" in malformed["report"]
    monkeypatch.setattr(
        g,
        "run",
        lambda *args: (
            '{"report":"ok\\nTRIAGE: open=0","verdict":"APPROVED_WITH_NOTES"}',
            "s2",
        ),
    )
    r = execute(job, cfg, tmp_path)
    assert (r["verdict"], r["session"], r["model"]) == (
        "APPROVED_WITH_NOTES",
        "s2",
        g.route,
    )


def test_go_environment(monkeypatch):
    for key in ("RUNLOOM_GO_KEY", "OPENCODE_GO", "OPNECODE_GO"):
        monkeypatch.delenv(key, raising=False)
    assert not g.credential()
    monkeypatch.setenv("OPNECODE_GO", " alternate ")
    assert g.credential() == "alternate"
    monkeypatch.setenv("RUNLOOM_GO_KEY", "preferred")
    assert g.credential() == "preferred"


def test_usage_no_estimated_zeros():
    def finish(tokens, cost=None):
        return json.dumps(
            dict(
                type="step_finish", sessionID="s1", part=dict(tokens=tokens, cost=cost)
            )
        )

    parse(
        event(), finish(dict(input=4, output=1), 0), finish(dict(input=3, output=2), 0)
    )
    assert g.usage.get() == dict(input=7, output=3, usd=0)
    parse(event(), finish(dict(input=2, output=1)))
    assert "usd" not in g.usage.get()
    parse(event())
    assert g.usage.get() is None
