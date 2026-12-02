"""Ranking: one quality score per post, comparable across sites.

Raw scores mean very different things per site (a Safebooru score of 8 is as rare
as a Danbooru score of ~400), so each site's score is mapped onto its own measured
distribution: median -> 0.5, top 10% -> 0.8, top 1% -> 0.95. Then quality signals
adjust it (resolution, low-quality tags). Modes:
  best      highest quality first, all time
  trending  quality weighted towards recent posts
  newest    newest first
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime

from . import config

# (p50, p90, p99) of each site's score, measured 2026-12 by sampling random posts
# (Danbooru, Konachan, Yande.re, Sankaku, Safebooru). Others are estimates: marked.
CALIBRATION = {
    "danbooru": (15, 100, 350),
    "konachan": (70, 230, 650),
    "yandere": (37, 112, 250),
    "sankaku": (1, 40, 270),
    "safebooru": (0, 2, 8),
    "gelbooru": (2, 15, 60),        # estimate
    "rule34": (5, 50, 250),         # estimate
    "e621": (10, 80, 400),          # estimate
    "pixiv": (100, 1500, 10000),    # bookmarks, estimate
    "tbib": (0, 2, 10),             # estimate
    "xbooru": (0, 3, 15),           # estimate
    "wallhaven": (20, 150, 900),    # favourites, estimate
    "deviantart": (20, 300, 3000),  # favourites, estimate
    "sakugabooru": (5, 30, 120),    # estimate
    "tumblr": (20, 500, 10000),     # notes, estimate
    "reddit": (100, 1500, 10000),   # upvotes in the curated art subs, estimate
    "bluesky": (10, 200, 3000),     # likes, estimate
}

# Favourites ("saved by N people") where sites report them, sampled the same way (2026-12).
FAV_CALIBRATION = {
    "danbooru": (11, 51, 213),
    "sankaku": (1, 41, 451),
    "e621": (15, 120, 600),          # estimate
}

# Measured automatically in the background (calibrate()), monthly; overrides the tables above.
CAL_FILE = config.DATA_DIR / "_cache" / "calibration.json"
_learned: dict = {}
try:
    _learned = json.loads(CAL_FILE.read_text(encoding="utf-8"))
except Exception:  # noqa: BLE001 - not measured yet
    _learned = {}


def _cal(source: str, kind: str = "score"):
    got = (_learned.get(source) or {}).get(kind)
    if got and (_learned[source].get("n") or 0) >= 100:
        return tuple(got)
    return (CALIBRATION if kind == "score" else FAV_CALIBRATION).get(source)

# How much to trust each site's own ranking (curation + how meaningful its scores are).
SITE_TRUST = {
    "danbooru": 1.0, "yandere": 1.0, "konachan": 1.0, "pixiv": 0.97, "wallhaven": 0.97,
    "e621": 0.92, "gelbooru": 0.9, "sankaku": 0.9, "deviantart": 0.9, "rule34": 0.85,
    "zerochan": 0.85, "safebooru": 0.82, "tbib": 0.8, "xbooru": 0.8, "paheal": 0.8,
    "sakugabooru": 0.9, "reddit": 0.85, "tumblr": 0.8, "bluesky": 0.82,
}

PENALTY_TAGS = {
    "lowres": 0.5, "jpeg_artifacts": 0.7, "bad_anatomy": 0.8, "bad_hands": 0.85,
    "sketch": 0.75, "rough_sketch": 0.65, "comic": 0.7, "4koma": 0.65, "manga": 0.75,
    "screencap": 0.6, "anime_screencap": 0.6, "photo_(medium)": 0.6, "censored_by_editor": 0.8,
    "text_focus": 0.7, "translation_request": 0.9, "watermark": 0.85, "md5_mismatch": 0.95,
    # popular as jokes, not as art: votes on these measure the joke
    "meme": 0.7, "parody": 0.85, "shitpost": 0.6, "english_text": 0.85, "speech_bubble": 0.82,
    "translated": 0.9, "multiple_views": 0.92, "reference_sheet": 0.9, "progress_report": 0.8,
}


def _penalty(tags) -> float:
    m = 1.0
    for t, f in PENALTY_TAGS.items():
        if t in tags:
            m *= f
    if any(t.endswith("_(meme)") for t in tags) and "meme" not in tags:
        m *= 0.7
    return max(m, 0.25)
BONUS_TAGS = {"absurdres": 1.05, "highres": 1.02, "official_art": 1.03, "commission": 1.0}
LOW_QUALITY_TAGS = {"lowres", "jpeg_artifacts", "rough_sketch", "screencap", "anime_screencap",
                    "4koma", "comic", "text_focus"}


def _seg(x: float, x0: float, x1: float, y0: float, y1: float) -> float:
    if x1 <= x0:
        return y1
    return y0 + (y1 - y0) * min(1.0, max(0.0, (x - x0) / (x1 - x0)))


def popularity(source: str, score: float, favs: float | None = None) -> float:
    """Site score -> 0..1 using that site's own distribution (log scale). Where the site also
    reports favourites, both count half: favourites can't be down-voted and are steadier."""
    base = _pct(_cal(source) or (5, 50, 300), score)
    fc = _cal(source, "fav")
    if favs is not None and fc:
        return 0.5 * base + 0.5 * _pct(fc, favs)
    return base


