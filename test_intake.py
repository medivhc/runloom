import pytest
from test_evolution import board, cycle


@pytest.fixture
def feed(board, monkeypatch):
    repo = "example/repo"
    monkeypatch.setenv("RUNLOOM_ISSUES_REPO", repo)
    return (
        board,
        repo,
        dict(
            number=2,
            revision="a" * 64,
            updated="2026-01-01T00:00:00Z",
            title="untrusted title",
        ),
    )


def test_feed_and_drift(feed):
    post, repo, x = feed
    for _ in range(2):
        post("issues/sync", "coordinator", repo=repo, items=[x])
    assert len(post("state")["issues"]) == 1
    data = dict(repo=repo, number=2, revision=x["revision"], scope="仅测试边界条件")
    post("issues/goal", "coordinator", 403, **data)
    key = post("issues/goal", **data)["goal"]
    post("issues/goal", "owner", 409, **data)
    cycle(post)
    state = post("state")
    assert (
        not state["tasks"] and x["title"] not in state["evolution"]["goals"][0]["plan"]
    )
    x.update(revision="b" * 64)
    post("issues/sync", "coordinator", repo=repo, items=[x])
    post("goals/resolve", "owner", 409, id=key, action="approve")
    post("issues/reconfirm", "member", 403, repo=repo, goal=key, revision=x["revision"])
    post("issues/reconfirm", repo=repo, goal=key, revision=x["revision"])
    post("goals/resolve", id=key, action="approve")
    assert len(post("state")["tasks"]) == 1
    post("heartbeat", "worker", projects=["Runloom"], routes={"default": "a"})
    post("issues/sync", "coordinator", repo=repo, items=[])
    assert not post("claim", "worker", projects=["Runloom"])
    post("issues/sync", "coordinator", repo=repo, items=[x])
    assert post("claim", "worker", projects=["Runloom"])


def test_fail_closed(feed):
    post, repo, x = feed
    post("issues/sync", "member", 403, repo=repo, items=[x])
    post("issues/sync", "coordinator", 422, repo=repo, items=[x, x])
    assert not post("state")["issues"]
    post("issues/sync", "coordinator", repo=repo, items=[x])
    post("issues/sync", "coordinator", repo=repo, items=[])
    post(
        "issues/goal",
        "owner",
        409,
        repo=repo,
        number=2,
        revision=x["revision"],
        scope="仅测试",
    )


def test_review_packet_rechecks_git_and_logs(feed, tmp_path, monkeypatch):
    import json
    import zipfile
    import project_edit
    import prepare_change
    import worker
    import go_review
    import verify_project

    post, repo, x = feed
    monkeypatch.setenv("RUNLOOM_ISSUES_PROJECT", "demo")
    post("issues/sync", "coordinator", repo=repo, items=[x])
    key = post(
        "issues/goal", repo=repo, number=2, revision=x["revision"], scope="仅测试输入"
    )["goal"]
    cycle(post)
    post("goals/resolve", id=key, action="approve")
    cfg = verify_project.setup(tmp_path, "sha256:" + "a" * 64)
    post("heartbeat", "worker", **worker.capabilities(cfg))
    monkeypatch.setattr(worker, "credential", lambda: "fixture")
    monkeypatch.setattr(go_review, "run", verify_project.generate)
    monkeypatch.setattr(go_review, "review", verify_project.review)

    def gate(sources, image, suite, log):
        log.write_bytes(b"ACCEPTANCE_OK\n")
        return dict(
            log=log.name,
            log_sha256=project_edit.digest(log.read_bytes()),
            suite_sha256=project_edit.digest(suite),
        )

    monkeypatch.setattr(project_edit, "gate", gate)
    runs = tmp_path / "runs"
    for phase in ("develop", "review", "evidence"):
        job = post("claim", "worker", projects=["demo"])
        assert job["phase"] == phase
        post("result", "worker", **worker.execute(job, cfg, runs))
    db = tmp_path / "state.db"
    run = job["run"]
    output = tmp_path / "review.zip"
    info = prepare_change.packet(db, runs, run, output)
    with zipfile.ZipFile(output) as archive:
        assert (
            json.loads(archive.read("status.json")) == info and info["target"] == "done"
        )
        assert b"pricing/invoice.py" in archive.read("candidate.patch")
    with pytest.raises(FileExistsError):
        prepare_change.packet(db, runs, run, output)
    post("issues/sync", "coordinator", repo=repo, items=[])
    with pytest.raises(ValueError, match="current issue"):
        prepare_change.packet(db, runs, run, tmp_path / "other.zip")
    post("issues/sync", "coordinator", repo=repo, items=[x])
    base = runs / run / "base"
    old = base.read_text()
    base.write_text("a" * 40)
    with pytest.raises(ValueError, match="baseline"):
        prepare_change.packet(db, runs, run, tmp_path / "other.zip")
    base.write_text(old)
    (runs / run / "3.acceptance.log").write_text("changed")
    with pytest.raises(ValueError, match="log changed"):
        prepare_change.packet(db, runs, run, tmp_path / "other.zip")


