"""Optional image-text matching for ranking ("does this picture look like what you typed?").

Uses the same CLIP ViT-B/32 as "Similar look": its image tower (already installed for that) plus the
text tower (Xenova/clip-vit-base-patch32, MIT, ~65 MB, 8-bit ONNX) and its tokenizer. The score
only nudges relevance (relevance.query_relevance gives it 20% when tag matching already found
something); tags stay the first signal. Off by default: it costs about 35 ms per picture on the CPU
plus the thumbnail download, so it runs on the newest batch of results only.

Not measured: this project has no labelled image set to show it improves ranking (and no access to the
image boards from where it was built). What IS tested: the model loads and scores obviously
matching text above obviously mismatching text on synthetic pictures.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import threading
from collections import OrderedDict

from . import config, images, visual
from .aidetect import _run, _uv

REV = "6b7c523703ae26e39be4b03774966f8571c7f523"
BASE = f"https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/{REV}/"
FILES = {   # name -> (url path, sha256)
    "text": ("onnx/text_model_quantized.onnx", "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a"),
    "tokenizer": ("tokenizer.json", "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd"),
}
DIR = config.DATA_DIR / "models"
TEXT_PATH = DIR / "clip-vit-b32-text-q8.onnx"
TOK_PATH = DIR / "clip-vit-b32-tokenizer.json"
PATHS = {"text": TEXT_PATH, "tokenizer": TOK_PATH}
# CLIP cosine similarity: measured on 4 synthetic pictures (solid colours, a yellow circle) a matching caption
# scored 0.28-0.37 and a mismatching one 0.24-0.26. These two numbers map that onto 0..1; they are estimates
# from that tiny check, not calibrated on anime art.
LO, HI = 0.18, 0.32
MAX_PER_BATCH = 40
TIMEOUT = 8.0

_lock = threading.Lock()
_sess = None
_tok = None
_text_cache: OrderedDict = OrderedDict()
state = {"installing": False, "log": [], "error": ""}


def _libs() -> bool:
    return all(importlib.util.find_spec(m) is not None for m in ("onnxruntime", "numpy", "tokenizers"))


def installed() -> bool:
    return _libs() and visual.MODEL_PATH.exists() and all(p.exists() for p in PATHS.values())


def enabled(settings: dict) -> bool:
    return str(settings.get("semantic_rank", "")) == "1" and installed()


def _fetch(name: str) -> None:
    import httpx
    rel, sha = FILES[name]
    path = PATHS[name]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    h = hashlib.sha256()
    with httpx.stream("GET", BASE + rel, follow_redirects=True, timeout=120,
                      headers={"User-Agent": config.USER_AGENT}) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
                h.update(chunk)
    if h.hexdigest() != sha:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{rel} failed its checksum; try again")
    tmp.replace(path)


def install() -> None:
    """Background thread; progress in `state`. Fetches the image tower too if Similar look isn't installed."""
    if state["installing"]:
        return
    state.update(installing=True, error="", log=["Installing onnxruntime, numpy, tokenizers…"])
    try:
        if not _libs():
            if not _run(_uv() + ["onnxruntime", "numpy", "tokenizers"]):
                raise RuntimeError("library install failed (see log)")
            importlib.invalidate_caches()
        if not visual.MODEL_PATH.exists():
            state["log"].append("Downloading the image model (~89 MB)…")
            visual._download()
        for name in FILES:
            if not PATHS[name].exists():
                state["log"].append(f"Downloading {FILES[name][0]}…")
                _fetch(name)
        load()
        state["log"].append("Ready.")
    except Exception as e:  # noqa: BLE001
        state["error"] = str(e)
    finally:
        state["installing"] = False


def load() -> None:
    global _sess, _tok
    with _lock:
        if _sess is not None:
            return
        import os

        import onnxruntime as ort
        from tokenizers import Tokenizer
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, (os.cpu_count() or 4) - 1)
        _sess = ort.InferenceSession(str(TEXT_PATH), opts, providers=["CPUExecutionProvider"])
        _tok = Tokenizer.from_file(str(TOK_PATH))


def caption(tags: list[str]) -> str:
    """What to tell the model the picture should show: the searched tags in plain words."""
    words = []
    for t in tags[:8]:
        w = t.replace("_", " ").strip()
        if w and w not in words:
            words.append(w)
    return "an anime illustration of " + ", ".join(words)


def text_vec(text: str):
    """Unit vector for the text. Blocking (first call loads the model)."""
    import numpy as np
    if text in _text_cache:
        _text_cache.move_to_end(text)
        return _text_cache[text]
    if _sess is None:
        load()
    ids = _tok.encode(text).ids
    if len(ids) > 77:
        ids = ids[:76] + [ids[-1]]                 # keep the end-of-text token
    with _lock:
        v = _sess.run(None, {"input_ids": np.array([ids], dtype=np.int64)})[0][0]
    v = (v / (np.linalg.norm(v) or 1)).astype(np.float16)
    _text_cache[text] = v
    while len(_text_cache) > 64:
        _text_cache.popitem(last=False)
    return v


def to_unit(cos: float) -> float:
    return max(0.0, min(1.0, (cos - LO) / (HI - LO)))


async def annotate(client, vec, posts: list) -> int:
    """Set post.semantic (0..1) on up to MAX_PER_BATCH posts that don't have it. Best effort: a slow
    or failing image fetch leaves the post without a score and ranking simply ignores it."""
    todo = [p for p in posts if p.semantic is None and (p.grid_url or p.preview_url)][:MAX_PER_BATCH]
    if not todo:
        return 0
    sem = asyncio.Semaphore(8)

    async def get(p):
        url = p.grid_url or p.preview_url
        if not images.allowed_host(url):
            return None
        async with sem:
            try:
                return url, (await images.thumb(client, url))[0]
            except Exception:  # noqa: BLE001 - unavailable image: no score
                return None
    try:
        got = [g for g in await asyncio.wait_for(asyncio.gather(*[get(p) for p in todo]), TIMEOUT) if g]
        vecs = await asyncio.to_thread(visual.embed, got)
    except (asyncio.TimeoutError, OSError, ValueError):
        return 0
    n = 0
    for p in todo:
        v = vecs.get(p.grid_url or p.preview_url)
        if v is not None:
            p.semantic = to_unit(visual.similarity(vec, v))
            n += 1
    return n
