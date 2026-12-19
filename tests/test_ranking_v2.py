"""Multi-signal ranking: relevance gates quality, calibration confidence, taste, modes, explanations."""
import sys
import time
from pathlib import Path

import pytest

from puppytrinity import characters, prefs, ranking, relevance, sources

NOW = time.time()


def post(src="danbooru", score=50, tags=(), chars=(), w=2000, h=3000, rank=0, n=60, created=None, artist="a",
         **kw):
    p = sources.Post(source=src, id=f"{src}{score}{rank}{artist}", post_url="", preview_url="p", sample_url="s",
                     file_url="f", md5=f"{src}{score}{rank}{artist}{len(tags)}", rating="g", tags=set(tags) | set(chars),
                     characters=list(chars), artists=[artist], width=w, height=h, score=score,
                     created_ts=created or NOW - 86400 * 200)
    p.site_rank, p.site_n = rank, n
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def ctx(query, cats=None, chars=(), mode="match", expand=None):
    cats = cats or {t: ("character" if t in chars else "general") for t in query}
    return ranking.Context(query=list(query), cats=cats, char_query=list(chars), mode=mode, now=NOW,
                           expand=expand or {}, preset=characters.for_query(query))


def best(posts, c, mode=None):
    return ranking.order(posts, c, mode)[0]


# ---- relevance beats popularity

def test_exact_mimi_beats_much_more_popular_unrelated_picture():
    c = ctx(["mimi_(typh)", "holding_cup"], chars=["mimi_(typh)"])
    mimi = post(score=20, tags={"holding_cup", "solo"}, chars=["mimi_(typh)"], rank=30)
    famous_other = post(score=900, tags={"holding_cup", "solo"}, chars=["frieren"], rank=0)
    assert best([famous_other, mimi], c) is mimi


def test_same_first_name_different_character_is_not_mimi():
    c = ctx(["mimi_(typh)"], chars=["mimi_(typh)"])
    other = post(score=500, tags={"solo"}, chars=["mimi_(princess_connect!)"], rank=0)
    real = post(score=10, tags={"solo"}, chars=["mimi_(typh)"], rank=10)
    out = ranking.order([other, real], c)
    assert out[0] is real and other.sig["conflict"] == 1.0
    assert any("same name" in w for w in other.rank_why)


def test_solo_beats_crowd_for_a_character_search():
    c = ctx(["mimi_(typh)"], chars=["mimi_(typh)"])
    solo = post(score=30, tags={"solo"}, chars=["mimi_(typh)"], focus=1.0, rank=5)
    crowd = post(score=30, tags={"6+girls"}, chars=["mimi_(typh)"], focus=0.75, rank=5, artist="b")
    assert best([crowd, solo], c) is solo


def test_mimi_preset_weights_exact_character_more_than_a_normal_character():
    wrong = post(score=400, tags={"holding_cup"}, chars=["other"], rank=0)
    right = post(score=15, tags={"holding_cup"}, chars=["mimi_(typh)"], rank=20, artist="b")
    for q, ch in ((["mimi_(typh)", "holding_cup"], ["mimi_(typh)"]), (["frieren", "holding_cup"], ["frieren"])):
        c = ctx(q, chars=ch)
        for p in (wrong, right):
            ranking.prepare(p, c)
    # the preset shrinks relevance of a post that lacks the character further than a plain character search
    c_m, c_f = ctx(["mimi_(typh)", "holding_cup"], chars=["mimi_(typh)"]), ctx(["frieren", "holding_cup"], chars=["frieren"])
    ranking.prepare(wrong, c_m); r_m = wrong.sig["relevance"]
    ranking.prepare(wrong, c_f); r_f = wrong.sig["relevance"]
    assert r_m < r_f


def test_tag_coverage_missing_tag_costs_and_partial_word_counts_half():
    cov, wcov, missing = relevance.coverage({"cup"}, ["holding_cup", "smile"], {}, {})
    assert cov == 0.25 and missing == ["holding_cup", "smile"]
    cov, _, missing = relevance.coverage({"holding_cup", "smile"}, ["holding_cup", "smile"], {}, {})
    assert cov == 1.0 and missing == []
    cov, _, _ = relevance.coverage({"teacup"}, ["cup"], {"cup": {"teacup"}}, {})
    assert cov == 1.0                                         # a more specific tag satisfies the general one