@pytest.mark.parametrize(
    "mode", ["exact", "oversize", "absent", "truncated", "many", "second"]
)
def test_public_pages_bounded_before_sync(monkeypatch, mode):
    import io
    import json
    import issue_intake as intake

    monkeypatch.setenv("RUNLOOM_ISSUES_REPO", "example/repo")
    limit = 16384
    monkeypatch.setattr(intake, "PAGE_BYTES", limit, raising=False)
    item = dict(
        number=1,
        title="test",
        state="open",
        updated_at="2026-12-28T12:00:00Z",
        html_url="https://github.com/example/repo/issues/1",
    )
    whole = json.dumps(
        [
            dict(item, number=i, html_url=item["html_url"][:-1] + str(i))
            for i in range(1, 101)
        ]
    ).encode()
    assert len(whole) < limit
    calls = []
    sizes = []

    class Response(io.BytesIO):
        def __init__(self, body, declared=None):
            super().__init__(body)
            self.headers = {} if declared is None else {"Content-Length": str(declared)}

        def read(self, n=-1):
            assert 0 < n <= limit + 1
            sizes.append(n)
            return super().read(n)

    cases = {
        "exact": [Response(b"[]".ljust(limit), limit)],
        "absent": [Response(whole), Response(b"[]")],
        "oversize": [Response(b"[]".ljust(limit + 1))],
        "truncated": [Response(b"[]", 3)],
        "many": [Response(b"[{}]".replace(b"{}", b",".join([b"{}"] * 101)))],
        "second": [Response(whole), Response(b"[]".ljust(limit + 1), limit + 1)],
    }

    def load(req, timeout):
        return cases[mode].pop(0)

    monkeypatch.setattr(intake, "urlopen", load)

    def collect(path, data):
        calls.append(len(data["items"]))

    if mode in ("exact", "absent"):
        intake.sync(collect)
        assert calls == [0 if mode == "exact" else 100]
    else:
        with pytest.raises(ValueError):
            intake.sync(collect)
        assert not calls
    assert not cases[mode]


def test_fragmented_response_stops_at_sentinel_byte(monkeypatch):
    import io
    import issue_intake as intake

    monkeypatch.setattr(intake, "PAGE_BYTES", 33)

    class Response(io.BytesIO):
        headers = {}

        def read(self, n):
            return super().read(min(3, n))

    assert intake._page(Response(b"[]".ljust(33))) == []
    stream = Response(b"[]".ljust(50))
    with pytest.raises(ValueError, match="Oversized"):
        intake._page(stream)
    assert stream.tell() == 34
    stream = Response(b"[]")
    stream.headers = {"Content-Length": "34"}
    with pytest.raises(ValueError, match="length"):
        intake._page(stream)
    assert stream.tell() == 0


