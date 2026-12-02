"""Ranking, query planning and session behaviour."""
import asyncio
import time

import httpx

from conftest import fixture, mock_client
from puppytrinity import ranking, search, sources

run = asyncio.run


def _post(src="danbooru", score=10, tags=(), w=1500, h=2000, rank=None, created=None):
    p = sources.Post(source=src, id=str(score), post_url="", preview_url="p", sample_url="s", file_url="f",
                     md5=f"{src}{score}{rank}", rating="g", tags=set(tags), width=w, height=h, score=score,
                     created_ts=created or time.time() - 86400 * 30)
    p.site_rank = rank
    return p


def test_quality_prefers_site_rank_and_penalises():
    top, mid = _post(rank=0), _post(rank=40)
    assert ranking.quality(top) > ranking.quality(mid)
    meme = _post(rank=0, tags={"meme", "english_text"})
    assert ranking.quality(meme) < ranking.quality(top) * 0.7
    small = _post(rank=0, w=400, h=400)
    assert ranking.quality(small) < ranking.quality(top)


def test_partial_match_ranked_lower():
    a, b = _post(rank=0), _post(rank=0)
    b.missing_tags = ["holding_cup"]
    assert ranking.quality(b) < ranking.quality(a)


def test_danbooru_plan_uses_free_rating():
    src = sources.Danbooru({})
    src.popular = True
    server, local = search._plan(src, ["frieren", "smile"], nsfw=False, no_ai=False)
    assert server == ["frieren", "rating:g", "order:score"] and local == {"smile"}


def test_tbib_plan_sfw_excludes():
    src = sources.TBIB({})
    src.popular = True
    server, _ = search._plan(src, ["hatsune_miku"], nsfw=False, no_ai=False)
    assert "-rating:explicit -rating:questionable" in server and "sort:score:desc" in server


def _info(**cats):
    return {k: {"name": k, "count": 1000, "category": v} for k, v in cats.items()}


def test_keyword_sources_sfw_only_and_core_tag():
    info = _info(hatsune_miku="character", holding_cup="general")
    routes = {"wallhaven.cc": (200, fixture("wallhaven_search.json"))}
    async def go(nsfw):
        async with mock_client(routes) as c:
            return await search.new_session(c, ["hatsune_miku", "holding_cup"], info, nsfw, False, {},
                                             ["wallhaven"])
    s = run(go(False))
    st = s.states[0]
    assert st.server_tags == ["hatsune miku"] and st.missing == ["holding_cup"]
    assert run(go(True)).states == []                          # never in NSFW mode


def test_no_ai_keeps_only_pre_2022_from_unlabelled_sites():
    info = _info(hatsune_miku="character")
    routes = {"wallhaven.cc": (200, fixture("wallhaven_search.json"))}
    async def go(no_ai):
        async with mock_client(routes) as c:
            s = await search.new_session(c, ["hatsune_miku"], info, False, no_ai, {}, ["wallhaven"], dedupe=False)
            return s, await search.next_batch(c, s)
    s, r = run(go(True))
    assert [p["id"] for p in r["results"]] == ["85x3m1"] and "before 2022" in r["notes"][0]
    _, r = run(go(False))
    assert {p["id"] for p in r["results"]} == {"85x3m1", "new2024"}


def test_needs_key_reported_separately():
    async def go():
        async with mock_client({}) as c:
            s = await search.new_session(c, ["hatsune_miku"], _info(hatsune_miku="character"), False, False, {},
                                         ["tumblr", "reddit"])
            return await search.next_batch(c, s)
    r = run(go())
    assert r["needs_key"] == ["Tumblr", "Reddit"] and r["notes"] == []


def test_media_video_skips_image_only_sites_and_filters():
    routes = {"tbib.org": (200, fixture("tbib_posts.xml"))}
    async def go(media):
        async with mock_client(routes) as c:
            s = await search.new_session(c, ["hatsune_miku"], _info(hatsune_miku="character"), False, False, {},
                                         ["tbib", "wallhaven", "yandere"], media=media, dedupe=False, hide_low=False)
            return s, await search.next_batch(c, s)
    s, r = run(go("video"))
    assert [st.src.key for st in s.states] == ["tbib"]
    assert "animated" in " ".join(s.states[0].server_tags)
    s, r = run(go("images"))
    assert all(not p["is_video"] for p in r["results"])


