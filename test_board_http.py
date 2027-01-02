"""Exercise the real authenticated HTTP client against two local endpoints."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import urllib.error

import pytest

import coordinator
import worker


@pytest.mark.parametrize("client", ["worker", "coordinator"])
@pytest.mark.parametrize("code", [200, 301, 302, 303, 307, 308])
def test_authenticated_board_never_follows_redirect(monkeypatch, client, code):
    seen = []

    class Sink(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(("redirect", self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"true")

        do_POST = do_GET

        def log_message(self, *_):
            pass

    sink = ThreadingHTTPServer(("127.0.0.1", 0), Sink)

    class Board(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(("board", self.headers.get("Authorization")))
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(code)
            if code != 200:
                self.send_header("Location", f"http://127.0.0.1:{sink.server_port}/sink")
            self.end_headers()
            self.wfile.write(b"true")

        def log_message(self, *_):
            pass

    board = ThreadingHTTPServer(("127.0.0.1", 0), Board)
    threads = []
    try:
        for server in (board, sink):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            threads.append(thread)
        url = f"http://127.0.0.1:{board.server_port}"
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        if client == "worker":
            monkeypatch.setattr(worker, "cfg", dict(url=url, token="fake-test"), raising=False)
            call = worker.call
        else:
            monkeypatch.setenv("RUNLOOM_URL", url)
            monkeypatch.setenv("RUNLOOM_COORDINATOR_TOKEN", "fake-test")
            call = coordinator.request
        if code == 200:
            assert call("result", {"test": True}) is True
        else:
            with pytest.raises(urllib.error.HTTPError) as error:
                call("result", {"test": True})
            assert error.value.code == code
        assert seen == [("board", "Bearer fake-test")]
    finally:
        for server, thread in zip((board, sink), threads):
            server.shutdown()
            thread.join(timeout=2)
        board.server_close()
        sink.server_close()
