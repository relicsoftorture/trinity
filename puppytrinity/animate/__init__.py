"""GIF maker: one-click setup, and a session per picture (settings, painted area, versions)."""
from __future__ import annotations

import copy
import importlib.util
import io
import threading
import time
import uuid
from collections import OrderedDict

from .. import config, safety

LIBS = ["numpy==2.5.3", "opencv-python-headless==5.1.0.95", "onnxruntime==1.29.0", "imageio-ffmpeg==0.8.2"]
OUT_DIR = config.SAVE_DIR / "gifs"
WORK_DIR = config.DATA_DIR / "_cache" / "gif"
MAX_SIDE = 2048
state = {"installing": False, "log": [], "error": "", "what": ""}
_jobs: "OrderedDict[str, Job]" = OrderedDict()
_lock = threading.Lock()


def libs_ok() -> bool:
    return all(importlib.util.find_spec(m) is not None for m in ("numpy", "cv2", "onnxruntime", "imageio_ffmpeg"))


def installed() -> bool:
    from . import models
    return libs_ok() and models.have("mask")


def tagger_installed() -> bool:
    from . import models
    return models.have("tagger") and models.have("tags")


def install(tagger: bool = False) -> None:
    """Background thread: libraries (~110 MB), the character model (176 MB) and, for uploaded
    pictures, the tagger (380 MB). Progress in `state`."""
    from ..aidetect import _run, _uv
    if state["installing"]:
        return
    state.update(installing=True, error="", log=[], what="tagger" if tagger else "gif")
    try:
        if not libs_ok():
            state["log"].append("Installing the animation libraries (~110 MB)…")
            if not _run(_uv() + LIBS):
                raise RuntimeError("library install failed (see log)")
            importlib.invalidate_caches()
        from . import models
        log = state["log"].append
        if not models.have("mask"):
            log("Downloading the character outline model (176 MB)…")
            models.download("mask", log)
        if tagger:
            for name in ("tagger", "tags"):
                if not models.have(name):
                    log("Downloading the picture checker (380 MB)…" if name == "tagger" else "…its tag list")
                    models.download(name, log)
        log("Ready.")
    except Exception as e:  # noqa: BLE001
        state["error"] = str(e)
    finally:
        state["installing"] = False


class Job:
    def __init__(self, rgb, source: dict):
        from . import engine
        self.id = uuid.uuid4().hex[:12]
        self.rgb = rgb
        self.source = source
        self.mask = None
        self.region = None
        self.params = engine.default_params()
        self.versions: list[dict] = []
        self.created = time.time()
        self.preview_n = 0
        self.lock = threading.Lock()
        self.dir = WORK_DIR / self.id
        self.dir.mkdir(parents=True, exist_ok=True)

    def snapshot(self, text: str, notes: list[str]) -> None:
        self.versions.append({"n": len(self.versions) + 1, "params": copy.deepcopy(self.params), "text": text,
                              "notes": notes, "at": time.time()})

    def info(self) -> dict:
        from . import engine
        h, w = self.rgb.shape[:2]
        return {"id": self.id, "width": w, "height": h, "params": self.params, "effects": engine.EFFECTS,
                "has_region": self.region is not None and float(self.region.max()) > 0.5,
                "has_character": self.mask is not None and float((self.mask > 0.5).mean()) > 0.01,
                "versions": [{k: v for k, v in x.items() if k != "params"} for x in self.versions],
                "source": self.source}


def get(jid: str) -> "Job | None":
    return _jobs.get(jid)


def open_image(data: bytes, nsfw: bool, board: tuple[str, frozenset] | None, source: dict) -> Job:
    """Decode, check against the safety rules, find the character. Blocking: run in a thread.
    board: (rating, tags) when the picture came from a board; otherwise the tagger reads it."""
    import numpy as np
    from PIL import Image
    from . import models
    im = Image.open(io.BytesIO(data))
    im.seek(0)
    im = im.convert("RGB")
    if max(im.size) > MAX_SIDE:
        im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    rgb = np.asarray(im).copy()
    if board is None:
        if not tagger_installed():
            raise NeedsTagger()
        tags, rating = models.tag_image(rgb)
        if nsfw and rating != "g" and tags & models.UPLOAD_REAL:
            raise safety.Blocked("This picture can't be animated in NSFW mode: no real people or photos.")
    else:
        rating, tags = board[0], set(board[1])
    if not safety.allowed(set(tags), rating, nsfw):
        if tags & safety.FETISH_MINOR_TAGS or (nsfw and tags & safety.MINOR_TAGS):
            raise safety.Blocked("This picture can't be animated: no sexualised content involving minors.")
        if nsfw and tags & safety.REAL_TAGS:
            raise safety.Blocked("This picture can't be animated in NSFW mode: no real people or photos.")
        raise safety.Blocked("This picture isn't rated safe. Turn on NSFW mode (18+) to animate it.")
    job = Job(rgb, source)
    job.mask = models.character_mask(rgb)
    with _lock:
        _jobs[job.id] = job
        while len(_jobs) > 6:                         # each holds a picture in memory
            _, old = _jobs.popitem(last=False)
            import shutil
            shutil.rmtree(old.dir, ignore_errors=True)
    job.snapshot("start", [])
    return job


class NeedsTagger(Exception):
    """Uploaded pictures need the picture checker (one-time download)."""


def set_region(job: Job, png: bytes) -> None:
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert("L").resize((job.rgb.shape[1], job.rgb.shape[0]), Image.BILINEAR)
    job.region = np.asarray(im, np.float32) / 255.0


def render(job: Job, fmt: str, fps: int, size: int, quality: str, path, progress=None) -> dict:
    from . import engine
    with job.lock:
        sc = engine.build_scene(job.rgb, job.mask, job.region, size, job.params)
        return engine.encode(sc, job.params, path, fmt, fps, quality, progress)
