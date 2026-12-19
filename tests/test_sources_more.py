"""Newer sources: parsing the documented response shapes, safety rules, keys, hosts, custom boards."""
import asyncio

import httpx
import pytest

from conftest import fixture, mock_client
from puppytrinity import config, images, search, sources, sources_more as sm

run = asyncio.run


def fetch(src, routes, tags=("hatsune_miku",), page=1, nsfw=False):
    async def go():
        async with mock_client(routes) as c:
            return await src.fetch(c, list(tags), page, nsfw)
    return run(go())


# ---- Philomena (Derpibooru / Furbooru)

def test_derpibooru_parses_ratings_people_and_skips_deleted():
    src = sm.Derpibooru({})
    src.popular = True
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json=fixture("derpibooru_search.json"))
    posts = fetch(src, {"derpibooru.org/api/v1/json/search/images": handler}, ["hatsune_miku", "safe"])
    assert seen["q"] == "hatsune miku, safe" and seen["sf"] == "score" and seen["sd"] == "desc"      # spaces, best-first
    assert [p.id for p in posts] == ["3001", "3002"]                                                   # deleted + file-less skipped
    a, b = posts
    assert a.rating == "g" and "safe" not in a.tags and "holding_cup" in a.tags and a.artists == ["someartist"]
    assert a.characters == ["test_pony"] and a.score == 210 and a.favs == 150 and a.ext == "png"
    assert a.post_url == "https://derpibooru.org/images/3001" and a.preview_url.endswith("thumb.png")
    assert b.rating == "e" and b.is_ai and a.md5 == ""
    assert a.grid_url.endswith("medium.png") and a.keys == []


def test_philomena_sfw_adds_safe_and_tag_limits():
    src = sm.Furbooru({})
    server, _ = search._plan(src, ["frieren"], nsfw=False, no_ai=False)
    assert "safe" in server and src.rating_tag(True) is None
    assert sm.Furbooru.site == "https://furbooru.org"


def test_philomena_error_body_is_a_source_error():
    with pytest.raises(sources.SourceError):
        fetch(sm.Derpibooru({}), {"derpibooru.org": (200, {"error": "invalid query"})})


# ---- Aibooru (Danbooru-compatible, via the shared family)

def test_danbooru_family_reused_for_another_site():
    posts = fetch(sm.Aibooru({"danbooru_login": "me", "danbooru_api_key": "k" * 12}),
                  {"aibooru.online/posts.json": (200, fixture("aibooru_posts.json"))}, ["frieren"])
    assert posts[0].source == "aibooru" and posts[0].post_url == "https://aibooru.online/posts/9001"
    assert posts[0].characters == ["frieren"]
    seen = {}
    fetch(sm.Aibooru({"danbooru_login": "me", "danbooru_api_key": "k" * 12}),
          {"aibooru.online": lambda r: (seen.update(dict(r.url.params)), httpx.Response(200, json=[]))[1]})
    assert "api_key" not in seen                       # Danbooru's key is never sent to another site
    assert not sm.Aibooru.labels_ai                     # all AI: 'No AI' shows nothing from it


# ---- general web images

def test_openverse_keeps_licence_and_creator_and_skips_mature():
    posts = fetch(sm.Openverse({}), {"api.openverse.org/v1/images": (200, fixture("openverse_images.json"))}, ["sakura"])
    assert [p.id for p in posts] == ["aaaa-1111", "cccc-3333"]
    a = posts[0]
    assert a.artists == ["Jane Artist"] and "license:by-4.0" in a.tags and a.copyrights[0].lower().startswith("by-4.0")
    assert a.preview_url == "https://api.openverse.org/v1/images/aaaa-1111/thumb/" and images.allowed_host(a.preview_url)
    assert a.post_url.startswith("https://commons.example.org") and sm.Openverse.sfw_only and sm.Openverse.general


