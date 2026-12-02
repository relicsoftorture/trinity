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
    while not server.started:
        time.sleep(0.05)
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
            webview.start()
            server.should_exit = True
            os._exit(0)
        except Exception as e:  # noqa: BLE001
            print(f"Desktop window unavailable ({e}); opening in your browser.")
    webbrowser.open(url)
    t.join()


if __name__ == "__main__":
    main()
