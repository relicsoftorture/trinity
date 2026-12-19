"""Ranking: one quality score per post, comparable across sites.

Raw scores mean very different things per site (a Safebooru score of 8 is as rare
as a Danbooru score of ~400), so each site's score is mapped onto its own measured
distribution: median -> 0.5, top 10% -> 0.8, top 1% -> 0.95. Then quality signals
adjust it (resolution, low-quality tags).

Two layers:
  quality()/trending()  the original single score (kept: it is the baseline benchmarks compare against,
                        and what code that has no search context still uses)
  prepare()/score()     the multi-signal ranker used by search sessions (see "Multi-signal ranking" below):
                        relevance (query, character, tag coverage) gates a quality blend (visual quality,
                        calibrated popularity, freshness, personal taste, source reliability); every
                        signal is kept on the post so a result can say why it ranked where it did.

Modes:
  match     (default, also "best") relevance first, then quality: "the picture I described"
  quality   best-looking / most appreciated among matches, all time
  trending  matches that are gaining votes now
  newest    newest first
  foryou    like "match", with your local taste weighing much more
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime

from . import characters, config, relevance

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
    "derpibooru": (30, 250, 1200),  # score, estimate
    "furbooru": (15, 100, 400),     # score, estimate
    "aibooru": (5, 25, 80),         # score, estimate
    "mastodon": (3, 30, 300),       # favourites + boosts, estimate
    "lemmy": (10, 120, 1200),       # post score, estimate
    "flickr": (2, 40, 400),         # views / 50, estimate
    "openverse": (1, 1, 2), "brave": (1, 1, 2),   # no popularity data at all: list position only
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


AGE_BUCKETS = (("new", 120), ("mid", 365 * 3), ("old", 10 ** 6))      # days
MIN_BUCKET_N = 60
# These tables were measured by sampling random posts (comment above). The rest are estimates.
CAL_MEASURED = {"danbooru", "konachan", "yandere", "sankaku", "safebooru"}


def age_bucket(created_ts: float, now: float | None = None) -> str | None:
    if not created_ts:
        return None
    days = ((now or time.time()) - created_ts) / 86400
    return next(name for name, limit in AGE_BUCKETS if days < limit)


def _cal(source: str, kind: str = "score", bucket: str | None = None):
    """The site's score distribution: measured for this age bucket (old posts have had longer to
    collect votes), else measured overall, else the built-in table."""
    got = _learned.get(source) or {}
    if kind == "score" and bucket:
        b = (got.get("age") or {}).get(bucket)
        if b and (b.get("n") or 0) >= MIN_BUCKET_N:
            return tuple(b["score"])
    if got.get(kind) and (got.get("n") or 0) >= 100:
        return tuple(got[kind])
    return (CALIBRATION if kind == "score" else FAV_CALIBRATION).get(source)


def cal_confidence(source: str, bucket: str | None = None) -> float:
    """0..1: how much to trust this site's score calibration. Measured with many samples = 1;
    the built-in measured tables = 0.7; estimates = 0.35 (their influence is shrunk, see popularity_c)."""
    got = _learned.get(source) or {}
    if bucket:
        b = (got.get("age") or {}).get(bucket)
        if b and (b.get("n") or 0) >= MIN_BUCKET_N:
            return min(1.0, 0.6 + (b["n"] / 400))
    if got.get("score") and (got.get("n") or 0) >= 100:
        return min(1.0, 0.5 + got["n"] / 600)
    return 0.7 if source in CAL_MEASURED else 0.35


# How much to trust each site's own ranking (curation + how meaningful its scores are).
SITE_TRUST = {
    "danbooru": 1.0, "yandere": 1.0, "konachan": 1.0, "pixiv": 0.97, "wallhaven": 0.97,
    "e621": 0.92, "gelbooru": 0.9, "sankaku": 0.9, "deviantart": 0.9, "rule34": 0.85,
    "zerochan": 0.85, "safebooru": 0.82, "tbib": 0.8, "xbooru": 0.8, "paheal": 0.8,
    "derpibooru": 0.8, "furbooru": 0.75, "aibooru": 0.7, "mastodon": 0.7, "lemmy": 0.65,
    "flickr": 0.55, "openverse": 0.5, "brave": 0.5,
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


def popularity(source: str, score: float, favs: float | None = None, bucket: str | None = None) -> float:
    """Site score -> 0..1 using that site's own distribution (log scale). Where the site also
    reports favourites, both count half: favourites can't be down-voted and are steadier."""
    base = _pct(_cal(source, "score", bucket) or (5, 50, 300), score)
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


