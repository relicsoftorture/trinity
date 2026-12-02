"""The agent's local language model: Qwen3-4B-Instruct (Apache-2.0) run by Mozilla's llamafile.

Everything runs on this PC: no account, no API key, nothing sent anywhere. One-time download
~2.6 GB. Uses the graphics card through Vulkan when it can (NVIDIA, AMD or Intel) and falls
back to the CPU on its own. The model is only loaded while the agent is in use: it is
stopped after 15 idle minutes to give the memory back.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time

from .. import config

DIR = config.DATA_DIR / "models" / "agent"
HOME = DIR / "home"                 # llamafile looks for its GPU library under <home>/.llamafile/v/<version>/
VERSION = "0.10.6"
_HF = "https://huggingface.co/"
WIN = os.name == "nt"
RUNTIME = (DIR / ("llamafile.exe" if WIN else "llamafile"),
           _HF + "mozilla-ai/llamafile_0.10/resolve/main/llamafile-0.10.6-thin",
           "756bf97febae557084e8ced9bde7a1cb0c7f6ce778530d582afa219406237a50", 44)
MODEL = (DIR / "qwen3-4b-instruct-2507-q4_k_m.gguf",
         _HF + "unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
         "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597", 2497)
GPU = {   # Vulkan works with NVIDIA, AMD and Intel graphics
    "nt": (HOME / ".llamafile" / "v" / VERSION / "ggml-vulkan.dll",
           _HF + "mozilla-ai/llamafile_0.10/resolve/main/ggml-vulkan.dll",
           "19951044d3aa112ca5ef0121fdfed38a6fd867ee1bdeb9ca31f1c2f0c55f7b80", 54),
    "posix": (HOME / ".llamafile" / "v" / VERSION / "ggml-vulkan.so",
              _HF + "mozilla-ai/llamafile_0.10/resolve/main/ggml-vulkan.so",
              "2afa10468220f4f34b44f74c4e0d1598c48a51b512ce0412bade60ff27f19ea7", 57),
}
IDLE_STOP = 15 * 60
state = {"installing": False, "log": [], "error": "", "done_mb": 0, "total_mb": 0, "base_mb": 0, "starting": False,
         "gpu": None, "speed": None}
_proc: subprocess.Popen | None = None
_port = 0
_last_use = 0.0
_lock = threading.Lock()


def installed() -> bool:
    return RUNTIME[0].exists() and MODEL[0].exists()


def enabled() -> bool:
    return installed() and config.load().get("agent_model", "1") == "1"


_gpu_used: bool | None = None


def ready() -> bool:
    """Installed and allowed (it starts on first use)."""
    return enabled()


def running() -> bool:
    return _proc is not None and _proc.poll() is None


# ------------------------------------------------------------------ install

def _fetch(path, url, sha, mb) -> None:
    """Resumable, checksum-verified download (the model is 2.5 GB: a dropped connection
    shouldn't mean starting over)."""
    import httpx
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    h = hashlib.sha256()
    have = part.stat().st_size if part.exists() else 0
    if have:
        with open(part, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    headers = {"User-Agent": config.USER_AGENT}
    for attempt in range(6):
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with httpx.stream("GET", url, follow_redirects=True, timeout=60, headers=headers) as r:
                if r.status_code == 416:                     # already complete
                    break
                r.raise_for_status()
                if have and r.status_code != 206:            # server ignored the resume: start again
                    have, h = 0, hashlib.sha256()
                    part.unlink(missing_ok=True)
                with open(part, "ab") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
                        h.update(chunk)
                        have += len(chunk)
                        state["done_mb"] = state["base_mb"] + have // (1 << 20)
            break
        except (httpx.HTTPError, OSError) as e:
            state["log"] = (state["log"] + [f"  connection dropped ({type(e).__name__}), resuming…"])[-40:]
            time.sleep(2 + 3 * attempt)
    else:
        raise RuntimeError(f"couldn't download {path.name}; try Install again (it resumes)")
    if h.hexdigest() != sha:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{path.name} download was corrupted (checksum mismatch); try again")
    part.replace(path)
    if path == RUNTIME[0] and not WIN:
        path.chmod(0o755)


def install() -> None:
    """Background thread; progress in `state`."""
    if state["installing"]:
        return
    items = [RUNTIME, MODEL]
    gpu = GPU.get("nt" if WIN else "posix")
    if gpu and sys.platform != "darwin":
        items.append(gpu)
    total = sum(i[3] for i in items if not i[0].exists())
    state.update(installing=True, error="", log=[], done_mb=0, total_mb=total, base_mb=0)
    try:
        for item in items:
            if item[0].exists():
                continue
            state["log"].append(f"Downloading {item[0].name} ({item[3]} MB)…")
            _fetch(*item)
            state["base_mb"] += item[3]
            state["done_mb"] = state["base_mb"]
        state["log"].append("Starting the model for a quick test…")
        t = time.time()
        if ask_json("Reply with JSON.", 'Say {"ok": true}', {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                                               "required": ["ok"]}) is None:
            tail = ""
            try:
                tail = (DIR / "server.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-6:]
                state["log"] += ["  " + line[:160] for line in tail]
            except OSError:
                pass
            if not RUNTIME[0].exists():
                raise RuntimeError("the model program was removed, probably by antivirus. Allow "
                                   f"{RUNTIME[0].name} in your antivirus and click Install again")
            raise RuntimeError("the model didn't start (details above). If antivirus blocked "
                               f"{RUNTIME[0].name}, allow it and try again")
        state["log"].append(f"Ready ({time.time() - t:.0f} s to start, {'graphics card' if state['gpu'] else 'CPU'}).")
    except Exception as e:  # noqa: BLE001
        state["error"] = str(e)
    finally:
        state["installing"] = False


# ------------------------------------------------------------------ run

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _launch(use_gpu: bool) -> bool:
    global _proc, _port
    _port = _free_port()
    threads = max(1, (os.cpu_count() or 4) - 1)
    cmd = [str(RUNTIME[0]), "-m", str(MODEL[0]), "--server", "--host", "127.0.0.1", "--port", str(_port),
           "-c", "4096", "-np", "1", "-t", str(threads), "--gpu", "auto" if use_gpu else "disable"]
    if use_gpu:
        cmd += ["-ngl", "999"]
    env = dict(os.environ, HOME=str(HOME))
    HOME.mkdir(parents=True, exist_ok=True)
    log = open(DIR / "server.log", "w", encoding="utf-8", errors="replace")
    flags = 0x08000000 if WIN else 0          # CREATE_NO_WINDOW: no extra console window
    if not WIN:
        cmd = ["sh", "-c", 'exec "$0" "$@"'] + cmd   # APE binaries start fine through sh everywhere
    _proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=str(DIR), creationflags=flags)
    import httpx
    deadline = time.time() + 180
    while time.time() < deadline:
        if _proc.poll() is not None:
            return False
        try:
            if httpx.get(f"http://127.0.0.1:{_port}/health", timeout=2).status_code == 200:
                text = (DIR / "server.log").read_text(encoding="utf-8", errors="replace")
                state["gpu"] = use_gpu and ("GPU support successfully loaded" in text or "offloaded" in text)
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    stop()
    return False


def start() -> bool:
    with _lock:
        if running():
            return True
        if not installed():
            return False
        state["starting"] = True
        try:
            gpu_ok = config.load().get("agent_gpu", "1") == "1"
            global _gpu_used
            _gpu_used = gpu_ok
            if _launch(gpu_ok):
                _watch_idle()
                return True
            if gpu_ok and _launch(False):            # graphics driver trouble: CPU only
                _watch_idle()
                return True
            return False
        finally:
            state["starting"] = False


def stop() -> None:
    global _proc
    p, _proc = _proc, None
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


atexit.register(stop)
_idle_thread: threading.Thread | None = None


def _watch_idle() -> None:
    global _idle_thread
    if _idle_thread and _idle_thread.is_alive():
        return
    def loop():
        while running():
            time.sleep(30)
            if time.time() - _last_use > IDLE_STOP:
                stop()
    _idle_thread = threading.Thread(target=loop, daemon=True)
    _idle_thread.start()


def _post(messages: list[dict], schema: dict | None, max_tokens: int) -> str | None:
    global _last_use
    import httpx
    if running() and _gpu_used is not None and _gpu_used != (config.load().get("agent_gpu", "1") == "1"):
        stop()                                     # the graphics-card setting changed: restart with it
    if not start():
        return None
    _last_use = time.time()
    body = {"messages": messages, "temperature": 0.1, "max_tokens": max_tokens, "cache_prompt": True}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
    try:
        r = httpx.post(f"http://127.0.0.1:{_port}/v1/chat/completions", json=body, timeout=120)
        r.raise_for_status()
        d = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    _last_use = time.time()
    t = d.get("timings") or {}
    if t.get("predicted_per_second"):
        state["speed"] = round(t["predicted_per_second"], 1)
    return (d.get("choices") or [{}])[0].get("message", {}).get("content")


def ask_json(system: str, user: str, schema: dict, examples: list[tuple[str, dict]] = (),
             max_tokens: int = 320) -> dict | None:
    """One structured answer (the reply is forced to match `schema`). None if unavailable."""
    msgs = [{"role": "system", "content": system}]
    for u, a in examples:
        msgs += [{"role": "user", "content": u}, {"role": "assistant", "content": json.dumps(a)}]
    msgs.append({"role": "user", "content": user})
    text = _post(msgs, schema, max_tokens)
    try:
        out = json.loads(text) if text else None
    except ValueError:
        return None
    return out if isinstance(out, dict) else None
