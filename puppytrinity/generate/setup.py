"""Optional installs for generation: the Python libraries and the model files.

Nothing runs until the user confirms. The libraries install into the app's own environment like
the other optional features (AI detector, GIF maker); model files download resumably with checksums.
"""
from __future__ import annotations

import threading
import time

from .. import aidetect
from . import hardware, local, models

state: dict = {"running": False, "stage": "", "message": "", "done": 0, "total": 0, "speed": 0.0,
               "error": "", "log": [], "finished": False}
_cancel = threading.Event()
_thread: threading.Thread | None = None
TORCH_CUDA = "https://download.pytorch.org/whl/cu126"
TORCH_CPU = "https://download.pytorch.org/whl/cpu"
PACKAGES = ["diffusers==0.43.0", "transformers>=5.24.1", "accelerate", "safetensors"]


def plan(model_keys: list[str], settings: dict) -> dict:
    root = local.models_dir(settings)
    hw = hardware.detect(root)
    items = []
    need_bytes = 0
    for k in model_keys:
        spec = models.MODELS[k]
        st = models.status(root, spec)
        items.append({**spec.public(), **st})
        need_bytes += max(spec.size - st["downloaded_bytes"], 0)
    miss = local.deps_missing()
    deps_gb = 3.0 if miss else 0.0
    advice = hardware.advise(hw, (need_bytes / 1024 ** 3) + deps_gb)
    return {"hardware": hw, "advice": advice, "models": items, "models_dir": str(root),
            "deps_missing": miss, "deps_download_gb": deps_gb if miss else 0,
            "download_gb": round(need_bytes / 1e9 + deps_gb, 2),   # decimal GB, as Hugging Face shows sizes
            "needs_disk_gb": round((need_bytes / 1024 ** 3 + deps_gb) * 1.1, 1)}


def _log(msg: str) -> None:
    state["log"] = (state["log"] + [msg])[-40:]
    state["message"] = msg


def _install_deps(gpu: bool) -> None:
    if "torch" in local.deps_missing():
        _log("Installing PyTorch" + (" (NVIDIA)…" if gpu else " (CPU)…"))
        if not aidetect._run(aidetect._uv() + ["torch", "--index-url", TORCH_CUDA if gpu else TORCH_CPU]):
            raise RuntimeError("PyTorch install failed (see log)")
    rest = [p for p in PACKAGES if p.split("=")[0].split(">")[0] in local.deps_missing()]
    if rest:
        _log("Installing diffusers and friends…")
        if not aidetect._run(aidetect._uv() + rest):
            raise RuntimeError("Installing the generation libraries failed (see log)")


def _worker(model_keys: list[str], settings: dict) -> None:
    root = local.models_dir(settings)
    try:
        if local.deps_missing():
            state["stage"] = "libraries"
            _install_deps(bool(hardware.detect(root)["gpu"]))
        for k in model_keys:
            spec = models.MODELS[k]
            state.update(stage=f"model:{k}", done=0, total=spec.size)
            _log(f"Downloading {spec.label} ({spec.size / 1024 ** 3:.1f} GB)…")

            def prog(p):
                state.update(done=p["done"], total=p["total"], speed=p["speed"], message=f"{p['file']}")
            models.download(spec, root, prog, _cancel.is_set)
            _log(f"{spec.label}: downloaded and checksum-verified.")
        state.update(stage="done", message="Ready.", finished=True)
    except models.Cancelled:
        state.update(stage="cancelled", message="Cancelled. Downloaded parts are kept, so it resumes next time.")
    except Exception as e:  # noqa: BLE001
        state.update(stage="error", error=str(e)[:400], message=str(e)[:400])
    finally:
        state["running"] = False


def start(model_keys: list[str], settings: dict) -> bool:
    global _thread
    if state["running"]:
        return False
    _cancel.clear()
    state.update(running=True, stage="starting", message="Starting…", done=0, total=0, speed=0.0, error="",
                 log=[], finished=False, started=time.time())
    _thread = threading.Thread(target=_worker, args=(model_keys, settings), daemon=True)
    _thread.start()
    return True


def cancel() -> None:
    _cancel.set()
