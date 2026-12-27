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
        g, "run", lambda *args: ('{"report":"ok","verdict":"PASS"}', "s2")
    )
    r = execute(job, cfg, tmp_path)
    assert (r["verdict"], r["session"], r["model"]) == ("PASS", "s2", g.route)


def test_go_environment(monkeypatch):
    for key in ("RUNLOOM_GO_KEY", "OPENCODE_GO", "OPNECODE_GO"):
        monkeypatch.delenv(key, raising=False)
    assert not g.credential()
    monkeypatch.setenv("OPNECODE_GO", " alternate ")
    assert g.credential() == "alternate"
    monkeypatch.setenv("RUNLOOM_GO_KEY", "preferred")
    assert g.credential() == "preferred"