def test_brave_needs_header_key_and_one_page():
    sent = {}

    def handler(request):
        sent.update(request.headers)
        sent["q"] = request.url.params["q"]
        sent["safe"] = request.url.params["safesearch"]
        return httpx.Response(200, json=fixture("brave_images.json"))
    posts = fetch(sm.Brave({"brave_api_key": "BSA-key-1234"}), {"api.search.brave.com": handler}, ["frieren"])
    assert sent["x-subscription-token"] == "BSA-key-1234" and sent["safe"] == "strict"
    assert len(posts) == 1 and posts[0].preview_url == "https://imgs.search.brave.com/abc/thumb1" and posts[0].width == 1800
    assert images.allowed_host(posts[0].preview_url)
    assert fetch(sm.Brave({"brave_api_key": "k" * 10}), {"api.search.brave.com": handler}, ["frieren"], page=2) == []
    assert search.NEEDS_KEY["brave"] == ("brave_api_key",)


def test_flickr_parses_photos_and_reports_bad_key():
    posts = fetch(sm.Flickr({"flickr_api_key": "k" * 12}), {"flickr.com/services/rest": (200, fixture("flickr_search.json"))}, ["sunset"])
    assert len(posts) == 1 and posts[0].file_url.endswith("5551_l.jpg") and posts[0].artists == ["photog"]
    assert posts[0].post_url == "https://www.flickr.com/photos/123@N01/5551" and images.allowed_host(posts[0].file_url)
    with pytest.raises(sources.SourceError) as e:
        fetch(sm.Flickr({"flickr_api_key": "bad"}), {"flickr.com/services/rest": (200, fixture("flickr_fail.json"))})
    assert "API key" in str(e.value)


# ---- social servers

def test_mastodon_hashtag_timeline_skips_sensitive_and_non_images_and_pages():
    src = sm.Mastodon({"mastodon_instance": "mastodon.example"})
    posts = fetch(src, {"mastodon.example/api/v1/timelines/tag/frieren": (200, fixture("mastodon_tag.json"))}, ["frieren"])
    assert [p.id for p in posts] == ["1130", "1128"]
    assert posts[0].score == 52 and posts[0].artists == ["Art Ist"] and posts[0].width == 2000
    assert "frieren" in posts[0].tags and posts[1].is_ai
    assert src._max[2] == "1127"                                            # next page continues from the last id
    seen = {}
    fetch(src, {"mastodon.example": lambda r: (seen.update(dict(r.url.params)), httpx.Response(200, json=[]))[1]},
          ["frieren"], page=2)
    assert seen["max_id"] == "1127"
    assert images.allowed_host("https://files.mastodon.example/media/1130.png")      # its own media host, registered


def test_mastodon_and_lemmy_refuse_private_or_odd_servers():
    for bad in ("127.0.0.1", "localhost", "192.168.1.5", "intranet.local", "http://10.0.0.1/", ""):
        with pytest.raises(sources.SourceError):
            fetch(sm.Mastodon({"mastodon_instance": bad}), {})
        with pytest.raises(sources.SourceError):
            fetch(sm.Lemmy({"lemmy_instance": bad}), {})
    assert not images.register_host("127.0.0.1") and not images.register_host("evil.local")
    assert not images.allowed_host("https://127.0.0.1/x.png") and not images.allowed_host("https://random.example.net/x.png")


def test_dynamic_hosts_are_rechecked_for_public_addresses(monkeypatch):
    images.register_host("lemmy.example")
    assert images.is_dynamic("https://lemmy.example/pictrs/a.png")
    called = []

    async def fake_public(url):
        called.append(url)
        return False                                       # the name now resolves to a private address
    monkeypatch.setattr(images, "is_public", fake_public)

    async def go():
        async with mock_client({}) as c:
            await images.safe_get(c, "https://lemmy.example/pictrs/a.png")
    with pytest.raises(images.Blocked):
        run(go())
    assert called


def test_lemmy_image_posts_only_and_skips_nsfw():
    src = sm.Lemmy({"lemmy_instance": "lemmy.example"})
    posts = fetch(src, {"lemmy.example/api/v3/search": (200, fixture("lemmy_search.json"))}, ["frieren"])
    assert [p.id for p in posts] == ["77"]
    assert posts[0].score == 321 and posts[0].artists == ["Drawer"] and posts[0].file_url.endswith("abc.png")


# ---- general sources are not mixed into anime character searches

