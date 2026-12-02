"""The two small image models the GIF maker uses (both Apache-2.0, run on the CPU with onnxruntime):

- isnet-anime (skytnt/anime-seg): finds the character(s), so depth and breathing move the
  right pixels. It only outlines; it never draws anything.
- WD ViT tagger v3 (SmilingWolf): tags uploaded pictures (rating, minors, photos) so the
  same safety rules as search apply to images that didn't come from a board.
"""
from __future__ import annotations

import csv
import hashlib
import os
import threading

from .. import config          # numpy is imported only when a model runs (it's installed on demand)

DIR = config.DATA_DIR / "models"
_HF = "https://huggingface.co/"
FILES = {
    "mask": (DIR / "isnetis.onnx", _HF + "skytnt/anime-seg/resolve/main/isnetis.onnx",
             "f15622d853e8260172812b657053460e20806f04b9e05147d49af7bed31a6e99", 176),
    "tagger": (DIR / "wd-vit-tagger-v3.onnx", _HF + "SmilingWolf/wd-vit-tagger-v3/resolve/main/model.onnx",
               "35f23693620b668f4d53fd3c62bf65e40af739bc52c7eb0fbc49258b58d065b6", 379),
    "tags": (DIR / "wd-vit-tagger-v3.csv", _HF + "SmilingWolf/wd-vit-tagger-v3/resolve/main/selected_tags.csv",
             "298633d94d0031d2081c0893f29c82eab7f0df00b08483ba8f29d1e979441217", 1),
}
_lock = threading.Lock()
_sess: dict = {}


def have(name: str) -> bool:
    return FILES[name][0].exists()


def download(name: str, log=None) -> None:
    import httpx
    path, url, sha, mb = FILES[name]
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    h = hashlib.sha256()
    done = 0
    with httpx.stream("GET", url, follow_redirects=True, timeout=120,
                      headers={"User-Agent": config.USER_AGENT}) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if log and done % (25 << 20) < len(chunk):
                    log(f"  {done >> 20} of ~{mb} MB")
    if h.hexdigest() != sha:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{path.name} download was corrupted (checksum mismatch); try again")
    tmp.replace(path)


def _session(name: str):
    with _lock:
        if name not in _sess:
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = max(1, (os.cpu_count() or 4) - 1)     # leave a core for the UI
            _sess[name] = ort.InferenceSession(str(FILES[name][0]), opts, providers=["CPUExecutionProvider"])
        return _sess[name]


def character_mask(rgb, s: int = 1024):
    """float32 HxW in 0..1: where the character(s) are."""
    import cv2
    import numpy as np
    h0, w0 = rgb.shape[:2]
    h, w = (s, int(s * w0 / h0)) if h0 > w0 else (int(s * h0 / w0), s)
    ph, pw = s - h, s - w
    x = np.zeros((s, s, 3), np.float32)
    x[ph // 2:ph // 2 + h, pw // 2:pw // 2 + w] = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA) / 255.0
    out = _session("mask").run(None, {"img": x.transpose(2, 0, 1)[None]})[0][0][0]
    out = out[ph // 2:ph // 2 + h, pw // 2:pw // 2 + w]
    return np.clip(cv2.resize(out, (w0, h0), interpolation=cv2.INTER_LINEAR), 0, 1).astype(np.float32)


_tag_names: list[tuple[str, int]] | None = None
UPLOAD_REAL = {"realistic", "photorealistic"}     # for uploads, "realistic" means a photo or photo-like


def tag_image(rgb, threshold: float = 0.35) -> tuple[set[str], str]:
    """(tags, rating) for an uploaded picture; rating is g / s / q / e like the boards use."""
    import cv2
    import numpy as np
    global _tag_names
    if _tag_names is None:
        with open(FILES["tags"][0], encoding="utf-8") as f:
            _tag_names = [(r["name"], int(r["category"])) for r in csv.DictReader(f)]
    sess = _session("tagger")
    inp = sess.get_inputs()[0]
    size = inp.shape[1] if isinstance(inp.shape[1], int) else 448
    h, w = rgb.shape[:2]
    m = max(h, w)
    sq = np.full((m, m, 3), 255, np.uint8)
    sq[(m - h) // 2:(m - h) // 2 + h, (m - w) // 2:(m - w) // 2 + w] = rgb
    x = cv2.resize(sq, (size, size), interpolation=cv2.INTER_AREA)[..., ::-1].astype(np.float32)   # model wants BGR
    probs = sess.run(None, {inp.name: x[None]})[0][0]
    ratings = {n: p for (n, c), p in zip(_tag_names, probs) if c == 9}
    from .. import safety
    careful = safety.MINOR_TAGS | safety.REAL_TAGS | UPLOAD_REAL       # count these even when less sure
    tags = {n for (n, c), p in zip(_tag_names, probs) if c != 9 and (p >= threshold or (n in careful and p >= 0.2))}
    best = max(ratings, key=ratings.get) if ratings else "general"
    rating = {"general": "g", "sensitive": "s", "questionable": "q", "explicit": "e"}.get(best, "q")
    return tags, rating