def quality_legacy(post) -> float:
    """The original single score, 0..~1.05 (baseline for benchmarks).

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


quality = quality_legacy      # callers without a search context keep the original behaviour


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


def _buckets(pairs: list[tuple[float, float]], now: float) -> dict:
    """score quantiles per age bucket from (score, created_ts) samples."""
    out = {}
    for name, _ in AGE_BUCKETS:
        vals = [sc for sc, ts in pairs if age_bucket(ts, now) == name]
        if len(vals) >= MIN_BUCKET_N:
            out[name] = {"score": _q3(vals), "n": len(vals)}
    return out


async def calibrate(client, settings: dict, max_age_days: float = 30) -> dict:
    """Measure each site's score/favourite distribution from random posts (scores only; no
    images are fetched), overall and per age bucket. Runs in the background at most monthly;
    failures keep the old values. Every entry records its sample count `n`, which sets how far
    the ranker trusts it (cal_confidence)."""
    from . import sources as srcmod
    global _learned
    out = dict(_learned)
    now = time.time()
    for key, queries in _CAL_QUERIES.items():
        old = out.get(key) or {}
        if now - (old.get("at") or 0) < max_age_days * 86400:
            continue
        cls = srcmod.ALL.get(key)
        if not cls:
            continue
        src = cls(settings)
        scores, favs, pairs = [], [], []
        for q in queries:
            try:
                posts = await src.fetch(client, q, 1, True)
            except Exception:  # noqa: BLE001 - no key, blocked, offline: try next month
                posts = []
            scores += [p.score for p in posts]
            pairs += [(p.score, p.created_ts) for p in posts]
            favs += [p.favs for p in posts if p.favs is not None]
        if len(scores) >= 100:
            out[key] = {"score": _q3(scores), "n": len(scores), "at": now}
            ages = _buckets(pairs, now)
            if ages:
                out[key]["age"] = ages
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


# ======================================================================================
# Multi-signal ranking
# ======================================================================================

@dataclass
class Context:
    """What one search is about; built once per session (search.new_session)."""
    query: list = field(default_factory=list)       # requested tags
    cats: dict = field(default_factory=dict)        # tag -> category (character/copyright/artist/general)
    char_query: list = field(default_factory=list)  # requested characters
    expand: dict = field(default_factory=dict)      # tag -> more specific tags that satisfy it
    mode: str = "match"
    preset: object = None                           # characters.Preset when the search is about one
    now: float = field(default_factory=time.time)


# mode -> (relevance exponent, floor of the quality factor, quality weights)
# score = relevance**exp * (floor + (1-floor) * sum(w * signal))
MODES = {
    # The benchmark's ablation (tests/bench_ranking.py --ablate) showed image age ("fresh") lowers NDCG@10 in
    # match/quality/foryou, so it is not part of those blends: age matters in Trending (and Newest) only.
    "match":   (1.5, 0.45, {"visual": .33, "popularity": .40, "reliability": .12, "taste": .15}),
    "quality": (1.0, 0.25, {"visual": .35, "popularity": .45, "reliability": .15, "taste": .05}),
    "trending": (1.0, 0.25, {"trend": .50, "popularity": .10, "fresh": .15, "visual": .10, "reliability": .10, "taste": .05}),
    "foryou":  (1.2, 0.30, {"taste": .40, "popularity": .25, "visual": .25, "reliability": .10}),
}
MODE_ALIASES = {"best": "match", "popular": "match", "new": "newest"}
MODE_INFO = [
    {"key": "match", "label": "Best match", "hint": "What you described comes first (exact character, all tags), then the best looking and most appreciated."},
    {"key": "quality", "label": "Best quality", "hint": "The most appreciated, highest quality pictures among the matches, all time."},
    {"key": "trending", "label": "Trending", "hint": "Matches that are gaining votes now, newer pictures first."},
    {"key": "newest", "label": "Newest", "hint": "Strictly newest first."},
    {"key": "foryou", "label": "For you", "hint": "Like Best match, but weighs your favourites, saves and 'show fewer' much more (needs some history)."},
]


def normalize_mode(mode: str) -> str:
    mode = MODE_ALIASES.get(mode, mode)
    return mode if mode in MODES or mode == "newest" else "match"


def _visual(post) -> float:
    """Image quality from what the metadata shows: size, shape, quality tags."""
    w, h = post.width or 0, post.height or 0
    short = min(w, h)
    if not short:
        v = 0.5                                      # unknown size: neither good nor bad
    else:                                            # same breakpoints as the old penalties (450 / 500 / 800 px)
        v = (0.1 if short < 450 else _seg(short, 450, 800, 0.25, 0.6) if short < 800 else
             _seg(short, 800, 1200, 0.6, 0.82) if short < 1200 else _seg(short, 1200, 1800, 0.82, 1.0))
        if w * h and max(w, h) / max(1, short) > 4:
            v *= 0.8                                  # banner/strip shapes
    v *= _penalty(post.tags)
    for t, m in BONUS_TAGS.items():
        if t in post.tags:
            v *= m
    return min(1.0, v)


def _completeness(post) -> float:
    c = 0.0
    c += 0.35 if post.tags and post.tagged else 0.0
    c += 0.2 if post.width and post.height else 0.0
    c += 0.15 if post.created_ts else 0.0
    c += 0.2 if (post.score or post.rank_hint is not None or post.site_rank is not None) else 0.0
    c += 0.1 if post.artists else 0.0
    return c


def _reliability(post) -> float:
    return SITE_TRUST.get(post.source, 0.85) * (0.6 + 0.4 * _completeness(post))


def _popularity(post, now: float) -> float:
    """Calibrated popularity, pulled towards 'average' when the calibration is only an estimate,
    and when a site's list position can't be trusted (very few results so far)."""
    bucket = age_bucket(post.created_ts, now)
    if post.rank_hint is not None:
        g = post.rank_hint                           # sites without scores: position-based quality
        conf = 0.6
    else:
        g = popularity(post.source, post.score, getattr(post, "favs", None), bucket)
        conf = cal_confidence(post.source, bucket)
    if post.site_rank is not None:
        w = 0.65 * min(1.0, max(post.site_n, post.site_rank + 1) / 30.0)     # sparse list: position says little
        g = w * rank_strength(post.site_rank) + (1 - w) * g
        conf = max(conf, 0.5 + 0.5 * w)
    eff = 0.4 + 0.6 * conf
    return 0.5 + eff * (g - 0.5)


def _fresh(post, now: float) -> float:
    if not post.created_ts:
        return 0.4
    age = max(0.0, (now - post.created_ts) / 86400)
    return 0.2 + 0.8 * math.exp(-age / 900.0)


def _trend(post, now: float) -> float:
    if getattr(post, "trend_rank", None) is not None:
        return rank_strength(post.trend_rank)
    return popularity(post.source, velocity(post, now), None, age_bucket(post.created_ts, now))


def _taste(post) -> float:
    """personal taste 0..1 (0.5 = neutral) from the +-20% factor prefs.py computed."""
    return min(1.0, max(0.0, 0.5 + (getattr(post, "pref", 1.0) - 1.0) / 0.4 * 0.5))


ABLATE: frozenset = frozenset()     # benchmarks only: signals to neutralise (see tests/bench_ranking.py)


def prepare(post, ctx: Context) -> dict:
    """Compute every signal for a post once; later sorting only blends them."""
    now = ctx.now
    wanted = [t for t in ctx.query]
    if post.tagged:
        cov, wcov, missing = relevance.coverage(post.tags, wanted, ctx.expand, ctx.cats)
    else:
        cov = wcov = 0.55                             # keyword site: no tags to check, neither match nor miss
        missing = []
    conflict = post.tagged and any(relevance.same_name_conflict(c, set(post.characters) | post.tags)
                                   for c in ctx.char_query)
    rq = relevance.query_relevance(wcov, post.semantic, conflict)
    focus_v = getattr(post, "focus", 1.0)
    rc = relevance.character_relevance(post.tags, post.characters, ctx.char_query, focus_v, ctx.preset) \
        if post.tagged else (0.6 if ctx.char_query else None)
    if rc is None:
        rel = 0.55 * rq + 0.45 * cov
    else:
        wc = 0.40 * (ctx.preset.exact_weight if ctx.preset else 1.0)
        wq, wt = 0.35, 0.25
        rel = (wq * rq + wc * rc + wt * cov) / (wq + wc + wt)
        if ctx.preset is not None:
            rel *= 0.25 + 0.75 * rc                   # the preset character must really be there
    if post.missing_tags:
        rel *= 0.85                                    # came from a site that lacks one of the tags
    sig = {"relevance": rel, "query": rq, "character": rc if rc is not None else -1.0, "coverage": cov,
           "visual": _visual(post), "popularity": _popularity(post, now), "fresh": _fresh(post, now),
           "trend": _trend(post, now), "taste": _taste(post), "reliability": _reliability(post),
           "conflict": 1.0 if conflict else 0.0}
    if ABLATE:
        neutral = {"character": -1.0, "coverage": 1.0, "query": 1.0, "popularity": .5, "visual": .5,
                   "fresh": .5, "reliability": .5, "taste": .5, "trend": .5, "conflict": 0.0}
        for k in ABLATE:
            if k in neutral:
                sig[k] = neutral[k]
        if "relevance" in ABLATE:
            sig["relevance"] = 1.0
        elif ABLATE & {"character", "coverage", "query"}:
            rc_ = sig["character"] if sig["character"] >= 0 else None
            rq_ = sig["query"]
            if rc_ is None:
                sig["relevance"] = 0.55 * rq_ + 0.45 * sig["coverage"]
            else:
                wc_ = 0.40 * (ctx.preset.exact_weight if ctx.preset else 1.0)
                sig["relevance"] = (0.35 * rq_ + wc_ * rc_ + 0.25 * sig["coverage"]) / (0.35 + wc_ + 0.25)
    post.sig = sig
    post.sig["_missing"] = missing                     # (not numeric: stripped from the JSON)
    post.rank_why = explain(post, ctx)
    return sig


def score(post, ctx: Context | None = None, mode: str | None = None) -> float:
    """Final sort key (higher first) from the post's prepared signals."""
    mode = normalize_mode(mode or (ctx.mode if ctx else "match"))
    if mode == "newest":
        return post.created_ts
    sig = post.sig
    if not sig:
        return quality_legacy(post)                    # not prepared: original behaviour
    exp, floor, weights = MODES[mode]
    q = sum(w * sig.get(k, 0.5) for k, w in weights.items())
    total = (max(sig["relevance"], 0.0) ** exp) * (floor + (1 - floor) * q)
    total *= 1 + 0.03 * min(3, len(post.also_on))      # posted on several sites
    return round(total, 5)


