"""Favourites and followed searches, stored as JSON in the profile folder (see config).

Favourites keep a local thumbnail copy, because some sites (Sankaku, Pixiv) hand
out image links that expire.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid

from . import config

FAV_FILE = config.PROFILE_DIR / "favorites.json"
FOLLOW_FILE = config.PROFILE_DIR / "follows.json"
THUMB_DIR = config.PROFILE_DIR / "favorites_thumbs"
THUMB_DIR.mkdir(parents=True, exist_ok=True)
_lock = threading.Lock()
SEEN_MAX = 600   # remembered result keys per followed search


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing or corrupt file
        return default


def _write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def post_key(post: dict) -> str:
    return f"{post.get('source')}:{post.get('id')}"


def thumb_name(key: str) -> str:
    return re.sub(r"[^\w.-]", "_", key) + ".jpg"


# ------------------------------------------------------------- favourites

def favorites() -> list[dict]:
    with _lock:
        return _read(FAV_FILE, [])


def add_favorite(post: dict, thumb: bytes | None, board: str = "") -> dict:
    key = post_key(post)
    entry = {k: post.get(k) for k in (
        "source", "id", "post_url", "preview_url", "grid_url", "sample_url", "file_url", "md5", "rating", "tags",
        "artists", "characters", "copyrights", "width", "height", "score", "ext", "is_video", "is_ai",
        "original_source", "created", "also_on")}
    entry["key"], entry["added"], entry["board"] = key, time.time(), clean_board(board)
    if thumb:
        (THUMB_DIR / thumb_name(key)).write_bytes(thumb)
        entry["local_thumb"] = thumb_name(key)
    with _lock:
        favs = [f for f in _read(FAV_FILE, []) if f.get("key") != key]
        favs.insert(0, entry)
        _write(FAV_FILE, favs)
    return entry


def remove_favorite(key: str) -> None:
    with _lock:
        favs = _read(FAV_FILE, [])
        for f in favs:
            if f.get("key") == key and f.get("local_thumb"):
                (THUMB_DIR / f["local_thumb"]).unlink(missing_ok=True)
        _write(FAV_FILE, [f for f in favs if f.get("key") != key])


def clean_board(name: str | None) -> str:
    return re.sub(r"\s+", " ", str(name or "")).strip()[:40]


def set_board(key: str, board: str) -> None:
    with _lock:
        favs = _read(FAV_FILE, [])
        for f in favs:
            if f.get("key") == key:
                f["board"] = clean_board(board)
        _write(FAV_FILE, favs)


def rename_board(old: str, new: str) -> None:
    """Rename a board; renaming to "" (delete) moves its images back to Unsorted."""
    old, new = clean_board(old), clean_board(new)
    with _lock:
        favs = _read(FAV_FILE, [])
        for f in favs:
            if f.get("board", "") == old:
                f["board"] = new
        _write(FAV_FILE, favs)


def favorite_keys() -> set[str]:
    return {f.get("key") for f in favorites()}


# --------------------------------------------------------------- follows

def follows() -> list[dict]:
    with _lock:
        return _read(FOLLOW_FILE, [])


def add_follow(tags: list[str], nsfw: bool, no_ai: bool, label: str = "", exclude: list[str] | None = None) -> dict:
    exclude = sorted(set(exclude or []))
    f = {"id": uuid.uuid4().hex[:10], "tags": tags, "exclude": exclude, "nsfw": nsfw, "no_ai": no_ai,
         "label": label or " ".join(tags + ["-" + e for e in exclude]), "seen": [], "new": 0, "new_keys": [],
         "checked": 0, "created": time.time()}
    with _lock:
        data = _read(FOLLOW_FILE, [])
        data = [x for x in data if not (x["tags"] == tags and x["nsfw"] == nsfw and x["no_ai"] == no_ai
                                        and sorted(x.get("exclude") or []) == exclude)]
        data.append(f)
        _write(FOLLOW_FILE, data)
    return f


def remove_follow(fid: str) -> None:
    with _lock:
        _write(FOLLOW_FILE, [x for x in _read(FOLLOW_FILE, []) if x["id"] != fid])


def update_follow(fid: str, current_keys: list[str]) -> dict | None:
    """Record a check: results not seen before count as new. The very first check
    only remembers what already exists, so a new follow starts at 0 new."""
    with _lock:
        data = _read(FOLLOW_FILE, [])
        for f in data:
            if f["id"] == fid:
                if not f.get("seen") and not f.get("checked"):
                    f["seen"], new = current_keys[:SEEN_MAX], []
                else:
                    seen = set(f.get("seen", []))
                    new = [k for k in current_keys if k not in seen]
                f["new_keys"] = list(dict.fromkeys(new + f.get("new_keys", [])))[:SEEN_MAX]
                f["new"] = len(f["new_keys"])
                f["checked"] = time.time()
                _write(FOLLOW_FILE, data)
                return f
    return None


def mark_follow_seen(fid: str) -> None:
    with _lock:
        data = _read(FOLLOW_FILE, [])
        for f in data:
            if f["id"] == fid:
                f["seen"] = list(dict.fromkeys(f.get("new_keys", []) + f.get("seen", [])))[:SEEN_MAX]
                f["new_keys"], f["new"] = [], 0
        _write(FOLLOW_FILE, data)
