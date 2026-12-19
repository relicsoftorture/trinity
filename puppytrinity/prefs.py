""""For you": a small, local taste model. Nothing leaves this PC.

Learns which artists, characters, outfits, scenes, styles and (distinctive) tags you like from:
  favourites (strongest), saved/downloaded images, pictures you look at for a while,
  and "show fewer like this" (negative).
Care is taken not to overreact:
  - a preference needs a few observations before it counts fully (MIN_OBS), so one click is a hint;
  - it fades with time (half-life HALF_LIFE_DAYS), so old habits stop steering results;
  - each result's quality is nudged by at most +-20% (MAX_BOOST): quality and relevance still decide
    the order, your taste lifts favourite artists and breaks near-ties.
Per-character taste is kept apart: an artist you like for one character isn't assumed for another.
Every nudged card can say why ("You saved 12 by wlop"), and everything can be reset (all, or one character).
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
    "download": (2.0, 0.6, 0.15),
    "like": (1.5, 0.5, 0.1),            # "show more like this"
    "open": (0.5, 0.2, 0.04),
    "dislike": (-3.0, -1.0, -0.3),
}
CAP = 12.0                 # per artist/character/tag, both directions
HALF_LIFE_DAYS = 180.0     # events lose half their weight in this time
FAV_HALF_LIFE_DAYS = 540.0 # favourites are a stronger, deliberate signal: they fade slower
MIN_OBS = {"artist": 3, "character": 3, "tag": 4, "outfit": 4, "scene": 4, "style": 4}
MIN_DWELL = 3.0            # seconds looking at a picture before it counts as interest
BUCKETS = ("artist", "character", "tag", "outfit", "scene", "style")
# Tags too common or technical to say anything about taste.
_GENERIC = re.compile(
    r"^(\d+(girl|boy|other)s?|solo|multiple_.*|highres|absurdres|lowres|commentary.*|.*_commentary|"
    r"translat.*|.*_request|bad_.*|md5_mismatch|tagme|signature|artist_name|watermark|web_address|"
    r"dated|simple_background|white_background|looking_at_viewer|smile|open_mouth|blush|long_hair|"
    r"short_hair|breasts|.*_eyes|.*_hair|original|ai-generated|rating:.*|official_art)$")
_OUTFIT = re.compile(r"(dress|skirt|shirt|uniform|kimono|bikini|swimsuit|hoodie|jacket|coat|sweater|maid|armor|armour|"
                     r"leotard|apron|gloves|thighhighs|pantyhose|socks|shorts|pants|hat|ribbon|scarf|cape|cloak|"
                     r"_outfit|costume|yukata|miko|school_uniform|sailor|suit|bodysuit)")
_SCENE = re.compile(r"^(indoors|outdoors|night|day|sky|sunset|sunrise|beach|forest|city|room|classroom|rain|snow|"
                    r"scenery|cafe|bedroom|garden|ocean|mountain|street|rooftop|library|.*_background|.*_sky|"
                    r"cherry_blossoms|starry_sky|moon|field|river|lake|festival)$")
_STYLE = re.compile(r"^(monochrome|greyscale|sketch|lineart|watercolor.*|oil_painting.*|pixel_art|flat_color|"
                    r"realistic|chibi|traditional_media|3d|limited_palette|painting_\(medium\)|colored_pencil.*|"
                    r"ink_\(medium\)|sepia|retro_artstyle|impressionism|anime_coloring)$")
_lock = threading.Lock()
_fav_cache: tuple[float, dict] | None = None


def _empty() -> dict:
    return {"v": 2, **{b: {} for b in BUCKETS}, "by_char": {}, "counts": {"artist": {}}}


def _entry(v, now: float):
    """[value, last update, observations]; accepts the old plain-number format."""
    if isinstance(v, (int, float)):
        return [float(v), now, max(1, int(abs(v)))]
    return list(v)


def _load() -> dict:
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        out = {**_empty(), **d}
        now = d.get("updated", time.time())
        for b in BUCKETS:
            out[b] = {k: _entry(v, now) for k, v in (out.get(b) or {}).items()}
        out["by_char"] = {c: {a: _entry(v, now) for a, v in m.items()} for c, m in (out.get("by_char") or {}).items()}
        return out
    except Exception:  # noqa: BLE001 - none yet / corrupt
        return _empty()


def _save(d: dict) -> None:
    d["v"] = 2
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    tmp.replace(FILE)


def _bucket_of(tag: str) -> str:
    if _STYLE.match(tag):
        return "style"
    if _SCENE.match(tag):
        return "scene"
    if _OUTFIT.search(tag):
        return "outfit"
    return "tag"


def _parts(post: dict) -> tuple[list[str], list[str], list[str]]:
    artists = [a.lower() for a in post.get("artists") or [] if a]
    chars = [c.lower() for c in post.get("characters") or [] if c]
    named = set(artists) | set(chars) | {c.lower() for c in post.get("copyrights") or []}
    tags = [t for t in post.get("tags") or [] if t not in named and not _GENERIC.match(t)]
    return artists, chars, tags[:40]


def _decay(entry: list, now: float, half_life: float) -> float:
    age_days = max(0.0, (now - entry[1]) / 86400)
    return entry[0] * 0.5 ** (age_days / half_life)


def _bump(table: dict, name: str, delta: float, now: float, half_life: float = HALF_LIFE_DAYS) -> None:
    cur = table.get(name)
    value = _decay(cur, now, half_life) if cur else 0.0
    n = (cur[2] if cur else 0) + 1
    table[name] = [max(-CAP, min(CAP, value + delta)), now, n]


def _add(model: dict, post: dict, kind: str, now: float, times: float = 1.0, half_life: float = HALF_LIFE_DAYS) -> None:
    wa, wc, wt = WEIGHTS[kind]
    artists, chars, tags = _parts(post)
    for a in artists:
        _bump(model["artist"], a, wa * times, now, half_life)
    for c in chars:
        _bump(model["character"], c, wc * times, now, half_life)
        for a in artists:                      # this artist for THIS character, kept apart
            _bump(model["by_char"].setdefault(c, {}), a, wa * times, now, half_life)
    for t in tags:
        _bump(model[_bucket_of(t)], t, wt * times, now, half_life)


def record(kind: str, post: dict, dwell: float | None = None) -> None:
    """kind: like / save / download / open / dislike (favourites are read live from storage).
    For "open", `dwell` is seconds spent looking: under MIN_DWELL it is ignored (a stray click)."""
    if kind not in WEIGHTS or kind == "fav":
        return
    times = 1.0
    if kind == "open" and dwell is not None:
        if dwell < MIN_DWELL:
            return
        times = min(2.0, dwell / 8.0)
    with _lock:
        d = _load()
        now = time.time()
        _add(d, post, kind, now, times)
        if kind in ("save", "download"):
            for a in _parts(post)[0]:
                d["counts"]["artist"][a] = d["counts"]["artist"].get(a, 0) + 1
        d["updated"] = now
        _save(d)


def reset(character: str | None = None) -> None:
    """Forget everything, or only the taste learned for one character."""
    with _lock:
        if character is None:
            _save(_empty())
            return
        d = _load()
        d["by_char"].pop(character.lower(), None)
        d["character"].pop(character.lower(), None)
        _save(d)


def _from_favourites(now: float) -> tuple[dict, dict]:
    """Taste from favourites, recomputed when they change (cheap: cached for 20 s)."""
    global _fav_cache
    if _fav_cache and now - _fav_cache[0] < 20:
        return _fav_cache[1]
    model, counts = _empty(), {}
    for f in storage.favorites():
        _add(model, f, "fav", f.get("added") if isinstance(f.get("added"), (int, float)) else now,
             half_life=FAV_HALF_LIFE_DAYS)
        for a in _parts(f)[0]:
            counts[a] = counts.get(a, 0) + 1
    _fav_cache = (now, (model, counts))
    return model, counts


def _effective(entry: list, bucket: str, now: float, half_life: float) -> float:
    """Decayed value, scaled down until enough observations back it up."""
    return _decay(entry, now, half_life) * min(1.0, entry[2] / MIN_OBS[bucket])


def snapshot(now: float | None = None) -> dict:
    """The combined model for one search session (decayed, confidence-weighted)."""
    now = now or time.time()
    ev = _load()
    fav, fav_counts = _from_favourites(now)
    out = {**{b: {} for b in BUCKETS}, "by_char": {}, "fav_counts": fav_counts,
           "save_counts": ev["counts"].get("artist", {})}
    for bucket in BUCKETS:
        for src, hl in ((ev[bucket], HALF_LIFE_DAYS), (fav[bucket], FAV_HALF_LIFE_DAYS)):
            for k, e in src.items():
                out[bucket][k] = max(-CAP, min(CAP, out[bucket].get(k, 0.0) + _effective(e, bucket, now, hl)))
    for c in set(ev["by_char"]) | set(fav["by_char"]):
        merged = {}
        for src, hl in ((ev["by_char"].get(c, {}), HALF_LIFE_DAYS), (fav["by_char"].get(c, {}), FAV_HALF_LIFE_DAYS)):
            for a, e in src.items():
                merged[a] = max(-CAP, min(CAP, merged.get(a, 0.0) + _effective(e, "artist", now, hl)))
        out["by_char"][c] = merged
    out["empty"] = not any(out[b] for b in BUCKETS)
    return out


_PHRASE = {"outfit": "outfits like", "scene": "scenes like", "style": "this style:", "tag": "pictures you saved:"}


def boost(model: dict, post) -> tuple[float, str]:
    """(multiplier within 1 +- MAX_BOOST, reason). `post` is a sources.Post."""
    if not model or model.get("empty"):
        return 1.0, ""
    pd = {"artists": post.artists, "characters": post.characters, "copyrights": post.copyrights, "tags": post.tags}
    artists, chars, tags = _parts(pd)
    contrib = [(model["artist"].get(a, 0.0), "artist", a) for a in artists] + \
              [(model["character"].get(c, 0.0), "character", c) for c in chars]
    per_char = []
    for c in chars:       # an artist liked FOR this character counts extra here
        for a in artists:
            v = (model.get("by_char", {}).get(c) or {}).get(a, 0.0)
            if v:
                per_char.append((0.5 * v, "char_artist", f"{a}|{c}"))
    sums = {b: 0.0 for b in ("tag", "outfit", "scene", "style")}
    best_tag = {}
    for t in tags:
        b = _bucket_of(t)
        v = model[b].get(t, 0.0)
        sums[b] += v
        if v > best_tag.get(b, (0, ""))[0]:
            best_tag[b] = (v, t)
    clip = {"tag": 3.0, "outfit": 2.0, "scene": 2.0, "style": 2.0}
    sums = {b: max(-clip[b], min(clip[b], v)) for b, v in sums.items()}
    raw = sum(v for v, _, _ in contrib) + sum(v for v, _, _ in per_char) + sum(sums.values())
    mult = 1.0 + MAX_BOOST * math.tanh(raw / 6.0)
    why = ""
    if mult >= 1.04:
        v, bucket, name = max(contrib + per_char, default=(0, "", ""))
        top_other = max(sums, key=lambda b: sums[b])
        if bucket == "char_artist" and v > 0:
            a, c = name.split("|")
            why = f"You like {a}'s pictures of {c.replace('_', ' ')}"
        elif bucket == "artist" and v > 0:
            n = model["fav_counts"].get(name, 0)
            s = model["save_counts"].get(name, 0)
            why = (f"You saved {n} by {name}" if n else f"You downloaded {s} by {name}" if s
                   else f"You often look at {name}'s work")
        elif bucket == "character" and v > 0:
            why = f"You often save {name.replace('_', ' ')}"
        elif sums[top_other] > 0 and best_tag.get(top_other):
            why = f"You like {_PHRASE[top_other]} {best_tag[top_other][1].replace('_', ' ')}"
    elif mult <= 0.96:
        why = "Shown lower: you marked similar pictures 'show fewer'"
    return round(mult, 4), why