def test_batches_strictly_ordered():
    async def go():
        async with mock_client({"danbooru.donmai.us/posts.json": (200, fixture("danbooru_posts.json")),
                                "yande.re/post.json": (200, fixture("yandere_posts.json")),
                                "yande.re/tag.json": (200, [{"name": "hatsune_miku", "count": 9}])}) as c:
            s = await search.new_session(c, ["hatsune_miku"], _info(hatsune_miku="character"), False, False, {},
                                         ["danbooru", "yandere"], dedupe=False, hide_low=False)
            return await search.next_batch(c, s)
    q = [p["quality"] for p in run(go())["results"]]
    assert q and all(q[i] <= q[i - 1] for i in range(1, len(q)))


# ------------------------------------------------------------------ S2: retrieval
def _db_posts(n, start=1, tags="hatsune_miku smile", rating="g", score0=500):
    return [{"id": start + i, "md5": f"m{start + i}", "rating": rating, "tag_string": tags, "score": score0 - i,
             "fav_count": 10, "image_width": 1500, "image_height": 2000, "file_ext": "jpg",
             "file_url": f"https://cdn.donmai.us/f{start + i}.jpg", "preview_file_url": f"https://cdn.donmai.us/p{start + i}.jpg",
             "created_at": "2025-01-01T00:00:00.000-05:00", "tag_string_artist": f"artist{i % 7}",
             "tag_string_character": "hatsune_miku", "tag_string_copyright": "vocaloid",
             "media_asset": {"variants": [{"type": "720x720", "url": f"https://cdn.donmai.us/s{start + i}.jpg"}]}}
            for i in range(n)]


def test_danbooru_two_lanes_for_multi_tag_best():
    seen_queries = []
    def db(req):
        q = dict(req.url.params).get("tags", "")
        seen_queries.append(q)
        return httpx.Response(200, json=_db_posts(5) if dict(req.url.params).get("page") == "1" else [])
    async def go():
        async with mock_client({"danbooru.donmai.us/posts.json": db}) as c:
            info = {"hatsune_miku": {"name": "hatsune_miku", "count": 150000, "category": "character"},
                    "smile": {"name": "smile", "count": 4000000, "category": "general"}}
            s = await search.new_session(c, ["hatsune_miku", "smile"], info, False, False, {}, ["danbooru"], dedupe=False)
            r = await search.next_batch(c, s)
            return s, r
    s, r = run(go())
    assert [st.lane for st in s.states] == ["", "all matches"]
    assert "hatsune_miku rating:g order:score" in seen_queries and "hatsune_miku smile rating:g" in seen_queries
    assert len(r["results"]) == 5                         # same posts from both lanes merged


def test_exclusions_server_side_and_local():
    seen = []
    def db(req):
        seen.append(dict(req.url.params).get("tags", ""))
        posts = _db_posts(3) + _db_posts(2, start=50, tags="hatsune_miku twintails")
        return httpx.Response(200, json=posts if dict(req.url.params).get("page") == "1" else [])
    async def go():
        async with mock_client({"danbooru.donmai.us/posts.json": db, "tbib.org": (200, "[]")}) as c:
            info = {"hatsune_miku": {"name": "hatsune_miku", "count": 150000, "category": "character"}}
            s = await search.new_session(c, ["hatsune_miku"], info, False, False, {}, ["danbooru", "tbib"],
                                         dedupe=False, exclude=["twintails"], hide_low=False)
            return await search.next_batch(c, s)
    r = run(go())
    assert all("twintails" not in p["tags"] for p in r["results"]) and len(r["results"]) == 3
    assert any("-twintails" in q for q in seen) is False     # Danbooru: no free slot, filtered locally


