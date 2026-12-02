""""For you": a small, local taste model. Nothing leaves this PC.

Learns which artists, characters and (distinctive) tags you like from:
  favourites (strongest), saved/downloaded images, pictures you look at for a while,
  and "show fewer like this" (negative).
Each result's quality is then nudged by at most +-20% (MAX_BOOST), so quality still decides
the order; your taste breaks near-ties and lifts favourite artists. Every boosted card can
say why ("You saved 12 by wlop").
"""
from __future__ import annotations

import json
import math
import re
import threading
import time

from . import config, storage

FILE = config.PROFILE_DIR / "prefs.json"
MAX_BOOST = 0.20
WEIGHTS = {   # per event: artist, character, tag
    "fav": (3.0, 1.0, 0.25),
    "save": (2.0, 0.6, 0.15),
    "open": (0.5, 0.2, 0.04),
    "dislike": (-3.0, -1.0, -0.3),
}
CAP = 12.0    # per artist/character/tag, both directions
# Tags too common or technical to say anything about taste.
_GENERIC = re.compile(
    r"^(\d+(girl|boy|other)s?|solo|multiple_.*|highres|absurdres|lowres|commentary.*|.*_commentary|"
    r"translat.*|.*_request|bad_.*|md5_mismatch|tagme|signature|artist_name|watermark|web_address|"
    r"dated|simple_background|white_background|looking_at_viewer|smile|open_mouth|blush|long_hair|"
    r"short_hair|breasts|.*_eyes|.*_hair|original|ai-generated|rating:.*|official_art)$")
_lock = threading.Lock()
_fav_cache: tuple[float, dict] | None = None


def _empty() -> dict:
    return {"artist": {}, "character": {}, "tag": {}, "counts": {"artist": {}}}


def _load() -> dict:
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        return {**_empty(), **d}
    except Exception:  # noqa: BLE001 - none yet / corrupt
        return _empty()


def _save(d: dict) -> None:
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    tmp.replace(FILE)


def _parts(post: dict) -> tuple[list[str], list[str], list[str]]:
    artists = [a.lower() for a in post.get("artists") or [] if a]
    chars = [c.lower() for c in post.get("characters") or [] if c]
    named = set(artists) | set(chars) | {c.lower() for c in post.get("copyrights") or []}
    tags = [t for t in post.get("tags") or [] if t not in named and not _GENERIC.match(t)]
    return artists, chars, tags[:40]


def _add(model: dict, post: dict, kind: str, times: float = 1.0) -> None:
    wa, wc, wt = WEIGHTS[kind]
    artists, chars, tags = _parts(post)
    for name, w, bucket in [(a, wa, "artist") for a in artists] + [(c, wc, "character") for c in chars] + \
                           [(t, wt, "tag") for t in tags]:
        cur = model[bucket].get(name, 0.0) + w * times
        model[bucket][name] = max(-CAP, min(CAP, cur))


def record(kind: str, post: dict) -> None:
    """kind: save / open / dislike (favourites are read live from storage)."""
    if kind not in WEIGHTS or kind == "fav":
        return
    with _lock:
        d = _load()
        _add(d, post, kind)
        if kind == "save":
            for a in _parts(post)[0]:
                d["counts"]["artist"][a] = d["counts"]["artist"].get(a, 0) + 1
        d["updated"] = time.time()
        _save(d)


def reset() -> None:
    with _lock:
        _save(_empty())


def _from_favourites() -> tuple[dict, dict]:
    """Taste from favourites, recomputed when they change (cheap: cached for 20 s)."""
    global _fav_cache
    if _fav_cache and time.time() - _fav_cache[0] < 20:
        return _fav_cache[1]
    model, counts = _empty(), {}
    for f in storage.favorites():
        _add(model, f, "fav")
        for a in _parts(f)[0]:
            counts[a] = counts.get(a, 0) + 1
    _fav_cache = (time.time(), (model, counts))
    return model, counts


def snapshot() -> dict:
    """The combined model for one search session."""
    ev = _load()
    fav, fav_counts = _from_favourites()
    out = {"artist": {}, "character": {}, "tag": {}, "fav_counts": fav_counts,
           "save_counts": ev["counts"].get("artist", {})}
    for bucket in ("artist", "character", "tag"):
        for src in (ev[bucket], fav[bucket]):
            for k, v in src.items():
                out[bucket][k] = max(-CAP, min(CAP, out[bucket].get(k, 0.0) + v))
    out["empty"] = not any(out[b] for b in ("artist", "character", "tag"))
    return out


def boost(model: dict, post) -> tuple[float, str]:
    """(multiplier within 1 +- MAX_BOOST, reason). `post` is a sources.Post."""
    if not model or model.get("empty"):
        return 1.0, ""
    pd = {"artists": post.artists, "characters": post.characters, "copyrights": post.copyrights, "tags": post.tags}
    artists, chars, tags = _parts(pd)
    contrib = [(model["artist"].get(a, 0.0), "artist", a) for a in artists] + \
              [(model["character"].get(c, 0.0), "character", c) for c in chars]
    tag_sum = sum(model["tag"].get(t, 0.0) for t in tags)
    raw = sum(v for v, _, _ in contrib) + max(-3.0, min(3.0, tag_sum))
    mult = 1.0 + MAX_BOOST * math.tanh(raw / 6.0)
    why = ""
    if mult >= 1.04:
        v, bucket, name = max(contrib, default=(0, "", ""))
        if bucket == "artist" and v > 0:
            n = model["fav_counts"].get(name, 0)
            s = model["save_counts"].get(name, 0)
            why = (f"You saved {n} by {name}" if n else f"You downloaded {s} by {name}" if s
                   else f"You often look at {name}'s work")
        elif bucket == "character" and v > 0:
            why = f"You often save {name.replace('_', ' ')}"
        elif tag_sum > 0:
            top = max(tags, key=lambda t: model["tag"].get(t, 0.0))
            why = f"Like pictures you saved ({top.replace('_', ' ')})"
    elif mult <= 0.96:
        why = "Shown lower: you marked similar pictures 'show fewer'"
    return round(mult, 4), why
