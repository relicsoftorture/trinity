"""Ranking benchmark: old ranker vs new ranker, and ablations, on tests/fixtures/rank_eval.json.

    python tests/bench_ranking.py             # table of all metrics, dev + held-out halves
    python tests/bench_ranking.py --ablate    # leave-one-signal-out
    python tests/bench_ranking.py --json      # machine-readable
    python tests/bench_ranking.py --sweep     # mean +- sd over 10 different samplings of the keyword site's distractors
    python tests/bench_ranking.py --close-diff  # which close-pool queries got a worse first hit, and why
    python tests/bench_ranking.py --tune      # one-at-a-time changes to the Best-match blend, both halves, every pool

The dataset is SYNTHETIC (see make_rank_eval.py): hidden ground truth -> graded labels (0-3), rankers
see noisy metadata only. Queries with an even index are the DEV half (the only half used while
building the ranker); odd ones are HELD-OUT and were not looked at while tuning.

Pools (what the search pipeline actually hands the ranker):
  exact   posts a tagged site would return for the rarest tag AND that carry every requested tag, plus the
          keyword-site posts (flagged with the tags they can't confirm): the first phase of a feed.
  close   returned posts that lack some requested tag: the "close matches" phase.
  stress  every candidate, including popular pictures of other characters: an adversarial worst case.
"""
import json
import math
import statistics
import sys
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import os, tempfile  # noqa: E401
os.environ.setdefault("PUPPYTRINITY_HOME", tempfile.mkdtemp(prefix="puppytrinity-bench-"))
os.environ.setdefault("PUPPYTRINITY_PROFILE", tempfile.mkdtemp(prefix="puppytrinity-bench-prof-"))

from puppytrinity import characters, ranking, search, sources  # noqa: E402

DATA = json.loads((Path(__file__).parent / "fixtures" / "rank_eval.json").read_text())
NOW = DATA["now"]
K = 10


def to_post(d: dict) -> sources.Post:
    p = sources.Post(source=d["source"], id=d["id"], post_url="", preview_url="p", sample_url="s", file_url="f",
                     md5=d["md5"], rating="g", tags=set(d["tags"]), artists=list(d["artists"]),
                     characters=list(d["characters"]), width=d["width"], height=d["height"], score=d["score"],
                     created_ts=d["created_ts"])
    p.label, p.kind, p.true_chars = d["label"], d["kind"], set(d["true_chars"])
    return p


SALT = 0     # which 35% of the keyword site's popular distractors get returned (deterministic; --salt N / --sweep)


def pools(q: dict):
    """-> {pool name: [Post]} with site_rank / flags set the way search.py sets them."""
    wanted = q["tags"]
    server = q["chars"][0] if q["chars"] else wanted[0]
    posts = [to_post(d) for d in q["posts"]]
    by_src: dict = {}
    for p in posts:
        by_src.setdefault(p.source, []).append(p)
    returned = []
    for src, ps in by_src.items():
        if src == "wallhaven":                                   # keyword site: searched by the character's name
            keep = [p for p in ps if p.kind in ("perfect", "char_only", "crowd", "lowq", "partial", "same_name")
                    or (p.kind.startswith("popular") and (zlib.crc32(f'{SALT}:{p.id}'.encode()) % 100) < 35)]
            for p in keep:
                p.tagged = False
                p.missing_tags = [t for t in wanted if t != server]
        else:
            keep = [p for p in ps if server in p.tags]
        keep.sort(key=lambda p: -p.score)                         # site returned best-first
        for i, p in enumerate(keep):
            p.site_rank, p.site_n = i, len(keep)
        returned += keep
    exact, close = [], []
    returned = [p for p in returned if not ranking.is_low_quality(p)]       # "hide low quality" is on by default
    for p in returned:
        (exact if (not p.tagged or all(t in p.tags for t in wanted)) else close).append(p)
    return {"exact": exact, "close": close, "stress": posts}


