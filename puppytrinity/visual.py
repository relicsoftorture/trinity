"""Optional visual similarity ("Similar look"): finds pictures that look alike (style,
colours, composition), not just pictures with the same tags.

Model: CLIP ViT-B/32 image encoder, 8-bit quantized ONNX (Xenova/clip-vit-base-patch32,
MIT licence, ~89 MB). Runs on the CPU with onnxruntime: measured ~35 ms per image on 4 cores.
Measured benefit (Danbooru, 36 seed pictures by 12 artists, 245-picture pool): the seed's own
artist appeared in the top 7 for 23% of the possible slots visually, vs 12% by tag overlap and
3% in normal quality order, i.e. it finds the same style about twice as often as tags.

Installed on demand from Settings, so the base app stays small.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import threading
from collections import OrderedDict

from . import config
from .aidetect import _run, _uv     # same on-demand installer as the AI detector

MODEL_URL = ("https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/"
             "6b7c523703ae26e39be4b03774966f8571c7f523/onnx/vision_model_quantized.onnx")
MODEL_SHA256 = "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299"
MODEL_PATH = config.DATA_DIR / "models" / "clip-vit-b32-q8.onnx"
MEAN = (0.48145466, 0.4578275, 0.40821073)
STD = (0.26862954, 0.26130258, 0.27577711)

_lock = threading.Lock()
_sess = None
_cache: OrderedDict = OrderedDict()      # image url -> unit vector (float16)
_CACHE_MAX = 4000
state = {"installing": False, "log": [], "error": ""}


def _libs() -> bool:
    return all(importlib.util.find_spec(m) is not None for m in ("onnxruntime", "numpy"))


def installed() -> bool:
    return _libs() and MODEL_PATH.exists()


def ready() -> bool:
    return _sess is not None


def install() -> None:
    """Runs in a background thread; progress in `state`."""
    if state["installing"]:
        return
    state.update(installing=True, error="", log=["Installing onnxruntime + numpy (~20 MB)…"])
    try:
        if not _libs():
            if not _run(_uv() + ["onnxruntime", "numpy"]):
                raise RuntimeError("onnxruntime install failed (see log)")
            importlib.invalidate_caches()
        if not MODEL_PATH.exists():
            state["log"].append("Downloading the image model (~89 MB)…")
            _download()
        state["log"].append("Loading…")
        load()
        state["log"].append("Ready.")
    except Exception as e:  # noqa: BLE001
        state["error"] = str(e)
    finally:
        state["installing"] = False


def _download() -> None:
    import httpx
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = MODEL_PATH.with_suffix(".part")
    h = hashlib.sha256()
    with httpx.stream("GET", MODEL_URL, follow_redirects=True, timeout=120,
                      headers={"User-Agent": config.USER_AGENT}) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
                h.update(chunk)
    if h.hexdigest() != MODEL_SHA256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("model download was corrupted (checksum mismatch); try again")
    tmp.replace(MODEL_PATH)


def load() -> None:
    global _sess
    with _lock:
        if _sess is not None:
            return
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, (os.cpu_count() or 4) - 1)   # leave a core for the UI
        _sess = ort.InferenceSession(str(MODEL_PATH), opts, providers=["CPUExecutionProvider"])


def _prep(data: bytes):
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.seek(0)
    if im.format == "JPEG":
        im.draft("RGB", (448, 448))
    im = im.convert("RGB")
    w, h = im.size
    s = 224 / min(w, h)
    im = im.resize((max(224, round(w * s)), max(224, round(h * s))), Image.BICUBIC)
    w, h = im.size
    left, top = (w - 224) // 2, (h - 224) // 2
    x = np.asarray(im.crop((left, top, left + 224, top + 224)), np.float32) / 255.0
    x = (x - np.array(MEAN, np.float32)) / np.array(STD, np.float32)
    return x.transpose(2, 0, 1)


def embed(items: list[tuple[str, bytes]]) -> dict[str, object]:
    """url -> unit vector for each readable image (cached). Blocking: call in a thread."""
    import numpy as np
    if _sess is None:
        load()
    out, todo = {}, []
    for url, data in items:
        if url in _cache:
            _cache.move_to_end(url)
            out[url] = _cache[url]
            continue
        try:
            todo.append((url, _prep(data)))
        except Exception:  # noqa: BLE001 - unreadable image: skip it
            pass
    with _lock:
        for i in range(0, len(todo), 8):
            chunk = todo[i:i + 8]
            vecs = _sess.run(None, {"pixel_values": np.stack([x for _, x in chunk])})[0]
            for (url, _), v in zip(chunk, vecs):
                v = (v / (np.linalg.norm(v) or 1)).astype(np.float16)
                _cache[url] = out[url] = v
                if len(_cache) > _CACHE_MAX:
                    _cache.popitem(last=False)
    return out


def similarity(a, b) -> float:
    import numpy as np
    return float(np.dot(a.astype(np.float32), b.astype(np.float32)))