def test_keyword_site_results_are_neutral_not_penalised_to_zero():
    c = ctx(["mimi_(typh)", "holding_cup"], chars=["mimi_(typh)"])
    kw = post(src="wallhaven", score=200, tags=(), rank=0, tagged=False, missing_tags=["holding_cup"])
    ranking.prepare(kw, c)
    assert 0.3 < kw.sig["relevance"] < 0.8


# ---- quality signals

def test_visual_quality_uses_size_shape_and_quality_tags():
    big, small = post(w=3000, h=4000), post(w=420, h=600, artist="b")
    assert ranking._visual(big) > 0.95 > ranking._visual(small) and ranking._visual(small) < 0.3
    assert ranking._visual(post(tags={"lowres"})) < ranking._visual(post())
    assert ranking._visual(post(w=4000, h=300)) < ranking._visual(post(w=2000, h=1500))     # strip shape


def test_estimated_calibration_is_trusted_less_than_measured(monkeypatch):
    monkeypatch.setattr(ranking, "_learned", {})
    assert ranking.cal_confidence("danbooru") == 0.7 > ranking.cal_confidence("tumblr") == 0.35
    monkeypatch.setattr(ranking, "_learned", {"tumblr": {"score": [20, 500, 10000], "n": 600, "at": 1}})
    assert ranking.cal_confidence("tumblr") == 1.0
    hi = post(src="tumblr", score=10000, rank=None, n=0)
    monkeypatch.setattr(ranking, "_learned", {})
    est = ranking._popularity(hi, NOW)
    monkeypatch.setattr(ranking, "_learned", {"tumblr": {"score": [20, 500, 10000], "n": 600, "at": 1}})
    meas = ranking._popularity(hi, NOW)
    assert meas > est > 0.5                                  # same score: an estimate is pulled towards 'average'


def test_age_bucket_calibration_applies_when_enough_samples(monkeypatch):
    monkeypatch.setitem(ranking._learned, "danbooru", {"score": [15, 100, 350], "n": 500, "at": 1,
                        "age": {"new": {"score": [2, 10, 40], "n": 120}, "old": {"score": [40, 200, 600], "n": 120}}})
    assert ranking.age_bucket(NOW - 86400 * 30, NOW) == "new" and ranking.age_bucket(NOW - 86400 * 4000, NOW) == "old"
    new_post = post(score=40, created=NOW - 86400 * 20, rank=None)
    old_post = post(score=40, created=NOW - 86400 * 4000, rank=None, artist="b")
    # 40 votes is outstanding for a fresh post, ordinary for an old one
    assert ranking._popularity(new_post, NOW) > ranking._popularity(old_post, NOW)
    monkeypatch.delitem(ranking._learned, "danbooru")


def test_sparse_site_lists_trust_rank_less():
    full = post(rank=0, n=60, score=5)
    sparse = post(rank=0, n=2, score=5, artist="b")
    assert ranking._popularity(full, NOW) != ranking._popularity(sparse, NOW)
    assert ranking._popularity(sparse, NOW) < ranking._popularity(full, NOW)


def test_missing_metadata_lowers_reliability():
    complete, bare = post(), post(w=0, h=0, tags=(), created=0, artist="")
    bare.artists, bare.created_ts, bare.score, bare.site_rank = [], 0.0, 0, None
    assert ranking._reliability(complete) > ranking._reliability(bare)


# ---- modes

def test_modes_newest_trending_quality_and_foryou():
    old_pop = post(score=900, created=NOW - 86400 * 2000, tags={"x"}, chars=["c"], rank=0)
    fresh = post(score=60, created=NOW - 86400 * 3, tags={"x"}, chars=["c"], rank=None, artist="b")
    fresh.trend_rank = 0
    old_pop.trend_rank = 5
    c = ctx(["x", "c"], chars=["c"])
    assert ranking.order([old_pop, fresh], c, "newest")[0] is fresh
    assert ranking.order([old_pop, fresh], c, "trending")[0] is fresh
    assert ranking.order([old_pop, fresh], c, "quality")[0] is old_pop
    liked = post(score=30, tags={"x"}, chars=["c"], rank=3, artist="liked")
    liked.pref = 1.2
    meh = post(score=40, tags={"x"}, chars=["c"], rank=3, artist="other")
    assert ranking.order([meh, liked], c, "foryou")[0] is liked
    assert ranking.normalize_mode("best") == "match" and ranking.normalize_mode("garbage") == "match"


