"""Builds tests/fixtures/rank_eval.json: a labeled ranking benchmark.

HONEST LABEL: this is a *synthetic* benchmark. There is no network here to collect real board
results, and no human graders. Instead each candidate has hidden ground truth (which characters and
tags the picture really contains, its quality tier) and the rankers only see a noisy *observation*
of it (tags go missing per source, popularity is drawn from per-source distributions). Relevance
labels (0-3) come from the hidden truth, never from the observation or from any score.

The hard negatives are the failure modes this ranker is meant to fix: a very popular picture of a
different character with the same descriptive tags, another character with the same first name,
crowded group pictures, low-resolution/sketch versions. ASSUMPTION: a hidden "appeal" (how much a person
would like the picture) correlates with site popularity at rho = 0.4; right-content pictures with low
appeal lose one grade. Popularity can only look useful as far as that assumption holds. Run `python tests/make_rank_eval.py` to
regenerate (deterministic).
"""
import json
import math
import random
from pathlib import Path

rng = random.Random(20261219)
NOW = 1766102400.0          # 2026-12-19, fixed so the file is reproducible

# per source: (tag completeness, score lognormal mu, sigma, has score, list sorted best-first, untagged)
SOURCES = {
    "danbooru": (0.95, 3.0, 1.4, True), "gelbooru": (0.88, 1.2, 1.3, True), "safebooru": (0.80, 0.4, 1.0, True),
    "yandere": (0.90, 3.5, 1.2, True), "konachan": (0.88, 4.0, 1.1, True), "e621": (0.9, 2.6, 1.4, True),
    "wallhaven": (0.0, 3.0, 1.5, True),
}
ARTISTS = [f"artist_{i}" for i in range(24)]
FILLER = ["1girl", "solo", "looking_at_viewer", "smile", "long_hair", "blush", "simple_background", "dress",
          "outdoors", "sky", "highres", "absurdres", "indoors", "sitting", "standing"]

