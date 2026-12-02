"""Regression tests for bugs found in the 2026-12 test pass (one test per bug)."""
import asyncio
import threading
import time

import httpx
import pytest

from conftest import mock_client
from puppytrinity import cachefile, images, net, safety, search, sources, storage, tags, translate
import test_interpret as ti
from test_ranking_search import _db_posts, _info

run = asyncio.run


# 1. sexualised-minor terms: refused and filtered in SFW mode too
def test_sfw_refuses_and_filters_minor_fetish_terms():
    for q in ("loli", "frieren loli", "shotacon", "ロリ"):
        with pytest.raises(safety.Blocked):
            safety.check_query(q, False)
    for q in ("lolita fashion", "shotgun", "child", "hololive"):
        safety.check_query(q, False)                       # fine in SFW
    assert not safety.allowed({"loli", "smile"}, "g", False)
    assert safety.allowed({"smile"}, "g", False)
    assert "-loli" in safety.server_excludes(False)


# 2. cards held back for variety are never lost, and the feed isn't "done" while any are left
def test_carry_is_flushed_when_fallback_finishes_between_calls():
    async def go():
        async with mock_client({}) as c:
            s = await search.new_session(c, ["q"], {}, False, False, {}, [])
            fb = await search.new_session(c, ["q"], {}, False, False, {}, [], relaxed_core=["q"])
            held = sources.Post(source="danbooru", id="9", post_url="", preview_url="p", sample_url="s",
                                file_url="f", md5="m9", rating="g", tags={"q"}, width=1000, height=1000)
            fb.carry = [held]                        # held back, and the fallback is already done
            s.fallback, s.fallback_factory = fb, (lambda: None)
            s.close_started = True
            return await search.next_batch(c, s)
    r = run(go())
    assert [p["id"] for p in r["results"]] == ["9"] and r["done"]


# 3. close-match search failing to set up doesn't break the request
def test_fallback_setup_failure_is_contained():
    async def boom():
        raise RuntimeError("network down")
    async def go():
        async with mock_client({}) as c:
            s = await search.new_session(c, ["a", "b"], {}, False, False, {}, [])
            s.fallback_factory = boom
            return await search.next_batch(c, s)
    r = run(go())
    assert r["results"] == [] and r["done"]


# 4. one site's setup error stays with that site
def test_one_site_prepare_error_does_not_sink_search(monkeypatch):
    real = translate.for_source
    async def flaky(client, key, *a, **k):
        if key == "yandere":
            raise KeyError("weird response")
        return await real(client, key, *a, **k)
    monkeypatch.setattr(translate, "for_source", flaky)
    def db(req):
        return httpx.Response(200, json=_db_posts(3) if dict(req.url.params).get("page") == "1" else [])
    async def go():
        async with mock_client({"danbooru.donmai.us/posts.json": db}) as c:
            s = await search.new_session(c, ["hatsune_miku"], _info(hatsune_miku="character"), False, False, {},
                                         ["danbooru", "yandere"], dedupe=False, hide_low=False)
            return await search.next_batch(c, s)
    r = run(go())
    assert len(r["results"]) == 3 and any("Yande.re: couldn't prepare" in e for e in r["errors"])


# 5. gibberish can't trigger an unbounded number of lookups
def test_lookup_budget_bounds_requests():
    calls = []
    def counting(req):
        calls.append(str(req.url))
        return ti.fake_danbooru(req)
    async def go():
        async with mock_client({"danbooru.donmai.us": counting}) as c:
            return await tags.interpret(c, " ".join(f"qwz{i}x plorb{i}" for i in range(15)))
    for store in (tags._tagcache, tags._accache, translate._store_file):
        store._data.clear()
        store._loaded = True
    t = time.monotonic()
    r = run(go())
    assert len(calls) <= tags.LOOKUP_BUDGET + 2 and time.monotonic() - t < 5
    assert r["tags"] == [] and len(r["unmatched"]) > 4


# 6. many ambiguous characters don't explode the combination step
def test_many_ambiguous_characters_finish_fast():
    t = time.monotonic()
    r = ti.interp(", ".join(["asuka", "rei"] * 6))
    assert time.monotonic() - t < 5 and r["tags"]


# 7. "no" doesn't reach past a comma
def test_negation_stops_at_comma():
    r = ti.interp("no, frieren")
    assert ti.names(r) == ["frieren"] and r["exclude"] == []


# 8. a tag and its own exclusion: the tag wins
def test_tag_and_same_exclusion():
    r = ti.interp("frieren -frieren")
    assert ti.names(r) == ["frieren"] and r["exclude"] == []


# 9. alternatives are safety-filtered
def test_alternatives_are_safety_filtered(monkeypatch):
    monkeypatch.setitem(ti.TAGS, "fern_(loli_version)", (900, 4))
    r = ti.interp("frieren and fern")
    for t in r["tags"]:
        assert all("loli" not in a["name"] for a in t.get("alternatives", []))