def ctx_for(q, mode="match"):
    return ranking.Context(query=q["tags"], cats=dict(zip(q["tags"], q["cats"])), char_query=list(q["chars"]),
                           mode=mode, preset=characters.for_query(q["tags"]), now=NOW)


def _focus(posts, q):
    for p in posts:
        p.focus = ranking.focus(p, q["chars"])


def _session(q):
    s = search.Session("x", q["tags"], False, False, set(), [], mode="match")
    s.char_query = q["chars"]
    return s


def rank(q, posts, which: str, pool: str, ablate=frozenset()):
    _focus(posts, q)
    s = _session(q)
    if which == "legacy":
        s.ctx = None
        key = ranking.quality_legacy
        if pool == "close":
            exp = {}
            key2 = lambda p: (-search._match_info(p, q["tags"], exp)[0], -ranking.quality_legacy(p))
            ordered = sorted(posts, key=key2)
        else:
            ordered = sorted(posts, key=key, reverse=True)
    else:
        ctx = ctx_for(q)
        s.ctx = ctx
        ranking.ABLATE = frozenset(ablate)
        try:
            for p in posts:
                ranking.prepare(p, ctx)
        finally:
            ranking.ABLATE = frozenset()
        if pool == "close":
            exp = {}
            ordered = sorted(posts, key=lambda p: (-search._match_info(p, q["tags"], exp)[0], -ranking.score(p, ctx)))
        else:
            ordered = sorted(posts, key=lambda p: ranking.score(p, ctx), reverse=True)
    return search._diversify(s, ordered) if s.ctx else _legacy_diversify(s, ordered)


def _legacy_diversify(s, ordered):
    s.ctx = ranking.Context(mode="match")
    try:
        return search._diversify(s, ordered)
    finally:
        s.ctx = None


# ------------------------------------------------------------------ metrics

def dcg(gains):
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains))


def metrics(q, ranked) -> dict | None:
    top = ranked[:K]
    labels_all = sorted((p.label for p in ranked), reverse=True)
    if not top or not labels_all or labels_all[0] == 0:
        return None
    ideal = dcg(labels_all[:K])
    m = {"ndcg": dcg([p.label for p in top]) / ideal if ideal else 0.0}
    m["mrr"] = next((1 / (i + 1) for i, p in enumerate(ranked) if p.label >= 2), 0.0)
    m["p10"] = sum(1 for p in top if p.label >= 2) / len(top)
    if q["chars"]:
        m["exact_char"] = sum(1 for p in top if set(q["chars"]) <= p.true_chars) / len(top)
    m["coverage"] = statistics.mean(sum(1 for t in q["tags"] if t in p.tags) / len(q["tags"]) for p in top)
    m["artist_div"] = len({p.artists[0] for p in top if p.artists}) / len(top)
    return m


def evaluate(which="legacy", ablate=frozenset(), half=None):
    out = {}
    lat = []
    per_source = {}
    for pool in ("exact", "close", "stress"):
        acc: dict = {}
        for i, q in enumerate(DATA["queries"]):
            if half == "dev" and i % 2:
                continue
            if half == "test" and i % 2 == 0:
                continue
            posts = pools(q)[pool]
            t0 = time.perf_counter()
            ranked = rank(q, posts, which, pool, ablate)
            lat.append((time.perf_counter() - t0) * 1000 / max(1, len(posts)) * 1000)
            m = metrics(q, ranked)
            if m:
                for k, v in m.items():
                    acc.setdefault(k, []).append(v)
            if pool == "exact":
                for p in ranked[:10]:
                    per_source[p.source] = per_source.get(p.source, 0) + 1
        out[pool] = {k: round(statistics.mean(v), 4) for k, v in acc.items()}
        out[pool]["n"] = len(acc.get("ndcg", []))
    out["latency_ms_per_1000_posts"] = round(statistics.mean(lat), 1)
    out["top30_by_source"] = dict(sorted(per_source.items()))
    return out