def _pct(cal, score) -> float:
    p50, p90, p99 = cal
    s = math.log1p(max(0.0, score or 0))
    l50, l90, l99 = math.log1p(p50), math.log1p(p90), math.log1p(p99)
    if s <= l50:
        return _seg(s, 0, l50, 0.15, 0.5)
    if s <= l90:
        return _seg(s, l50, l90, 0.5, 0.8)
    if s <= l99:
        return _seg(s, l90, l99, 0.8, 0.95)
    return 0.95 + 0.05 * (1 - math.exp(-(s - l99)))


def rank_strength(rank) -> float:
    """Position in the site's own best-first list for THIS search: #1 -> 1.0, #40 -> 0.5."""
    return 1.0 / (1.0 + rank / 40.0)


def quality(post) -> float:
    """Overall quality 0..~1.05.

    Mostly the post's rank among that site's results for this same search (fair across
    sites: each site's best for your search competes with the others' best), blended with
    absolute popularity calibrated per site (so famous images still win), times site trust
    and quality signals. Raw cross-site score calibration alone was age- and site-biased:
    near-zero-score sites got inflated, recent posts on vote-heavy sites got buried."""
    g = post.rank_hint if getattr(post, "rank_hint", None) is not None else \
        popularity(post.source, post.score, getattr(post, "favs", None))
    if getattr(post, "site_rank", None) is not None:
        q = 0.65 * rank_strength(post.site_rank) + 0.35 * g
    else:
        q = g
    q *= SITE_TRUST.get(post.source, 0.85) * _penalty(post.tags)
    for t, m in BONUS_TAGS.items():
        if t in post.tags:
            q *= m
    short = min(post.width or 0, post.height or 0)
    if short and short < 500:
        q *= 0.6
    elif short and short < 800:
        q *= 0.85
    if post.missing_tags:          # from a site that didn't have every tag (partial match)
        q *= 0.6
    q *= 1 + 0.03 * min(3, len(post.also_on))        # posted on several sites
    q *= getattr(post, "focus", 1.0) * getattr(post, "pref", 1.0)
    return round(q, 4)


def is_low_quality(post) -> bool:
    short = min(post.width or 0, post.height or 0)
    return bool(post.tags & LOW_QUALITY_TAGS) or (0 < short < 450)


def created_ts(value) -> float:
    """Best-effort 'created' -> unix seconds (each site has its own format)."""
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return float(value.get("s") or 0)
    s = str(value).strip()
    if s.isdigit():
        return float(s)
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z", "%a %b %d %H:%M:%S %z %Y",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def velocity(post, now: float | None = None) -> float:
    """Votes per unit of age: 20 votes in a day beats 200 in a year."""
    now = now or time.time()
    age_days = max(0.0, (now - post.created_ts) / 86400) if post.created_ts else 365.0
    return ((post.score or 0) + 1) * (30 / (age_days + 3)) ** 0.7


