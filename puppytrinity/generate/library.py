"""Where generated pictures and chosen reference pictures live (in the profile, not in a cloud).

Each generated picture is saved as PNG with a JSON sidecar of everything needed to reproduce or
vary it. The sidecar never holds API keys or reference image bytes, only reference ids and hashes.
Reference pictures are decoded safely, size-limited, re-encoded (dropping metadata) and stored
under a content-hash id.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from PIL import Image, PngImagePlugin

from .. import config

MAX_REF_BYTES = 30 * 1024 * 1024
MAX_REF_PIXELS = 40_000_000
REF_SIDE = 1536
GID = re.compile(r"^g[0-9a-f]{12}$")
RID = re.compile(r"^r[0-9a-f]{16}$")
_lock = threading.Lock()


def root() -> Path:
    s = (config.load().get("generate_dir") or "").strip()
    p = Path(s) if s else config.PROFILE_DIR / "generated"
    p.mkdir(parents=True, exist_ok=True)
    return p


def refs_root() -> Path:
    p = config.PROFILE_DIR / "generate_refs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ----------------------------------------------------------------- generated pictures

def save(img: Image.Image, meta: dict) -> dict:
    """Store one result. `meta` must not contain secrets; it's written as-is."""
    gid = "g" + secrets.token_hex(6)
    meta = {**meta, "id": gid, "created": int(time.time())}
    info = PngImagePlugin.PngInfo()
    params = (f"{meta.get('prompt', '')}\nNegative prompt: {meta.get('negative', '')}\n"
              f"Steps: {meta.get('steps', '')}, CFG scale: {meta.get('cfg', '')}, Seed: {meta.get('seed', '')}, "
              f"Size: {img.width}x{img.height}, Model: {meta.get('model', '')}")
    info.add_text("parameters", params)
    buf = io.BytesIO()
    img.save(buf, "PNG", pnginfo=info)
    d = root()
    meta["width"], meta["height"] = img.width, img.height
    with _lock:
        _atomic(d / f"{gid}.png", buf.getvalue())
        _atomic(d / f"{gid}.json", json.dumps(meta, indent=1, ensure_ascii=False).encode())
    return meta


def get(gid: str) -> dict | None:
    if not GID.match(gid or ""):
        return None
    try:
        return json.loads((root() / f"{gid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def path(gid: str) -> Path | None:
    if not GID.match(gid or ""):
        return None
    p = root() / f"{gid}.png"
    return p if p.exists() else None


def listing(limit: int = 60, offset: int = 0) -> list[dict]:
    items = []
    for j in root().glob("g*.json"):
        if GID.match(j.stem):
            try:
                items.append(json.loads(j.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
    items.sort(key=lambda m: (m.get("created", 0), m.get("id", "")), reverse=True)
    return items[offset:offset + limit]


def delete(gid: str) -> bool:
    if not GID.match(gid or ""):
        return False
    hit = False
    for ext in ("png", "json"):
        try:
            (root() / f"{gid}.{ext}").unlink()
            hit = True
        except OSError:
            pass
    return hit


# ----------------------------------------------------------------- reference pictures

class BadImage(Exception):
    pass


def add_ref(data: bytes, origin: str, info: dict | None = None) -> dict:
    """Validate, normalise and store a reference picture. origin: upload | link | search | generated.
    For origin 'search' info carries the post's tags and rating so adult-mode checks can use them."""
    if len(data) > MAX_REF_BYTES:
        raise BadImage("That picture is too large (max 30 MB).")
    try:
        im = Image.open(io.BytesIO(data))
        if im.width * im.height > MAX_REF_PIXELS:
            raise BadImage("That picture has too many pixels.")
        im.load()
    except BadImage:
        raise
    except Exception:  # noqa: BLE001  (Pillow raises many kinds for bad data)
        raise BadImage("That file isn't a picture I can read.") from None
    im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
    if max(im.size) > REF_SIDE:
        im.thumbnail((REF_SIDE, REF_SIDE), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    png = buf.getvalue()
    rid = "r" + hashlib.sha256(png).hexdigest()[:16]
    meta = {"id": rid, "origin": origin, "width": im.width, "height": im.height, "added": int(time.time()),
            "info": {k: v for k, v in (info or {}).items() if k in ("tags", "rating", "source", "post_url", "key")}}
    d = refs_root()
    with _lock:
        _atomic(d / f"{rid}.png", png)
        old = ref_meta(rid)
        if old and old.get("origin") == "generated":      # keep the more trusted origin
            meta["origin"] = "generated"
        _atomic(d / f"{rid}.json", json.dumps(meta).encode())
    return meta


def ref_meta(rid: str) -> dict | None:
    if not RID.match(rid or ""):
        return None
    try:
        return json.loads((refs_root() / f"{rid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def ref_path(rid: str) -> Path | None:
    if not RID.match(rid or ""):
        return None
    p = refs_root() / f"{rid}.png"
    return p if p.exists() else None


def refs() -> list[dict]:
    out = [m for j in refs_root().glob("r*.json") if RID.match(j.stem) and (m := ref_meta(j.stem))]
    return sorted(out, key=lambda m: m.get("added", 0), reverse=True)


def delete_ref(rid: str) -> bool:
    if not RID.match(rid or ""):
        return False
    hit = False
    for ext in ("png", "json"):
        try:
            (refs_root() / f"{rid}.{ext}").unlink()
            hit = True
        except OSError:
            pass
    for key, ids in list(preset_refs_all().items()):
        if rid in ids:
            set_preset_refs(key, [i for i in ids if i != rid])
    return hit


def ref_from_generated(gid: str) -> dict | None:
    p = path(gid)
    return add_ref(p.read_bytes(), "generated", {"key": gid}) if p else None


# ----------------------------------------------------------------- reference sets per character preset

def _state_file() -> Path:
    return config.PROFILE_DIR / "generate_state.json"


def preset_refs_all() -> dict[str, list[str]]:
    try:
        d = json.loads(_state_file().read_text(encoding="utf-8")).get("preset_refs", {})
        return {k: [i for i in v if isinstance(i, str)] for k, v in d.items() if isinstance(v, list)}
    except (OSError, ValueError, AttributeError):
        return {}


def set_preset_refs(key: str, ids: list[str]) -> list[str]:
    ids = [i for i in dict.fromkeys(ids) if ref_meta(i)][:8]
    state = {}
    try:
        state = json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    state.setdefault("preset_refs", {})[key] = ids
    with _lock:
        _atomic(_state_file(), json.dumps(state).encode())
    return ids