@pytest.mark.parametrize("mode", [
    "duplicate_page", "bad_state", "bad_number", "bad_date", "bad_title",
    "bad_body", "bad_pr", "other_repo_pr", "partial", "range", "ambiguous_length",
    "duplicate_json", "nan",
])
def test_bad_snapshot_preserves_existing_issue(feed, monkeypatch, mode):
    import io
    import json
    from email.message import Message
    import issue_intake as intake

    post, repo, existing = feed
    post("issues/sync", "coordinator", repo=repo, items=[existing])
    before = post("state")["issues"]
    item = dict(
        number=1, state="open", title="test", updated_at="2026-01-01T00:00:00Z",
        html_url="https://github.com/example/repo/issues/1"
    )

    class Response(io.BytesIO):
        status = 200
        def __init__(self, body):
            super().__init__(body)
            self.headers = Message()

    if mode == "duplicate_page":
        full = [dict(item, number=i, html_url=f"https://github.com/{repo}/issues/{i}")
                for i in range(1, 101)]
        responses = [Response(json.dumps(full).encode()), Response(json.dumps([item]).encode())]
    else:
        edits = {
            "bad_state": {"state": "closed"},
            "bad_number": {"number": True},
            "bad_date": {"updated_at": "2026-02-30T00:00:00Z"},
            "bad_title": {"title": []},
            "bad_body": {"body": {"injected": "data"}},
            "bad_pr": {"pull_request": None},
            "other_repo_pr": {"pull_request": {}, "html_url": "https://github.com/other/repo/pull/1"},
        }
        item.update(edits.get(mode, {}))
        body = json.dumps([item]).encode()
        if mode == "duplicate_json":
            body = b'[{"number": 7,' + body[2:]
        if mode == "nan":
            body = b'[{"untrusted": NaN,' + body[2:]
        response = Response(body)
        if mode == "partial":
            response.status = 206
        elif mode == "range":
            response.headers["Content-Range"] = "bytes 0-1/100"
        elif mode == "ambiguous_length":
            response.headers["Content-Length"] = str(len(body))
            response.headers["Content-Length"] = str(len(body))
        responses = [response]

    def fetch(_req, timeout):
        return responses.pop(0)

    monkeypatch.setattr(intake, "urlopen", fetch)
    calls = []
    def apply(path, data):
        calls.append(path)
        return post(path, "coordinator", **data)
    with pytest.raises(ValueError):
        intake.sync(apply)
    assert not calls and post("state")["issues"] == before


def test_valid_pull_request_is_excluded(monkeypatch):
    import io
    import json
    import issue_intake as intake
    monkeypatch.setenv("RUNLOOM_ISSUES_REPO", "example/repo")
    raw = [
        dict(number=1, state="open", pull_request={}, html_url="https://github.com/example/repo/pull/1"),
        dict(number=2, state="open", title="issue", updated_at="2026-01-01T00:00:00Z",
             html_url="https://github.com/example/repo/issues/2"),
    ]
    class Response(io.BytesIO):
        headers = {}
    monkeypatch.setattr(intake, "urlopen", lambda req, timeout: Response(json.dumps(raw).encode()))
    assert [x["number"] for x in intake.fetch("example/repo")] == [2]


def test_slow_page_fails_without_reading_next_fragment(monkeypatch):
    import io
    import issue_intake as intake
    class Response(io.BytesIO):
        headers = {}
        def read(self, n):
            return super().read(3)
    response = Response(b"[]" + b" " * 100)
    times = iter([0, 0, intake.PAGE_SECONDS])
    monkeypatch.setattr(intake.time, "monotonic", lambda: next(times))
    with pytest.raises(ValueError, match="time limit"):
        intake._page(response)
    assert response.tell() == 3


def test_source_redirect_is_never_followed():
    import issue_intake as intake
    assert intake._NoRedirect().redirect_request(
        None, None, 302, "redirect", {}, "https://unrelated.example/"
    ) is None


def test_real_http_page_read_and_redirect_rejection(monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from urllib.error import HTTPError
    import issue_intake as intake

    visits = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            visits.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/not-authorized")
                self.end_headers()
                return
            body = b"[]" if self.path == "/ok" else b"[]" + b" " * 64
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            monkeypatch.setattr(intake, "PAGE_BYTES", 32)
            with intake.urlopen(url + "/ok", timeout=2) as response:
                assert intake._page(response) == []
            with intake.urlopen(url + "/large", timeout=2) as response:
                with pytest.raises(ValueError, match="length"):
                    intake._page(response)
            with pytest.raises(HTTPError) as error:
                intake.urlopen(url + "/redirect", timeout=2)
            assert error.value.code == 302
            assert visits == ["/ok", "/large", "/redirect"]
        finally:
            server.shutdown()
            thread.join(timeout=3)