def mimi_only(which="legacy"):
    acc: dict = {}
    for q in DATA["queries"]:
        if "mimi_(typh)" not in q["chars"]:
            continue
        for pool in ("exact", "stress"):
            m = metrics(q, rank(q, pools(q)[pool], which, pool))
            if m:
                for k, v in m.items():
                    acc.setdefault(pool + "." + k, []).append(v)
    return {k: round(statistics.mean(v), 4) for k, v in acc.items()}


SIGNALS = ["relevance", "character", "coverage", "query", "popularity", "visual", "fresh", "reliability"]


def sweep(n: int = 10):
    """The pool a keyword site returns is a random-looking 35% of its popular distractors; how sensitive are
    the headline numbers to which 35% it was? (All 30 queries; old vs new.)"""
    global SALT
    rows = {}
    for salt in range(n):
        SALT = salt
        for which in ("legacy", "new"):
            r = evaluate(which)
            for pool in ("exact", "close", "stress"):
                for k in ("ndcg", "mrr", "p10", "exact_char"):
                    rows.setdefault((pool, k), {}).setdefault(which, []).append(r[pool][k])
    SALT = 0
    print(f"== sweep over {n} samplings, all 30 queries: mean (sd) ==")
    for (pool, k), d in rows.items():
        o, w = d["legacy"], d["new"]
        diffs = [b - a for a, b in zip(o, w)]
        print(f"  [{pool}] {k:10s} old {statistics.mean(o):.3f} ({statistics.pstdev(o):.3f})   new {statistics.mean(w):.3f} "
              f"({statistics.pstdev(w):.3f})   new-old {statistics.mean(diffs):+.3f} (sd {statistics.pstdev(diffs):.3f}, "
              f"new better in {sum(d_ > 0 for d_ in diffs)}/{n})")


def close_diff():
    """Which close-pool queries did the new ranker put its first relevant picture LOWER for, and why?"""
    def first_rel(r):
        return next((i for i, p in enumerate(r) if p.label >= 2), None)
    n = lost = 0
    for qi, q in enumerate(DATA["queries"]):
        if not pools(q)["close"]:
            continue
        old, new = rank(q, pools(q)["close"], "legacy", "close"), rank(q, pools(q)["close"], "new", "close")
        fo, fn = first_rel(old), first_rel(new)
        if fo is None or fn is None:
            continue
        n += 1
        if fo == fn:
            continue
        lost += (1 / (fo + 1) - 1 / (fn + 1))
        print(f"q{qi} {q['tags']}: first relevant picture old #{fo + 1}, new #{fn + 1}  (MRR {1 / (fo + 1):.2f} -> {1 / (fn + 1):.2f})")
        for p in new[:fn + 1]:
            sig = {k: round(v, 2) for k, v in p.sig.items() if k in ("relevance", "visual", "popularity", "reliability", "taste") and isinstance(v, (int, float))}
            print(f"     new: {p.source}:{p.id} label={p.label} kind={p.kind} score={ranking.score(p, ctx_for(q)):.4f} {sig}")
        for p in old[:fo + 1]:
            print(f"     old: {p.source}:{p.id} label={p.label} kind={p.kind}")
    print(f"{n} close-pool queries; total MRR lost {lost / n:.4f} (sum of rank changes / {n})")


# One-at-a-time changes to the Best-match blend. Used to ask "does any simple change help on BOTH halves and
# in every pool?" - not to pick the best number on the synthetic set.
TUNE = {
    "baseline": {},
    "popularity -0.1": {"w": {"popularity": -.10}}, "popularity +0.1": {"w": {"popularity": .10}},
    "visual -0.1": {"w": {"visual": -.10}}, "visual +0.1": {"w": {"visual": .10}},
    "reliability -0.06": {"w": {"reliability": -.06}}, "reliability +0.06": {"w": {"reliability": .06}},
    "taste 0": {"w": {"taste": -.15}},
    "relevance exp 1.0": {"exp": 1.0}, "relevance exp 2.0": {"exp": 2.0}, "relevance exp 3.0": {"exp": 3.0},
    "floor 0.30": {"floor": .30}, "floor 0.60": {"floor": .60},
}