def test_slow_site_does_not_hold_up_the_batch(monkeypatch):
    monkeypatch.setattr(search, "FIRST_BUDGET", 1.2)
    async def slow(req):
        await asyncio.sleep(3)
        return httpx.Response(200, json=[])
    def fast(req):
        return httpx.Response(200, json=_db_posts(4) if dict(req.url.params).get("page") == "1" else [])
    async def go():
        async with mock_client({"danbooru.donmai.us/posts.json": fast, "yande.re": slow}) as c:
            info = {"hatsune_miku": {"name": "hatsune_miku", "count": 150000, "category": "character"}}
            s = await search.new_session(c, ["hatsune_miku"], {**info}, False, False, {}, ["danbooru"], dedupe=False)
            # add a slow site by hand (translation lookups would also be slow here)
            ys = sources.Yandere({})
            s.states.append(search.SourceState(ys, ["hatsune_miku"], set()))
            t = time.monotonic()
            r = await search.next_batch(c, s)
            return r, time.monotonic() - t
    r, took = run(go())
    assert took < 2.0 and len(r["results"]) == 4 and not r["done"]


def test_close_matches_continue_the_feed():
    def db(req):
        tags = dict(req.url.params).get("tags", "")
        page = dict(req.url.params).get("page")
        if page != "1":
            return httpx.Response(200, json=[])
        if "holding_cup" in tags:                            # exact: only 2 posts have both
            return httpx.Response(200, json=_db_posts(2, tags="hatsune_miku holding_cup"))
        return httpx.Response(200, json=_db_posts(2, tags="hatsune_miku holding_cup") + _db_posts(6, start=20, tags="hatsune_miku cup"))
    async def go():
        async with mock_client({"danbooru.donmai.us/posts.json": db}) as c:
            info = {"hatsune_miku": {"name": "hatsune_miku", "count": 150000, "category": "character"},
                    "holding_cup": {"name": "holding_cup", "count": 117000, "category": "general"}}
            q = ["hatsune_miku", "holding_cup"]
            s = await search.new_session(c, q, info, False, False, {}, ["danbooru"], dedupe=False, hide_low=False)
            async def make_close():
                return await search.new_session(c, q, info, False, False, {}, ["danbooru"], dedupe=False,
                                                hide_low=False, relaxed_core=["hatsune_miku"])
            s.fallback_factory = make_close
            return await search.next_batch(c, s)
    r = run(go())
    exact = [p for p in r["results"] if not p.get("close")]
    close = [p for p in r["results"] if p.get("close")]
    assert len(exact) == 2 and len(close) == 6 and r["close_new"] and r["close_core"] == ["hatsune_miku"]
    assert {p["id"] for p in exact}.isdisjoint({p["id"] for p in close})   # nothing repeated
    assert close[0]["match_score"] >= close[-1]["match_score"]


# ------------------------------------------------------------------ S3: ranking
def test_focus_solo_beats_crowd():
    solo, crowd = _post(rank=0), _post(rank=0)
    solo.characters, crowd.characters = ["frieren"], ["frieren", "fern", "stark", "himmel", "heiter", "eisen"]
    assert ranking.focus(solo, ["frieren"]) == 1.0 and ranking.focus(crowd, ["frieren"]) == 0.75
    duo = _post(rank=0)
    duo.characters = ["frieren", "fern"]
    assert ranking.focus(duo, ["frieren", "fern"]) == 1.0           # both searched: that's the point
    assert ranking.focus(crowd, []) == 1.0                          # no character searched: neutral


def test_favourites_blend_into_popularity():
    a = ranking.popularity("danbooru", 50, favs=None)
    b = ranking.popularity("danbooru", 50, favs=400)
    assert b > a