def test_explanations_are_plain_language():
    c = ctx(["mimi_(typh)", "holding_cup"], chars=["mimi_(typh)"])
    p = post(score=300, tags={"holding_cup", "solo"}, chars=["mimi_(typh)"], rank=0)
    ranking.prepare(p, c)
    text = " | ".join(p.rank_why)
    assert "Exact character: mimi (typh)" in text and "Matches 2 of 2 tags" in text and "Solo" in text
    assert "High resolution" in text and len(p.rank_why) <= 6
    j = p.to_json()
    assert j["rank"]["signals"]["relevance"] > 0.8 and "_missing" not in j["rank"]["signals"]


def test_unprepared_posts_fall_back_to_the_original_score():
    p = post(rank=0)
    assert ranking.score(p, None, "match") == ranking.quality_legacy(p)


# ---- benchmark regression guard (synthetic data: see tests/make_rank_eval.py)

def test_new_ranker_is_not_worse_on_realistic_pools_and_much_better_on_the_stress_pool():
    sys.path.insert(0, str(Path(__file__).parent))
    import bench_ranking as B
    old, new = B.evaluate("legacy"), B.evaluate("new")
    assert new["stress"]["ndcg"] > old["stress"]["ndcg"] + 0.25
    assert new["stress"]["exact_char"] > old["stress"]["exact_char"] + 0.25
    for pool in ("exact", "close"):
        assert new[pool]["ndcg"] >= old[pool]["ndcg"] - 0.02, pool
    assert new["latency_ms_per_1000_posts"] < 100


# ---- taste

@pytest.fixture()
def taste(monkeypatch, tmp_path):
    from puppytrinity import storage
    monkeypatch.setattr(prefs, "FILE", tmp_path / "prefs.json")
    monkeypatch.setattr(prefs, "_fav_cache", None)
    monkeypatch.setattr(storage, "favorites", lambda: [])
    return prefs


def _pd(artist="wlop", chars=("mimi_(typh)",), tags=("scenery", "maid")):
    return {"artists": [artist], "characters": list(chars), "copyrights": [], "tags": list(tags)}


def _p(artist="wlop", chars=("mimi_(typh)",), tags=("scenery", "maid")):
    return post(artist=artist, chars=list(chars), tags=set(tags))


def test_one_click_barely_moves_results(taste):
    taste.record("like", _pd())
    mult, _ = taste.boost(taste.snapshot(), _p())
    assert 1.0 <= mult < 1.05                                 # one observation: a hint, not a verdict
    for _ in range(4):
        taste.record("like", _pd())
    assert taste.boost(taste.snapshot(), _p())[0] > mult


def test_short_dwell_is_ignored_and_long_dwell_counts(taste):
    taste.record("open", _pd(), dwell=1.0)
    assert taste.snapshot()["empty"]
    for _ in range(4):
        taste.record("open", _pd(), dwell=20.0)
    assert not taste.snapshot()["empty"]


def test_taste_fades_over_time(taste):
    for _ in range(6):
        taste.record("save", _pd())
    now = time.time()
    fresh = taste.snapshot(now)["artist"]["wlop"]
    later = taste.snapshot(now + 86400 * 360)["artist"]["wlop"]
    assert later < fresh * 0.3                                # two half-lives


def test_per_character_taste_and_reset(taste):
    for _ in range(5):
        taste.record("save", _pd(artist="solo_artist", chars=("mimi_(typh)",)))
    snap = taste.snapshot()
    on_mimi = taste.boost(snap, _p(artist="solo_artist", chars=("mimi_(typh)",), tags=()))
    on_other = taste.boost(snap, _p(artist="solo_artist", chars=("frieren",), tags=()))
    assert on_mimi[0] > on_other[0] > 1.0                     # the artist is liked everywhere, more for Mimi
    taste.reset("mimi_(typh)")
    after = taste.snapshot()
    assert "mimi_(typh)" not in after["by_char"] and "mimi_(typh)" not in after["character"]
    assert after["artist"].get("solo_artist", 0) > 0          # other taste kept
    taste.reset()
    assert taste.snapshot()["empty"]


def test_outfits_and_scenes_are_learned_and_explained(taste):
    for _ in range(6):
        taste.record("save", _pd(artist="x", chars=(), tags=("maid", "beach", "watercolor_(medium)")))
    mult, why = taste.boost(taste.snapshot(), _p(artist="y", chars=(), tags=("maid", "beach")))
    assert mult > 1.04 and why.startswith("You like")


def test_old_plain_number_format_still_loads(taste):
    taste.FILE.write_text('{"artist": {"wlop": 6.0}, "character": {}, "tag": {}, "counts": {"artist": {}}}')
    assert taste.snapshot()["artist"]["wlop"] > 0
