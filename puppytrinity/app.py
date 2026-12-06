"""Start PUPPYTRINITY: local server on 127.0.0.1 + a desktop window (or your browser)."""
from __future__ import annotations

import argparse
import os
import socket
import threading
import time
import webbrowser
from http.client import HTTPConnection
from urllib.parse import urlsplit


def free_port(preferred: int = 7870) -> int:
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    raise RuntimeError("no free port")


def probe_endpoint(url: str, label: str, timeout: float = 8.0) -> bool:
    """Check that the server actually answers before handing control to the browser."""
    connection = None
    try:
        parsed = urlsplit(url)
        # Use a direct loopback HTTP connection. urllib honors machine proxy
        # settings, which can accidentally send localhost checks through a proxy.
        connection = HTTPConnection(parsed.hostname, parsed.port, timeout=timeout)
        connection.request("GET", parsed.path or "/")
        response = connection.getresponse()
        # Only the response headers are needed to prove the route is alive.
        # Reading the body here is unnecessary and can block indefinitely on a
        # keep-alive/chunked response even after Uvicorn has logged HTTP 200.
        print(f"Startup check {label}: HTTP {response.status} (headers received)", flush=True)
        return 200 <= response.status < 400
    except Exception as exc:  # noqa: BLE001 - record exact startup diagnostics
        print(f"Startup check {label} FAILED: {type(exc).__name__}: {exc}", flush=True)
        return False
    finally:
        if connection is not None:
            connection.close()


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
    url = f"http://127.0.0.1:{port}"
    # Let PuppyTool reopen the existing browser page when the server is already running.
    app_home = os.environ.get("PUPPYTRINITY_HOME")
    if app_home:
        try:
            os.makedirs(app_home, exist_ok=True)
            active_url = os.path.join(app_home, "active_url.txt")
            temporary_url = active_url + ".tmp"
            with open(temporary_url, "w", encoding="utf-8") as marker:
                marker.write(url)
            os.replace(temporary_url, active_url)
        except OSError as exc:
            print(f"Could not save active URL marker: {exc}", flush=True)

    def report_startup():
        home_ok = probe_endpoint(url + "/", "homepage")
        settings_ok = probe_endpoint(url + "/api/settings", "settings API")
        if home_ok and settings_ok:
            print("Startup checks passed: homepage and settings API are responding.", flush=True)
        else:
            print("WARNING: startup HTTP checks failed; see launcher.log for details.", flush=True)

    def open_browser():
        time.sleep(0.35)  # let the event loop begin accepting requests after startup
        opened = webbrowser.open_new(url)
        if not opened:
            print("Could not open the default browser. Open this address manually: " + url, flush=True)

    # On Windows, host Uvicorn on the main thread. Running the asyncio server on a
    # daemon worker thread can leave a started-but-unresponsive server in packaged
    # builds; keeping its event loop on the process main thread avoids that class
    # of failure. Browser opening and diagnostic probes happen on helper threads.
    if os.name == "nt" or args.browser or args.no_window:
        class MainThreadServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if not self.started:
                    return
                print(f"PUPPYTRINITY running at {url}", flush=True)
                if lan:
                    from .server import lan_addresses
                    for address in lan_addresses(port):
                        print(f"Phone access (same Wi-Fi, password required): {address}", flush=True)
                threading.Thread(target=report_startup, name="trinity-startup-checks", daemon=True).start()
                if not args.no_window:
                    threading.Thread(target=open_browser, name="trinity-browser-open", daemon=True).start()

        port = int(url.rsplit(":", 1)[1])
        server = MainThreadServer(uvicorn.Config(
            app, host="0.0.0.0" if lan else "127.0.0.1", port=port,
            loop="asyncio", http="h11", log_level="info", access_log=True
        ))
        server.run()
        return

    # Non-Windows desktop mode retains pywebview, which needs the main thread.
    port = int(url.rsplit(":", 1)[1])
    server = uvicorn.Server(uvicorn.Config(
        app, host="0.0.0.0" if lan else "127.0.0.1", port=port,
        log_level="warning"
    ))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 30
    while not server.started and t.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        raise RuntimeError("The local web server did not start. Check the launcher console for the Python/Uvicorn error.")
    print(f"PUPPYTRINITY running at {url}", flush=True)
    threading.Thread(target=report_startup, name="trinity-startup-checks", daemon=True).start()
    if lan:
        from .server import lan_addresses
        for address in lan_addresses(port):
            print(f"Phone access (same Wi-Fi, password required): {address}", flush=True)
    try:
        import webview
        webview.create_window("PUPPYTRINITY", url, width=1400, height=920, min_size=(720, 500))
        webview.start()
        server.should_exit = True
        t.join(timeout=5)
        return
    except Exception as exc:  # noqa: BLE001
        print(f"Desktop window unavailable ({exc}); opening in your browser.", flush=True)
        open_browser()
    t.join()


if __name__ == "__main__":
    main()