def test_diversity_caps_one_artist_and_merges_variants():
    s = search.Session("x", ["q"], False, False, set(), [search.SourceState(sources.Danbooru({}), [], set())])
    posts = []
    for i in range(8):
        p = _post(score=100 - i, rank=i)
        p.artists = ["same_artist"] if i < 5 else [f"other{i}"]
        posts.append(p)
    v1, v2 = _post(score=50, rank=20), _post(score=49, rank=21)
    v1.family = v2.family = "danbooru:777"
    v1.artists, v2.artists = ["v"], ["v"]
    out = search._diversify(s, sorted(posts + [v1, v2], key=ranking.quality, reverse=True))
    first20 = [p.artists[0] for p in out[:20]]
    assert first20.count("same_artist") == 2 and len(s.carry) == 3      # 3 held for the next batch
    assert v1 in out and v2 not in out and v1.also_on and v1.also_on[0]["similar"]
    s.states[0].done = True                                         # feed finished: held cards follow
    rest = search._diversify(s, [])
    assert [p.artists[0] for p in rest] == ["same_artist"] * 3


def test_taste_bounded_and_explained(monkeypatch, tmp_path):
    from puppytrinity import prefs, storage
    monkeypatch.setattr(prefs, "FILE", tmp_path / "prefs.json")
    monkeypatch.setattr(prefs, "_fav_cache", None)
    favs = [{"artists": ["wlop"], "characters": [], "copyrights": [], "tags": ["scenery"]}] * 12
    monkeypatch.setattr(storage, "favorites", lambda: favs)
    model = prefs.snapshot()
    p = _post(rank=0)
    p.artists = ["wlop"]
    mult, why = prefs.boost(model, p)
    assert 1.15 < mult <= 1.2 and why == "You saved 12 by wlop"
    q = _post(rank=0)
    q.artists = ["meh"]
    for _ in range(4):
        prefs.record("dislike", {"artists": ["meh"], "tags": []})
    mult2, why2 = prefs.boost(prefs.snapshot(), q)
    assert 0.8 <= mult2 < 0.96 and "show fewer" in why2
    prefs.reset()
    monkeypatch.setattr(storage, "favorites", lambda: [])
    monkeypatch.setattr(prefs, "_fav_cache", None)
    assert prefs.boost(prefs.snapshot(), q) == (1.0, "")


def test_calibration_learns_and_overrides(monkeypatch, tmp_path):
    monkeypatch.setattr(ranking, "CAL_FILE", tmp_path / "cal.json")
    monkeypatch.setattr(ranking, "_learned", {})
    monkeypatch.setattr(ranking, "_CAL_QUERIES", {"danbooru": [["scenery", "order:random"]]})
    posts = _db_posts(150)
    for i, p in enumerate(posts):
        p["score"], p["fav_count"] = i, i * 2
    async def go():
        async with mock_client({"danbooru.donmai.us/posts.json": (200, posts)}) as c:
            return await ranking.calibrate(c, {})
    out = run(go())
    assert out["danbooru"]["n"] == 150 and out["danbooru"]["score"][0] == 75
    assert ranking._cal("danbooru") == tuple(out["danbooru"]["score"])
    assert (tmp_path / "cal.json").exists()


def test_partial_site_matches_come_after_exact_ones():
    def db(req):
        return httpx.Response(200, json=_db_posts(3, tags="hatsune_miku smile") if dict(req.url.params).get("page") == "1" else [])
    async def go():
        yd = lambda req: httpx.Response(200, json=fixture("yandere_posts.json") if dict(req.url.params).get("page") == "1" else [])
        async with mock_client({"danbooru.donmai.us/posts.json": db, "yande.re/post.json": yd}) as c:
            info = {"hatsune_miku": {"name": "hatsune_miku", "count": 150000, "category": "character"},
                    "smile": {"name": "smile", "count": 4000000, "category": "general"}}
            s = await search.new_session(c, ["hatsune_miku", "smile"], info, False, False, {}, ["danbooru"],
                                         dedupe=False, hide_low=False, mode="newest")
            ys = sources.Yandere({})
            s.states.append(search.SourceState(ys, ["hatsune_miku"], set(), missing=["smile"]))
            first = await search.next_batch(c, s)
            return first
    r = run(go())
    kinds = [bool(p.get("close")) for p in r["results"]]
    assert kinds == sorted(kinds) and kinds.count(False) == 3 and kinds.count(True) == 3   # exact, then close
    assert all(p["missing"] == ["smile"] for p in r["results"] if p.get("close")) and r["close_new"]