# 10. a fully typed qualified name wins even with few posts ("mimi (typh" / "mimi typh")
def test_fully_typed_qualified_name(monkeypatch):
    monkeypatch.setitem(ti.TAGS, "mimi_(typh)", (20, 4))
    monkeypatch.setitem(ti.TAGS, "mimi_(princess_connect!)", (5000, 4))
    monkeypatch.setitem(ti.TAGS, "typh", (300, 1))
    assert ti.names(ti.interp("mimi typh")) == ["mimi_(typh)"]
    assert ti.names(ti.interp("mimi (typh")) == ["mimi_(typh)"]


# 11. punctuation isn't a tag; extra dashes still mean "leave out"
def test_punctuation_and_dashes():
    assert ti.names(ti.interp("!!! ...")) == []
    r = ti.interp("frieren --hat")
    assert ti.names(r) == ["frieren"] and [t["name"] for t in r["exclude"]] == ["hat"]


# 12. follows keep their exclusions
def test_follow_keeps_exclusions(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "FOLLOW_FILE", tmp_path / "follows.json")
    f = storage.add_follow(["frieren"], False, False, "", ["hat"])
    g = storage.add_follow(["frieren"], False, False, "", [])
    assert f["exclude"] == ["hat"] and f["label"] == "frieren -hat"
    assert len(storage.follows()) == 2 and g["exclude"] == []        # different searches


# 13. API: too many tags refused, null exclusions ignored
def test_api_limits():
    from fastapi.testclient import TestClient
    from puppytrinity import server
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        r = tc.post("/api/search", json={"tags": [f"t{i}" for i in range(13)]})
        assert r.status_code == 400 and "at most" in r.json()["detail"]
        r = tc.post("/api/search", json={"tags": ["frieren"], "exclude": [None, "", "-hat"], "sources": []})
        assert r.status_code == 200


# 14. the cache file can be saved from a timer thread while entries are added
def test_cache_store_thread_safe(tmp_path):
    st = cachefile.Store("thread_test")
    st.path = tmp_path / "t.json"
    errors = []
    def saver():
        try:
            for _ in range(200):
                st._dirty = True
                st.save()
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    th = threading.Thread(target=saver)
    th.start()
    for i in range(5000):
        st.put(f"k{i}", {"v": i})
    th.join()
    st.save()
    assert not errors and cachefile.json.loads(st.path.read_text())["k4999"][1] == {"v": 4999}


# 15/16. in-memory caches stay under their byte caps
def test_memory_caps(monkeypatch):
    monkeypatch.setattr(net, "CACHE_BYTES", 5_000_000)
    for i in range(20):
        net._remember(f"k{i}", (time.time(), 200, {}, b"x" * 1_000_000))
    assert net._cache_bytes <= 5_000_000 and len(net._cache) == 5
    monkeypatch.setattr(images, "_CACHE_BYTES", 3_000_000)
    images._cache.clear()
    images._cache_bytes = 0
    for i in range(10):
        images.cache_put(f"u{i}", b"y" * 1_000_000, "image/jpeg")
    assert images._cache_bytes <= 3_000_000 and len(images._cache) == 3