def explain(post, ctx: Context) -> list[str]:
    """A few plain-language reasons for the post's position (strongest first)."""
    sig, why = post.sig, []
    chars = ctx.char_query
    if chars and sig["character"] >= 0.9:
        why.append("Exact character: " + ", ".join(c.replace("_", " ") for c in chars))
    elif chars and sig["character"] >= 0:
        why.append("Character not clearly shown" if sig["character"] < 0.5 else "Probably the character (partial)")
    if sig["conflict"]:
        why.append("Another character with the same name is tagged")
    if ctx.query:
        miss = sig.get("_missing") or []
        n = len(ctx.query)
        why.append(f"Matches {n - len(miss)} of {n} tags" + (f" (missing {', '.join(m.replace('_', ' ') for m in miss[:3])})" if miss else ""))
    if "solo" in post.tags and chars:
        why.append("Solo picture")
    elif chars and getattr(post, "focus", 1.0) < 0.9:
        why.append("One of many characters in the picture")
    short = min(post.width or 0, post.height or 0)
    if short >= 1800:
        why.append(f"High resolution ({post.width}×{post.height})")
    elif 0 < short < 600:
        why.append("Low resolution")
    pop = sig["popularity"]
    why.append("Very popular on " + post.source if pop > 0.8 else "Popular on " + post.source if pop > 0.62 else "")
    if getattr(post, "why", ""):
        why.append(post.why)
    if sig["reliability"] < 0.6:
        why.append("Source has limited metadata")
    return [w for w in why if w][:6]


def order(posts: list, ctx: Context, mode: str | None = None) -> list:
    """Prepare and sort posts (best first). Used by the benchmark and by anything outside a session."""
    for p in posts:
        prepare(p, ctx)
    return sorted(posts, key=lambda p: score(p, ctx, mode), reverse=True)


def key(mode: str, ctx: Context | None = None):
    """Sort key (higher first) for a ranking mode."""
    mode = normalize_mode(mode)
    if mode == "newest":
        return lambda p: p.created_ts
    if ctx is not None:
        return lambda p: score(p, ctx, mode)
    if mode == "trending":
        now = time.time()
        return lambda p: trending(p, now)
    return quality_legacy
