"""Start PUPPYTRINITY: local server on 127.0.0.1 + a desktop window (or your browser)."""
from __future__ import annotations

import argparse
import os
import socket
import threading
import time
import webbrowser
from urllib.request import urlopen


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
    try:
        with urlopen(url, timeout=timeout) as response:
            data = response.read(1024 * 1024)
            print(f"Startup check {label}: HTTP {response.status}, read {len(data)} bytes", flush=True)
            return 200 <= response.status < 400
    except Exception as exc:  # noqa: BLE001 - record exact startup diagnostics
        print(f"Startup check {label} FAILED: {type(exc).__name__}: {exc}", flush=True)
        return False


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
    print(f"PUPPYTRINITY running at {url}", flush=True)
    # Uvicorn's started flag does not prove that the packaged UI and API respond.
    home_ok = probe_endpoint(url + "/", "homepage")
    settings_ok = probe_endpoint(url + "/api/settings", "settings API")
    if home_ok and settings_ok:
        print("Startup checks passed: homepage and settings API are responding.", flush=True)
    else:
        print("WARNING: startup HTTP checks failed; see launcher.log for details.", flush=True)
    if lan:
        from .server import lan_addresses
        for u in lan_addresses(port):
            print(f"Phone access (same Wi-Fi, password required): {u}", flush=True)
    if args.no_window:
        t.join()
        return
    # On Windows, use the user's installed browser rather than pywebview.
    # A broken/missing WebView2 runtime can create a completely blank native
    # window without raising an exception, so there is no reliable exception
    # fallback. The launcher is a GUI executable; no console is needed.
    if args.browser or os.name == "nt":
        opened = webbrowser.open_new(url)
        if not opened:
            print("Could not open the default browser. Open this address manually: " + url, flush=True)
    else:
        try:
            import webview
            webview.create_window("PUPPYTRINITY", url, width=1400, height=920, min_size=(720, 500))
            webview.start()
            server.should_exit = True
            t.join(timeout=5)
            return
        except Exception as e:  # noqa: BLE001
            print(f"Desktop window unavailable ({e}); opening in your browser.", flush=True)
            webbrowser.open_new(url)
    t.join()


if __name__ == "__main__":
    main()