def test_follow_api_returns_exclusions(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from puppytrinity import server
    monkeypatch.setattr(storage, "FOLLOW_FILE", tmp_path / "follows.json")
    async def no_check(f):
        return f
    monkeypatch.setattr(server, "check_follow", no_check)
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        r = tc.post("/api/follows", json={"tags": ["frieren"], "exclude": ["hat"]})
        assert r.status_code == 200 and r.json()["exclude"] == ["hat"]
        assert tc.get("/api/follows").json()[0]["exclude"] == ["hat"]


# 17. redirects can't take the app somewhere it shouldn't fetch from
def test_redirects_checked_every_hop():
    def handler(req):
        if req.url.host == "cdn.donmai.us" and req.url.path == "/a.jpg":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:7871/api/settings"})
        if req.url.host == "cdn.donmai.us" and req.url.path == "/b.jpg":
            return httpx.Response(302, headers={"location": "https://files.yande.re/b.jpg"})
        if req.url.host == "files.yande.re":
            return httpx.Response(200, content=b"img", headers={"content-type": "image/jpeg"})
        return httpx.Response(200, text="SECRET")
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as c:
            with pytest.raises(images.Blocked):
                await images.safe_get(c, "https://cdn.donmai.us/a.jpg")
            ok = await images.safe_get(c, "https://cdn.donmai.us/b.jpg")     # allowed -> allowed: fine
            return ok.content
    assert run(go()) == b"img"


def test_find_source_refuses_local_addresses():
    from fastapi.testclient import TestClient
    from puppytrinity import server
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        for u in ("http://127.0.0.1:7871/api/settings", "http://192.168.1.1/", "http://169.254.169.254/x", "http://nas.local/a.jpg"):
            r = tc.post("/api/lens", data={"url": u})
            assert r.status_code == 400 and "public" in r.json()["detail"], u
        r = tc.get("/img", params={"u": "http://127.0.0.1:7871/api/settings"})
        assert r.status_code == 400


# 18. Rule34 (and other Gelbooru-style sites) answering with a message instead of posts:
#     reported as the site's message, never "AttributeError"
R34 = {"rule34_user_id": "12345", "rule34_api_key": "a" * 64}


def _r34(body, content_type="application/json"):
    net._cache.clear()                     # each call is a different (fake) answer to the same URL
    net._cache_bytes = 0
    async def go():
        async with mock_client({"api.rule34.xxx": lambda req: httpx.Response(
                200, content=body.encode() if isinstance(body, str) else body,
                headers={"content-type": content_type})}) as c:
            return await sources.Rule34(dict(R34)).fetch(c, ["hatsune_miku"], 1, True)
    return run(go())


@pytest.mark.parametrize("body,ctype", [
    ('"Missing authentication. Go to api.rule34.xxx for more information"', "application/json"),
    ("Missing authentication. Go to api.rule34.xxx for more information", "text/html"),
    ('<?xml version="1.0" encoding="UTF-8"?><error>Missing authentication. Go to api.rule34.xxx</error>', "text/xml"),
    ('{"success": false, "message": "Missing authentication"}', "application/json"),
])
def test_rule34_auth_error_is_explained(body, ctype):
    with pytest.raises(sources.SourceError) as e:
        _r34(body, ctype)
    assert "API key / user ID wasn't accepted" in str(e.value) and "Missing authentication" in str(e.value)


def test_rule34_other_site_message():
    with pytest.raises(sources.SourceError) as e:
        _r34('"Search error: too many tags"')
    assert "the site said: Search error" in str(e.value)


def test_rule34_valid_json_with_numbers_and_tag_lists():
    import json
    posts = [{"preview_url": "https://api-cdn.rule34.xxx/thumbnails/1/thumbnail_ab.jpg",
              "sample_url": "https://api-cdn.rule34.xxx/samples/1/sample_ab.jpg",
              "file_url": "https://api-cdn.rule34.xxx/images/1/ab.png", "directory": 1, "hash": "ab",
              "width": 1200, "height": "1600", "id": 777, "image": "ab.png", "change": 1700000000,
              "owner": "x", "parent_id": 0, "rating": "explicit", "sample": True, "score": 42,
              "tags": "tag_one tag_two", "source": None, "status": "active"},
             {"hash": "cd", "id": 778, "file_url": "https://api-cdn.rule34.xxx/images/1/cd.jpg",
              "preview_url": "https://api-cdn.rule34.xxx/thumbnails/1/thumbnail_cd.jpg",
              "tags": ["tag_a", "tag_b"], "width": "", "score": None, "rating": "e"},
             "not a post", {"id": 1}]
    out = _r34(json.dumps(posts))
    assert [p.id for p in out] == ["777", "778"]
    a, b = out
    assert a.tags == {"tag_one", "tag_two"} and a.height == 1600 and a.score == 42 and a.original_source == ""
    assert b.tags == {"tag_a", "tag_b"} and b.width == 0 and b.score == 0


def test_rule34_single_post_object_and_empty():
    import json
    one = {"post": {"hash": "ef", "id": 9, "file_url": "https://api-cdn.rule34.xxx/images/1/ef.jpg",
                    "preview_url": "https://api-cdn.rule34.xxx/thumbnails/1/thumbnail_ef.jpg", "tags": "x"}}
    assert [p.id for p in _r34(json.dumps(one))] == ["9"]
    assert _r34("") == [] and _r34("[]") == []


def test_moebooru_error_object():
    async def go():
        async with mock_client({"yande.re": (200, {"success": False, "reason": "too many tags"})}) as c:
            return await sources.Yandere({}).fetch(c, ["a", "b"], 1, False)
    with pytest.raises(sources.SourceError) as e:
        run(go())
    assert "too many tags" in str(e.value)


def test_unexpected_errors_are_detailed_and_logged(tmp_path, monkeypatch):
    from puppytrinity import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    async def broken(self, client, tags, page, nsfw):
        raise AttributeError("'str' object has no attribute 'get' url=https://x/?api_key=SECRET123&user_id=5")
    monkeypatch.setattr(sources.Rule34, "fetch", broken)
    async def go():
        async with mock_client({}) as c:
            s = await search.new_session(c, ["hatsune_miku"], {}, True, False, R34, ["rule34"], dedupe=False)
            return await search.next_batch(c, s)
    r = run(go())
    err = r["errors"][0]
    assert "AttributeError: 'str' object has no attribute 'get'" in err and "SECRET123" not in err
    log = (tmp_path / "errors.log").read_text()
    assert "Traceback" in log and "SECRET123" not in log and "api_key=***" in log


def test_settings_save_keeps_secrets_left_blank(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from puppytrinity import config, server
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    config.save({"deviantart_client_secret": "keepme", "rule34_api_key": "k" * 64, "tumblr_api_key": "t"})
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        r = tc.post("/api/settings", json={"deviantart_client_secret": "", "rule34_api_key": "", "tumblr_api_key": "",
                                           "blacklist": "x"})
        assert r.status_code == 200
    cur = config.load()
    assert cur["deviantart_client_secret"] == "keepme" and cur["rule34_api_key"] == "k" * 64 and cur["blacklist"] == "x"
