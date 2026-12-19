"""Regression tests for the local startup HTTP probe."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from puppytrinity.app import ensure_windows_firewall_rule, firewall_manual_command, probe_endpoint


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



def test_lan_addresses_lists_all_private_ipv4_interfaces(monkeypatch):
    from puppytrinity import server

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def connect(self, address):
            pass

        def getsockname(self):
            return ("192.168.1.25", 0)

    monkeypatch.setattr(server.socket, "socket", lambda *a, **k: FakeSocket())
    monkeypatch.setattr(server.socket, "getaddrinfo", lambda *a, **k: [
        (2, 1, 6, "", ("192.168.1.25", 0)),
        (2, 1, 6, "", ("10.0.0.14", 0)),
        (2, 1, 6, "", ("127.0.0.1", 0)),
        (2, 1, 6, "", ("169.254.1.2", 0)),
    ])
    assert server.lan_addresses(7870) == [
        "http://192.168.1.25:7870", "http://10.0.0.14:7870"
    ]


def test_firewall_rule_is_private_profile_and_lan_subnet_only(monkeypatch):
    import subprocess
    from puppytrinity import app

    monkeypatch.setattr(app, "WINDOWS", True)
    calls = []

    checks = 0

    def fake_run(args, **kwargs):
        nonlocal checks
        calls.append(args)
        if args[0] == "powershell.exe":
            assert "profile=private" in args[-1]
            assert "remoteip=localsubnet" in args[-1]
            return subprocess.CompletedProcess(args, 0, "", "")
        checks += 1
        if checks == 1:  # no existing rule
            return subprocess.CompletedProcess(args, 1, "", "")
        return subprocess.CompletedProcess(args, 0, "Rule Name: PUPPYTRINITY-Phone-Access-7870", "")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    assert app.ensure_windows_firewall_rule(7870) == "ready"
    assert len(calls) == 3


def test_firewall_manual_command_is_scoped_to_private_lan():
    command = firewall_manual_command(7870)
    assert "dir=in" in command
    assert "profile=private" in command
    assert "remoteip=localsubnet" in command
    assert "localport=7870" in command