def trending(post, now: float | None = None) -> float:
    """Rank by vote speed within the post's own site (set by the search), mixed fairly across
    sites. Absolute cross-site velocity over-rated sites whose scores are near zero."""
    if getattr(post, "trend_rank", None) is not None:
        g = rank_strength(post.trend_rank)
    elif getattr(post, "rank_hint", None) is not None:
        g = post.rank_hint
    else:
        g = popularity(post.source, velocity(post, now))
    q = g * SITE_TRUST.get(post.source, 0.85) * _penalty(post.tags)
    short = min(post.width or 0, post.height or 0)
    if short and short < 500:
        q *= 0.6
    if post.missing_tags:
        q *= 0.6
    q *= getattr(post, "focus", 1.0) * getattr(post, "pref", 1.0)
    return round(q, 4)


def focus(post, characters: list[str]) -> float:
    """How much the picture is about the character(s) you searched for: a solo shot beats a
    crowded group picture where they're one of nine."""
    if not characters:
        return 1.0
    n = len(post.characters)
    if not n:     # site without tag categories: count hints
        t = post.tags
        n = (1 if "solo" in t else 6 if t & {"6+girls", "6+boys", "everyone"} else
             5 if t & {"5girls", "5boys"} else 3 if t & {"3girls", "4girls", "3boys", "4boys", "multiple_girls",
                                                         "multiple_boys", "group"} else 0)
        if not n:
            return 1.0
    n = max(n, len(characters))                 # 2 searched characters together is the point
    extra = n - len(characters)
    return 1.0 if extra <= 0 else 0.95 if extra == 1 else 0.88 if extra <= 3 else 0.75


# Random samples per site for calibration: (tags, how). Danbooru times out on order:random
# over everything, so it samples inside a few mid-sized tags.
_CAL_QUERIES = {
    "danbooru": [["scenery", "order:random"], ["holding_cup", "order:random"], ["cat_ears", "order:random"]],
    "yandere": [["order:random"]], "konachan": [["order:random"]], "sakugabooru": [["order:random"]],
    "sankaku": [["scenery", "order:random"], ["cat_ears", "order:random"]],
    "safebooru": [["sort:random"]], "tbib": [["sort:random"]], "gelbooru": [["sort:random"]],
    "rule34": [["sort:random"]], "xbooru": [["sort:random"]], "e621": [["order:random"]],
}


def _q3(v: list[float]):
    v = sorted(v)
    pick = lambda p: v[min(len(v) - 1, int(p * len(v)))]
    return [pick(0.5), max(pick(0.9), pick(0.5) + 1), max(pick(0.99), pick(0.9) + 1)]


async def calibrate(client, settings: dict, max_age_days: float = 30) -> dict:
    """Measure each site's score/favourite distribution from random posts (scores only; no
    images are fetched). Runs in the background at most monthly; failures keep the old values."""
    from . import sources as srcmod
    global _learned
    out = dict(_learned)
    for key, queries in _CAL_QUERIES.items():
        old = out.get(key) or {}
        if time.time() - (old.get("at") or 0) < max_age_days * 86400:
            continue
        cls = srcmod.ALL.get(key)
        if not cls:
            continue
        src = cls(settings)
        scores, favs = [], []
        for q in queries:
            try:
                posts = await src.fetch(client, q, 1, True)
            except Exception:  # noqa: BLE001 - no key, blocked, offline: try next month
                posts = []
            scores += [p.score for p in posts]
            favs += [p.favs for p in posts if p.favs is not None]
        if len(scores) >= 100:
            out[key] = {"score": _q3(scores), "n": len(scores), "at": time.time()}
            if len(favs) >= 100:
                out[key]["fav"] = _q3(favs)
    if out != _learned:
        _learned = out
        try:
            CAL_FILE.parent.mkdir(parents=True, exist_ok=True)
            CAL_FILE.write_text(json.dumps(out, indent=1), encoding="utf-8")
        except OSError:
            pass
    return out


def key(mode: str):
    """Sort key (higher first) for a ranking mode."""
    if mode == "newest":
        return lambda p: p.created_ts
    if mode == "trending":
        now = time.time()
        return lambda p: trending(p, now)
    return quality
