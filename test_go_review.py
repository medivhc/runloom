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
        model=g.route,
        route_authority="worker-reported",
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


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ('{"report":"private-marker\ntext","verdict":"PASS"}', "JSON syntax"),
        ('```json\n{"report":"private-marker","verdict":"PASS"}\n```', "JSON syntax"),
        ('{"report":"private-marker","verdict":"PASS"} suffix', "JSON syntax"),
        ('{"report":"private-marker","verdict":"FAIL","verdict":"PASS"}', "duplicate"),
        (
            '{"report":"private-marker","verdict":"PASS","more":{"a":1,"a":2}}',
            "duplicate",
        ),
        ('{"report":"private-marker","verdict":"PASS","more":NaN}', "non-finite"),
        ('{"report":"private-marker","verdict":"PASS","more":1e999}', "non-finite"),
        (r'{"report":"private-marker\udc00","verdict":"PASS"}', "Unicode"),
    ],
)
def test_reject_ambiguous_model_report_without_echo(monkeypatch, answer, error):
    called = []

    def fake_run(*args):
        called.append(args[0])
        return answer, "s1"

    monkeypatch.setattr(g, "run", fake_run)
    with pytest.raises(ValueError) as raised:
        g.review("evidence", g.route, "task", "private-key")
    message = str(raised.value)
    assert type(raised.value) is ValueError
    assert len(called) == 1 and error in message
    assert "private-marker" not in message and "private-key" not in message
    if error == "JSON syntax":
        assert (
            "line 1" in message and "column" in message and str(len(answer)) in message
        )


def test_malformed_answer_is_blocked_and_metered(tmp_path, monkeypatch):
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
        run="test",
        lease="token",
        history=[],
        phase="evidence",
        model=g.route,
        route_authority="worker-reported",
        task=dict(title="review", project="demo", grade="S"),
    )
    cfg = dict(
        projects={"demo": repo},
        public_review_projects=["demo"],
        routes={"default": dict(adapter="go-review", model=g.route)},
    )

    def fake_run(*args):
        return parse(
            event('{"report":"private-marker"\n"verdict":"PASS"}'),
            json.dumps(
                dict(
                    type="step_finish",
                    sessionID="s1",
                    part=dict(tokens=dict(input=3, output=2), cost=0),
                )
            ),
        )

    monkeypatch.setattr(g, "run", fake_run)
    result = execute(job, cfg, tmp_path)
    assert result["verdict"] == "BLOCKED"
    assert result["usage"] == dict(input=3, output=2, usd=0)
    assert "line 2" in result["report"] and "column 1" in result["report"]
    assert (tmp_path / "test/1-evidence.md").read_text() == result["report"]
    assert (
        "private-marker" not in result["report"]
        and "private-value" not in result["report"]
    )


def test_review_accepts_escaped_markdown_and_preserves_unknowns(monkeypatch):
    expected = {
        "report": '## 验收\nNOT_RUN “未覆盖”\n"review" 🧪',
        "verdict": "PARTIAL",
    }
    monkeypatch.setattr(g, "run", lambda *args: (json.dumps(expected), "s1"))
    assert g.review("evidence", g.route, "", "") == (expected, "s1")


@pytest.mark.parametrize(
    "text",
    [
        r'{"report":"yes","verdict":"PASS","\u0076erdict":"FAIL"}',
        r'{"report":"yes","verdict":"PASS","extra":["\ud800"]}',
        r'{"report":"yes","verdict":"PASS","\udfff":2}',
        '{"report":"yes","verdict":"PASS","other":-Infinity}',
        '{"report":"yes","verdict":"PASS","other":Infinity}',
        '{"report":"yes","verdict":"PASS","other":'
        + "[" * 2000
        + r'"\udfff"'
        + "]" * 2000
        + "}",
    ],
)
def test_reject_ambiguous_nested_fields(text, monkeypatch):
    monkeypatch.setattr(g, "run", lambda *args: (text, "s1"))
    with pytest.raises(ValueError, match="Invalid Go report"):
        g.review("review", g.route, "", "")


def test_subscription_text_uses_existing_cli_without_api_key(tmp_path, monkeypatch):
    cli = tmp_path / "opencode"
    cli.write_text("fixture")
    model = "opencode-go/deepseek-v4.1-flash"
    monkeypatch.setenv("RUNLOOM_GO_KEY", "fixture-not-forwarded")
    monkeypatch.setenv("OPENCODE_GO", "fixture-not-forwarded")
    monkeypatch.setattr(g, "credential", lambda: pytest.fail("API credential read"))
    calls = []

    def invoke(args, *, cwd, input, env, timeout):
        calls.append((args, input))
        assert cwd and timeout > 0
        assert "RUNLOOM_GO_KEY" not in env and "OPENCODE_GO" not in env
        assert json.loads(env["OPENCODE_CONFIG_CONTENT"]) == dict(
            permission="deny", model=model, small_model=model
        )
        if args[-1] == "--version":
            return SimpleNamespace(returncode=0, stdout="opencode v2.5.1")
        assert "--standalone" in args and "--archived" in args
        assert args[args.index("--agent") + 1] == "plan"
        assert args[args.index("--model") + 1] == model
        return SimpleNamespace(returncode=0, stdout=event('{"report":"ok","verdict":"PASS"}'))

    monkeypatch.setattr(g.adapter_io, "run", invoke)
    answer, session = g.subscription_text(model, "Public synthetic code", str(cli), "v2.5.1")
    assert json.loads(answer)["verdict"] == "PASS" and session == "s1"
    assert len(calls) == 2
    with pytest.raises(ValueError, match="Unsafe subscription input"):
        g.subscription_text(model, "token: fixture", str(cli), "v2.5.1")
    assert len(calls) == 2
    with pytest.raises(ValueError):
        g.subscription_text("other/model", "Public synthetic code", str(cli), "v2.5.1")
    assert len(calls) == 2


def test_subscription_executes_through_real_linux_command_policy(tmp_path):
    import adapter_io
    import command_policy

    cli = tmp_path / "opencode-fixture"
    cli.write_text(
        "#!/usr/bin/env python3\n"
        "import sys,json,os\n"
        "if sys.argv[1:] == ['--version']:\n"
        " print('opencode v2.5.1'); sys.exit(0)\n"
        "assert json.loads(os.environ['OPENCODE_CONFIG_CONTENT'])['permission']=='deny'\n"
        "assert sys.argv[sys.argv.index('--model')+1]=='opencode-go/deepseek-v4.1-flash'\n"
        "assert sys.stdin.read()\n"
        "print(json.dumps(dict(type='text',sessionID='fixture',part={'text':json.dumps(dict(report='ok',verdict='PASS'))})))\n"
    )
    cli.chmod(0o700)
    developer = "opencode-go/deepseek-v4.1-flash"
    reviewer = "opencode-go/iceman-contributor-free"
    subscription = dict(cli=str(cli), version="v2.5.1", developer=developer, reviewer=reviewer)
    try:
        command_policy.install({
            "project_subscriptions": {"demo": subscription},
            "routes": {"default": {"adapter": "opencode-project-subscription", "model": developer}},
        })
        answer, session = g.subscription_text(developer, "Synthetic public fixture", str(cli), "v2.5.1")
        assert json.loads(answer) == {"report": "ok", "verdict": "PASS"}
        assert session == "fixture"
    finally:
        adapter_io.set_policy(None)