CHAR_QUERIES = [
    # (text, requested tags, categories, characters, exclude, [other-character pool], hard-negative same-name)
    ("mimi (typh)", ["mimi_(typh)"], ["character"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) holding a cup", ["mimi_(typh)", "holding_cup"], ["character", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) smiling outdoors", ["mimi_(typh)", "smile", "outdoors"], ["character", "general", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) maid", ["mimi_(typh)", "maid"], ["character", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) sitting", ["mimi_(typh)", "sitting"], ["character", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) with a sword", ["mimi_(typh)", "sword"], ["character", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) at night", ["mimi_(typh)", "night"], ["character", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) in the rain", ["mimi_(typh)", "rain"], ["character", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) reading a book", ["mimi_(typh)", "reading", "book"], ["character", "general", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) holding umbrella", ["mimi_(typh)", "holding_umbrella"], ["character", "general"], "mimi_(typh)", ["mimi_(other_series)"]),
    ("mimi (typh) and frieren", ["mimi_(typh)", "frieren"], ["character", "character"], "mimi_(typh)+frieren", ["mimi_(other_series)"]),
    ("frieren holding a cup", ["frieren", "holding_cup"], ["character", "general"], "frieren", ["frieren_(parody)"]),
    ("frieren sitting under a tree", ["frieren", "sitting", "under_tree"], ["character", "general", "general"], "frieren", ["frieren_(parody)"]),
    ("rem (re:zero) smiling", ["rem_(re:zero)", "smile"], ["character", "general"], "rem_(re:zero)", ["rem_(death_note)"]),
    ("hatsune miku guitar stage", ["hatsune_miku", "guitar", "stage"], ["character", "general", "general"], "hatsune_miku", ["miku_(other)"]),
    ("fern eating", ["fern_(sousou_no_frieren)", "eating"], ["character", "general"], "fern_(sousou_no_frieren)", ["fern_(other)"]),
    ("zero two pink dress", ["zero_two_(darling_in_the_franxx)", "pink_dress"], ["character", "general"], "zero_two_(darling_in_the_franxx)", ["zero_two_(other)"]),
    ("makima", ["makima_(chainsaw_man)"], ["character"], "makima_(chainsaw_man)", ["makima_(other)"]),
    ("kafka (honkai star rail) umbrella", ["kafka_(honkai:_star_rail)", "holding_umbrella"], ["character", "general"], "kafka_(honkai:_star_rail)", ["kafka_(other)"]),
    ("furina (genshin)", ["furina_(genshin_impact)"], ["character"], "furina_(genshin_impact)", ["furina_(other)"]),
]
SCENE_QUERIES = [
    ("sunset over the ocean", ["sunset", "ocean", "scenery"]), ("cyberpunk city at night", ["cyberpunk", "city", "night"]),
    ("girl reading in a library", ["1girl", "reading", "library"]), ("dragon flying over mountains", ["dragon", "flying", "mountain"]),
    ("cozy room with rain outside", ["indoors", "rain", "window"]), ("elf with a sword", ["elf", "sword"]),
    ("cat girl maid", ["cat_girl", "maid"]), ("starry sky field", ["starry_sky", "field"]),
    ("snowy forest", ["snow", "forest"]), ("rooftop at sunset", ["rooftop", "sunset"]),
]


def observed_tags(true_tags, source, wanted):
    comp = SOURCES[source][0]
    if comp == 0:
        return []                                       # untagged keyword source
    out = []
    for t in true_tags:
        keep = comp if t in wanted else min(0.98, comp + 0.05)
        if t.endswith(")") and "_(" in t:
            keep = 0.97                                  # character tags are very reliable
        if rng.random() < keep:
            out.append(t)
    if rng.random() < 0.15:
        out.append(rng.choice(FILLER))
    return out


def make_post(qi, idx, kind, source, true_chars, true_tags, wanted, crowd=False, lowq=False, pop_boost=0.0,
              age_days=None, artist=None):
    comp, mu, sigma, _ = SOURCES[source]
    score = int(max(0, rng.lognormvariate(mu + pop_boost, sigma) - 1))
    short = rng.choice([420, 560, 700]) if lowq else rng.choice([900, 1200, 1600, 2000, 2800, 3600])
    ratio = rng.choice([0.67, 0.75, 1.0, 1.4])
    tags = observed_tags(set(true_tags) | set(true_chars), source, wanted)
    if crowd:
        tags += ["6+girls"] if rng.random() < 0.7 else ["multiple_girls", "3girls"]
    elif "solo" in true_tags and "solo" not in tags and comp and rng.random() < 0.7:
        tags.append("solo")
    if lowq:
        tags += [rng.choice(["lowres", "sketch", "jpeg_artifacts"])] if rng.random() < 0.6 else []
    chars_obs = [c for c in true_chars if comp and c in tags] if comp else []
    age = age_days if age_days is not None else rng.choice([20, 90, 300, 800, 1500, 2500, 4000])
    # hidden appeal: how much a person would like the picture, partly (rho ~ 0.4) predicted by how popular it
    # got on its site. Assumption, stated in the file docstring: popularity only helps as far as it predicts this.
    z = (math.log1p(score) - mu) / sigma
    appeal = 0.4 * z + math.sqrt(1 - 0.4 ** 2) * rng.gauss(0, 1)
    return {
        "appeal": round(appeal, 3), "source": source, "id": f"{qi}-{idx}", "kind": kind, "md5": f"{qi:02d}{idx:03d}", "tags": sorted(set(tags)),
        "characters": chars_obs, "artists": [artist or rng.choice(ARTISTS)], "width": int(short * ratio) if ratio < 1 else short,
        "height": short if ratio < 1 else int(short * ratio), "score": score, "created_ts": NOW - age * 86400,
        "true_chars": sorted(true_chars), "true_tags": sorted(true_tags), "crowd": crowd, "lowq": lowq,
    }


def label(post, want_chars, want_tags):
    """0..3 from hidden truth only."""
    tc, tt = set(post["true_chars"]), set(post["true_tags"])
    char_ok = all(c in tc for c in want_chars) if want_chars else True
    have = sum(1 for t in want_tags if t in tt or t in tc)
    frac = have / len(want_tags)
    if want_chars and not char_ok:
        g = 0
    elif frac >= 1.0:
        g = 3
    elif frac >= 0.5:
        g = 2
    else:
        g = 1 if char_ok else 0
    if post["crowd"] and g > 1:
        g -= 1                                          # one of nine characters: a weaker answer
    if g >= 2 and post["appeal"] < -0.6:
        g -= 1                                          # right content, but an unappealing picture
    if post["lowq"] and g > 0:
        g = max(0, g - 2) if g > 1 else 0               # sketches/lowres: not what was wanted
    return g


def build_char_query(qi, text, want_tags, cats, chars_key, same_names):
    want_chars = [t for t, c in zip(want_tags, cats) if c == "character"]
    descriptive = [t for t, c in zip(want_tags, cats) if c == "general"]
    others = [f"other_char_{i}" for i in range(8)]
    posts, idx = [], 0

    def add(n, kind, **kw):
        nonlocal idx
        for _ in range(n):
            src = rng.choice(list(SOURCES))
            tc = kw.get("chars", want_chars if kind in ("perfect", "crowd", "lowq", "char_only", "partial") else [])
            tt = list(kw.get("tags", descriptive))
            if kind == "char_only":
                tt = []
            if kind == "partial" and len(descriptive) > 1:
                tt = descriptive[: len(descriptive) // 2]
            if kind in ("perfect", "crowd", "lowq") and rng.random() < 0.75:
                tt.append("solo")
            tt += rng.sample(FILLER, 3)
            posts.append(make_post(qi, idx, kind, src, tc, tt, set(want_tags), crowd=kind == "crowd",
                                   lowq=kind == "lowq", pop_boost=kw.get("pop", 0.0)))
            idx += 1
    add(8, "perfect")
    add(7, "char_only")
    if len(descriptive) > 1:
        add(4, "partial")
    add(5, "crowd")
    add(3, "lowq")
    add(10, "popular_other", chars=[rng.choice(others)], tags=descriptive, pop=2.0)          # very popular, wrong character
    add(5, "same_name", chars=[same_names[0]], tags=descriptive, pop=1.0)                    # another character, same first name
    add(7, "noise", chars=[rng.choice(others)], tags=rng.sample(FILLER, 2), pop=0.8)
    add(4, "perfect_old_unpopular", pop=-1.5)
    rng.shuffle(posts)
    for p in posts:
        p["label"] = label(p, want_chars, want_tags)
    return {"q": text, "tags": want_tags, "cats": cats, "chars": want_chars, "posts": posts}


def build_scene_query(qi, text, want_tags):
    posts, idx = [], 0

    def add(n, kind, tags, pop=0.0, lowq=False):
        nonlocal idx
        for _ in range(n):
            src = rng.choice(list(SOURCES))
            posts.append(make_post(qi, idx, kind, src, [], list(tags) + rng.sample(FILLER, 3), set(want_tags),
                                   lowq=lowq, pop_boost=pop))
            idx += 1
    add(10, "perfect", want_tags)
    add(10, "partial", want_tags[: max(1, len(want_tags) - 1)])
    add(5, "lowq", want_tags, lowq=True)
    add(10, "popular_unrelated", rng.sample(FILLER, 3), pop=2.2)
    add(12, "noise", rng.sample(FILLER, 2), pop=0.5)
    add(4, "popular_partial", want_tags[:1], pop=1.8)
    rng.shuffle(posts)
    for p in posts:
        p["label"] = label(p, [], want_tags)
    return {"q": text, "tags": want_tags, "cats": ["general"] * len(want_tags), "chars": [], "posts": posts}


def main():
    queries = []
    for i, (text, tags, cats, ck, same) in enumerate(CHAR_QUERIES):
        queries.append(build_char_query(i, text, tags, cats, ck, same))
    for j, (text, tags) in enumerate(SCENE_QUERIES):
        queries.append(build_scene_query(len(CHAR_QUERIES) + j, text, tags))
    out = Path(__file__).parent / "fixtures" / "rank_eval.json"
    out.write_text(json.dumps({
        "_about": "SYNTHETIC ranking benchmark (see make_rank_eval.py): hidden truth -> labels; rankers see noisy tags.",
        "now": NOW, "queries": queries}, indent=0), encoding="utf-8")
    n = sum(len(q["posts"]) for q in queries)
    print(f"wrote {out} ({len(queries)} queries, {n} candidates)")


if __name__ == "__main__":
    main()
