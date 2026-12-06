"""Regression tests for the local startup HTTP probe."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from puppytrinity.app import probe_endpoint


def test_probe_does_not_wait_for_response_body(capsys):
    """A route is alive once its headers arrive; its body may be streamed slowly."""
    class SlowBodyHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.flush()
            time.sleep(0.5)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowBodyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        started = time.monotonic()
        assert probe_endpoint(f"http://127.0.0.1:{server.server_port}/", "slow body", timeout=0.15)
        assert time.monotonic() - started < 0.4
        assert "HTTP 200 (headers received)" in capsys.readouterr().out
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)


def test_homepage_returns_complete_buffered_html():
    """The root route must return the full UI document, not a file stream."""
    import asyncio

    from puppytrinity.server import index

    response = asyncio.run(index())
    assert response.status_code == 200
    assert response.media_type == "text/html"
    assert b"<!doctype html>" in response.body.lower()
    assert b"</html>" in response.body.lower()
    assert len(response.body) > 100_000
