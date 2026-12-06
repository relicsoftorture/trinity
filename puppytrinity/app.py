"""Start PUPPYTRINITY: local server on 127.0.0.1 + a desktop window (or your browser)."""
from __future__ import annotations

import argparse
import os
import socket
import threading
import time
import webbrowser


def free_port(preferred: int = 7870) -> int:
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free port")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", action="store_true", help="open in your browser instead of a window")
    ap.add_argument("--port", type=int, default=7870)
    ap.add_argument("--no-window", action="store_true", help="server only (for testing)")
    args = ap.parse_args()

    import uvicorn
    from . import config
    settings = config.load()
    # Phone access: listen on the Wi-Fi network too (every non-local visitor must log in).
    lan = settings.get("lan_enabled") == "1" and len(settings.get("lan_password", "")) >= 6
    if lan:
        os.environ["PUPPYTRINITY_LAN_ACTIVE"] = "1"
    from .server import app
    port = free_port(args.port)
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0" if lan else "127.0.0.1", port=port,
                                           log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    # Do not open a window until Uvicorn has completed startup. If an import or
    # lifespan error prevents startup, fail visibly instead of hanging silently.
    deadline = time.monotonic() + 30
    while not server.started and t.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        raise RuntimeError("The local web server did not start. Check the launcher console for the Python/Uvicorn error.")
    url = f"http://127.0.0.1:{port}"
    print(f"PUPPYTRINITY running at {url}", flush=True)
    if lan:
        from .server import lan_addresses
        for u in lan_addresses(port):
            print(f"Phone access (same Wi-Fi, password required): {u}", flush=True)
    if args.no_window:
        t.join()
        return
    if not args.browser:
        try:
            import webview
            webview.create_window("PUPPYTRINITY", url, width=1400, height=920, min_size=(720, 500))
            # The legacy MSHTML backend cannot run this app's modern JavaScript
            # (fetch, optional chaining, nullish coalescing, etc.). Force WebView2
            # on Windows; if its runtime is missing, use the normal browser instead
            # of displaying an empty desktop window.
            if os.name == "nt":
                webview.start(gui="edgechromium")
            else:
                webview.start()
            server.should_exit = True
            t.join(timeout=5)
            return
        except Exception as e:  # noqa: BLE001
            print(f"Desktop window unavailable ({e}); opening in your browser.", flush=True)
    webbrowser.open(url)
    t.join()


if __name__ == "__main__":
    main()
