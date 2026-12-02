"""Optional "strict" AI-art detection for images that aren't tagged as AI.

Model: haywoodsloan/ai-image-detector-deploy (Apache-2.0). Measured on 60 anime
images (threshold 0.8): caught 15/20 AI images, wrongly flagged 6/40 human-drawn
ones. Useful as a hint, not proof, so the UI marks by default and hides only if
the user asks.

Needs PyTorch (CPU) + transformers + the model (~1 GB total), installed on demand
from Settings so the base app stays small.
"""
from __future__ import annotations

import importlib.util
import io
import os
import shutil
import subprocess
import sys
import threading

MODEL = "haywoodsloan/ai-image-detector-deploy"
TRANSFORMERS = "transformers==5.24.1"
_lock = threading.Lock()
_model = None
_processor = None
_ai_index = 1
state = {"installing": False, "log": [], "error": ""}


def installed() -> bool:
    return all(importlib.util.find_spec(m) is not None for m in ("torch", "transformers"))


def ready() -> bool:
    return _model is not None


def _uv() -> list[str]:
    uv = os.environ.get("PUPPYTRINITY_UV") or os.environ.get("ARTFINDER_UV") or shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", sys.executable]
    return [sys.executable, "-m", "pip", "install"]


def _run(cmd: list[str]) -> bool:
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    for line in proc.stdout:
        state["log"] = (state["log"] + [line.rstrip()])[-40:]
    return proc.wait() == 0


def install() -> None:
    """Runs in a background thread; progress in `state`."""
    if state["installing"]:
        return
    state.update(installing=True, error="", log=["Installing PyTorch (CPU)…"])
    try:
        if importlib.util.find_spec("torch") is None:
            if not _run(_uv() + ["torch", "--index-url", "https://download.pytorch.org/whl/cpu"]):
                raise RuntimeError("PyTorch install failed (see log)")
        state["log"].append("Installing transformers…")
        if not _run(_uv() + [TRANSFORMERS]):
            raise RuntimeError("transformers install failed (see log)")
        importlib.invalidate_caches()
        state["log"].append("Downloading the detector model (~780 MB)…")
        load()
        state["log"].append("Ready.")
    except Exception as e:  # noqa: BLE001
        state["error"] = str(e)
    finally:
        state["installing"] = False


def load() -> None:
    global _model, _processor, _ai_index
    with _lock:
        if _model is not None:
            return
        import torch
        from transformers import AutoImageProcessor, AutoModelForImageClassification
        torch.set_num_threads(max(1, (os.cpu_count() or 4) - 1))
        _processor = AutoImageProcessor.from_pretrained(MODEL)
        _model = AutoModelForImageClassification.from_pretrained(MODEL).eval()
        labels = {int(k): v.lower() for k, v in _model.config.id2label.items()}
        _ai_index = next((i for i, v in labels.items() if "artificial" in v or v in ("ai", "fake")), 1)


def score(images: list[bytes]) -> list[float | None]:
    """Probability each image is AI-generated (None if unreadable). Blocking: call in a thread."""
    if _model is None:
        load()
    import torch
    from PIL import Image
    pil, idx = [], []
    for i, data in enumerate(images):
        try:
            im = Image.open(io.BytesIO(data))
            im.seek(0)
            pil.append(im.convert("RGB"))
            idx.append(i)
        except Exception:  # noqa: BLE001
            pass
    out: list[float | None] = [None] * len(images)
    with _lock, torch.inference_mode():
        for start in range(0, len(pil), 8):
            batch = _processor(images=pil[start:start + 8], return_tensors="pt")
            probs = _model(**batch).logits.softmax(-1)[:, _ai_index].tolist()
            for j, p in enumerate(probs):
                out[idx[start + j]] = round(float(p), 3)
    return out