def test_general_sources_skip_character_searches_unless_chosen():
    info = {"frieren": {"name": "frieren", "count": 9000, "category": "character"}}
    routes = {"api.openverse.org": (200, fixture("openverse_images.json"))}

    async def go(explicit):
        async with mock_client(routes) as c:
            s = await search.new_session(c, ["frieren"], info, False, False, {}, ["openverse"], explicit_sources=explicit)
            return s.states
    skipped = run(go(False))[0]
    assert skipped.done and "not used for character" in skipped.note
    used = run(go(True))[0]
    assert not used.done
    scene = {"scenery": {"name": "scenery", "count": 9000, "category": "general"}}

    async def go2():
        async with mock_client(routes) as c:
            return (await search.new_session(c, ["scenery"], scene, False, False, {}, ["openverse"])).states[0]
    assert not run(go2()).done                             # fine for non-character searches


def test_new_sources_are_registered_off_by_default_and_documented():
    for k in ("derpibooru", "furbooru", "aibooru", "openverse", "brave", "flickr", "mastodon", "lemmy"):
        assert k in sources.ALL and config.DEFAULTS["sources"][k] is False
        assert sources.ALL[k].beta and sources.ALL[k].docs.startswith("https://")
    assert len(sources.ALL) == 26
    assert "cubfur" not in " ".join(sources.ALL)           # deliberately not added


# ---- generic board factory

def test_custom_moebooru_board_reuses_the_family(monkeypatch):
    problems = sm.register_custom([{"key": "mybooru", "name": "My Booru", "family": "moebooru", "url": "https://boards.example.org"}])
    try:
        assert problems == [] and "mybooru" in sources.ALL and sm.custom_keys() == ["mybooru"]
        cls = sources.ALL["mybooru"]
        assert issubclass(cls, sources._Moebooru) and cls.site == "https://boards.example.org" and cls.translate_kind == "moebooru"
        row = {"id": 5, "md5": "m" * 32, "preview_url": "https://boards.example.org/p.jpg", "file_url": "https://boards.example.org/f.jpg",
               "tags": "frieren solo", "width": 1000, "height": 1500, "score": 12, "rating": "s", "created_at": 1700000000}
        posts = fetch(cls({}), {"boards.example.org/post.json": (200, [row])}, ["frieren"])
        assert posts[0].source == "mybooru" and posts[0].rating == "g" and posts[0].post_url.endswith("/post/show/5")
        assert images.allowed_host("https://boards.example.org/f.jpg")
    finally:
        sm.register_custom([])
    assert "mybooru" not in sources.ALL


def test_custom_board_validation():
    bad = [{"key": "a", "family": "unknown", "url": "https://x.example.org"},
           {"key": "b", "family": "moebooru", "url": "http://127.0.0.1:8080"},
           {"key": "danbooru", "family": "moebooru", "url": "https://x.example.org"},
           {"key": "", "family": "moebooru", "url": "https://x.example.org"},
           {"key": "c", "family": "gelbooru", "url": "https://192.168.0.2"}]
    problems = sm.register_custom(bad)
    assert len(problems) == 5 and sm.custom_keys() == []
    assert sources.ALL["danbooru"] is sources.Danbooru                 # a built-in can't be replaced
    ok = sm.register_custom([{"key": "g1", "family": "gelbooru", "url": "https://gel.example.org"},
                             {"key": "d1", "family": "danbooru", "url": "https://dan.example.org"}])
    try:
        assert ok == [] and issubclass(sources.ALL["g1"], sources._GelbooruLike) and issubclass(sources.ALL["d1"], sources.Danbooru)
    finally:
        sm.register_custom([])


def test_translate_for_philomena_board_checks_the_board_tag_list():
    from puppytrinity import translate
    translate._store_file._data.clear()
    translate._store_file._loaded = True

    def tags(request):
        q = request.url.params["q"]
        return httpx.Response(200, json={"tags": [{"name": q, "images": 12}] if q == "hatsune miku" else []})

    async def go():
        async with mock_client({"derpibooru.org/api/v1/json/search/tags": tags}) as c:
            return await translate.for_source(c, "derpibooru", ["hatsune_miku", "no_such_tag"], {})
    assert run(go()) == (["hatsune miku"], ["no_such_tag"])
