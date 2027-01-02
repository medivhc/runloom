"""Local admin and collector credentials stay on direct loopback."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import urllib.error
import urllib.request

import pytest

from board_http import open_board
import release_pilot


@pytest.mark.parametrize("client", ["collector", "release-probe"])
@pytest.mark.parametrize("code", [200, 302, 307])
def test_local_board_neither_proxies_nor_redirects(monkeypatch, client, code):
    seen = []

    class Sink(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(("sink", self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"true")

        do_POST = do_GET

        def log_message(self, *_):
            pass

    sink = ThreadingHTTPServer(("127.0.0.1", 0), Sink)

    class Board(Sink):
        def do_GET(self):
            seen.append(("board", self.headers.get("Authorization")))
            self.send_response(code)
            if code != 200:
                self.send_header("Location", f"http://127.0.0.1:{sink.server_port}/sink")
            self.end_headers()
            self.wfile.write(b"true")

        do_POST = do_GET

    board = ThreadingHTTPServer(("127.0.0.1", 0), Board)
    threads = []
    try:
        for server in (board, sink):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            threads.append(thread)
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{sink.server_port}")
        request = urllib.request.Request(
            f"http://127.0.0.1:{board.server_port}/api/state",
            data=b"{}" if client == "collector" else None,
            headers={"Authorization": "Bearer fake-test"},
        )
        if client == "collector":
            def call():
                return open_board(request, timeout=3, direct=True)
        else:
            # Execute the exact snippet shipped to old and candidate containers.
            scope = {}
            exec(release_pilot.LOOPBACK_HTTP, scope)

            def call():
                return scope["local_open"](request, timeout=3)
        if code == 200:
            with call() as result:
                assert result.read() == b"true"
        else:
            with pytest.raises(urllib.error.HTTPError) as error:
                call()
            assert error.value.code == code
        assert seen == [("board", "Bearer fake-test")]
    finally:
        for server, thread in zip((board, sink), threads):
            server.shutdown()
            thread.join(timeout=2)
        board.server_close()
        sink.server_close()


def test_running_old_image_probe_uses_inline_protection(monkeypatch):
    calls = []
    monkeypatch.setattr(release_pilot, "docker", lambda *args, **kw: calls.append(args))
    release_pilot.verify_api_admission(True)
    (args,) = calls
    assert args[:4] == ("exec", release_pilot.PILOT, "python", "-c")
    assert args[4].startswith(release_pilot.LOOPBACK_HTTP)
    assert "json.load(local_open(request" in args[4]
    assert args[5] == "true"