def tune():
    base_modes = dict(ranking.MODES)
    rows = {}
    try:
        for name, ch in TUNE.items():
            exp, floor, w = base_modes["match"]
            w = {k: max(0.0, v + ch.get("w", {}).get(k, 0.0)) for k, v in w.items()}
            ranking.MODES["match"] = (ch.get("exp", exp), ch.get("floor", floor), w)
            rows[name] = {h: evaluate("new", half=h) for h in ("dev", "test", None)}
    finally:
        ranking.MODES.update(base_modes)
    print(f"{'change':20s} " + " ".join(f"{p}:{h:>5s}" for p in ("exact", "close", "stress") for h in ("dev", "held")) + "   all-NDCG exact/close/stress   MRR close")
    b = rows["baseline"]
    for name, r in rows.items():
        cells = []
        for pool in ("exact", "close", "stress"):
            for h in ("dev", "test"):
                cells.append(f"{r[h][pool]['ndcg'] - b[h][pool]['ndcg']:+.3f}")
        allv = "/".join(f"{r[None][p]['ndcg']:.3f}" for p in ("exact", "close", "stress"))
        print(f"{name:20s} " + " ".join(f"{c:>11s}" for c in cells) + f"   {allv}   {r[None]['close']['mrr']:.3f}")
    print("(cells: NDCG@10 change vs baseline, per pool and half)")


def main():
    global SALT
    if "--close-diff" in sys.argv:
        return close_diff()
    if "--tune" in sys.argv:
        return tune()
    if "--salt" in sys.argv:
        SALT = int(sys.argv[sys.argv.index("--salt") + 1])
    if "--sweep" in sys.argv:
        return sweep()
    as_json = "--json" in sys.argv
    res = {"legacy": {h: evaluate("legacy", half=h) for h in ("dev", "test", None)},
           "new": {h: evaluate("new", half=h) for h in ("dev", "test", None)}}
    res["mimi"] = {"legacy": mimi_only("legacy"), "new": mimi_only("new")}
    if "--ablate" in sys.argv:
        res["ablate"] = {s: evaluate("new", ablate={s}) for s in SIGNALS}
    if as_json:
        print(json.dumps(res, indent=1, default=str))
        return
    for label, half in (("DEV (even queries)", "dev"), ("HELD-OUT (odd queries)", "test"), ("ALL 30 queries", None)):
        print(f"\n== {label} ==")
        for pool in ("exact", "close", "stress"):
            a, b = res["legacy"][half][pool], res["new"][half][pool]
            keys = [k for k in a if k != "n"]
            print(f"  [{pool}] n={a['n']}")
            for k in keys:
                print(f"    {k:11s} old {a[k]:.3f}   new {b.get(k, float('nan')):.3f}   {b.get(k, 0) - a[k]:+.3f}")
        print(f"  latency: old {res['legacy'][half]['latency_ms_per_1000_posts']} ms/1000 posts, "
              f"new {res['new'][half]['latency_ms_per_1000_posts']} ms/1000 posts (includes prepare + sort + diversify)")
    print("\n== Mimi (Typh) queries only (11) ==")
    for k in sorted(res["mimi"]["legacy"]):
        print(f"    {k:18s} old {res['mimi']['legacy'][k]:.3f}   new {res['mimi']['new'][k]:.3f}")
    print("\n== top-10 posts per source (exact pool, all queries) ==")
    print("   old", res["legacy"][None]["top30_by_source"]); print("   new", res["new"][None]["top30_by_source"])
    if "ablate" in res:
        base = res["new"][None]
        print("\n== ablation: NDCG@10 when one signal is neutralised (all queries; full model in brackets) ==")
        for pool in ("exact", "close", "stress"):
            row = "   ".join(f"{s}:{res['ablate'][s][pool]['ndcg']:.3f}" for s in SIGNALS)
            print(f"  [{pool}] full={base[pool]['ndcg']:.3f}   {row}")


if __name__ == "__main__":
    main()
