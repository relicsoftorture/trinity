"""Source parsers against fixtures (no real network)."""
import asyncio

import httpx

from conftest import fixture, mock_client
from puppytrinity import safety, sources

run = asyncio.run
S = {"deviantart_client_id": "id", "deviantart_client_secret": "sec", "tumblr_api_key": "k",
     "reddit_client_id": "rid", "bluesky_handle": "me.bsky.social", "bluesky_app_password": "pw"}


async def _fetch(cls, routes, tags=("hatsune miku",), popular=True, nsfw=False, page=1, settings=S):
    src = cls(dict(settings))
    src.popular = popular
    async with mock_client(routes) as c:
        return src, await src.fetch(c, list(tags), page, nsfw)


def test_danbooru_real_capture():
    _, posts = run(_fetch(sources.Danbooru, {"danbooru.donmai.us/posts.json": (200, fixture("danbooru_posts.json"))},
                          tags=["hatsune_miku", "rating:g", "order:score"]))
    assert len(posts) == 3
    p = posts[0]
    assert p.rating == "g" and "hatsune_miku" in p.tags and p.width > 0 and p.score > 0
    assert p.grid_url.startswith("https://") and p.created_ts > 1e9


def test_yandere_real_capture():
    _, posts = run(_fetch(sources.Yandere, {"yande.re/post.json": (200, fixture("yandere_posts.json"))},
                          tags=["hatsune_miku", "rating:s"]))
    assert len(posts) == 3 and all(p.rating == "g" for p in posts)    # Moebooru "s" = safe


def test_konachan_sfw_links_to_sfw_twin():
    data = fixture("yandere_posts.json")
    _, posts = run(_fetch(sources.Konachan, {"konachan.com/post.json": (200, data)}, tags=["x"], nsfw=False))
    assert posts[0].post_url.startswith("https://konachan.net/post/show/")
    _, posts = run(_fetch(sources.Konachan, {"konachan.com/post.json": (200, data)}, tags=["x"], nsfw=True))
    assert posts[0].post_url.startswith("https://konachan.com/")


def test_tbib_xml_fallback():
    _, posts = run(_fetch(sources.TBIB, {"tbib.org/index.php": (200, fixture("tbib_posts.xml"))}, tags=["hatsune_miku"]))
    assert [p.id for p in posts] == ["555", "556"]
    a, b = posts
    assert a.rating == "g"                                  # Gelbooru 0.2: "s" means safe
    assert a.file_url == "https://tbib.org/images/1234/abcd.jpg"   # protocol-relative fixed
    assert a.created_ts > 1.6e9 and "smile" in a.tags
    assert b.is_video and b.grid_url.endswith(".jpg")        # still image for the grid


def test_tbib_json_with_directory_only():
    _, posts = run(_fetch(sources.TBIB, {"tbib.org/index.php": (200, fixture("tbib_dirs.json"))}, tags=["x"]))
    p = posts[0]
    assert p.file_url == "https://tbib.org/images/77/f00d.png"
    assert p.preview_url == "https://tbib.org/thumbnails/77/thumbnail_f00d.jpg"
    assert p.sample_url == "https://tbib.org/samples/77/sample_f00d.jpg"


def test_tbib_rejects_entity_xml():
    bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><posts><post id="1" md5="m"/></posts>'
    src, err = sources.TBIB({}), None
    async def go():
        async with mock_client({"tbib.org": (200, bomb)}) as c:
            return await src.fetch(c, ["x"], 1, False)
    try:
        run(go())
    except sources.SourceError as e:
        err = str(e)
    assert err and "unexpected" in err


def test_wallhaven_sfw_anime_only():
    _, posts = run(_fetch(sources.Wallhaven, {"wallhaven.cc/api/v1/search": (200, fixture("wallhaven_search.json"))}))
    assert [p.id for p in posts] == ["85x3m1", "new2024"]   # sketchy + "people" dropped
    p = posts[0]
    assert p.score == 1840 and p.width == 3840 and p.grid_url.startswith("https://th.wallhaven.cc/orig/")
    assert p.file_url.startswith("https://w.wallhaven.cc/full/") and p.rating == "g"


def test_wallhaven_sends_sfw_params():
    seen = {}
    def handler(req):
        seen.update(dict(req.url.params))
        return httpx.Response(200, json={"data": []})
    run(_fetch(sources.Wallhaven, {"wallhaven.cc": handler}))
    assert seen["purity"] == "100" and seen["categories"] == "010" and seen["sorting"] == "favorites"


def test_deviantart_token_and_mature_filter():
    seen = {}
    def token(req):
        seen["token_body"] = req.content.decode()
        return httpx.Response(200, json={"access_token": "T", "expires_in": 3600})
    def browse(req):
        seen["auth"] = req.headers.get("authorization")
        seen["params"] = dict(req.url.params)
        return httpx.Response(200, json=fixture("deviantart_popular.json"))
    _, posts = run(_fetch(sources.DeviantArt, {"oauth2/token": token, "browse/popular": browse}))
    assert seen["auth"] == "Bearer T" and seen["params"]["mature_content"] == "false"
    assert "client_secret=sec" in seen["token_body"]
    assert [p.id for p in posts] == ["AAAA-1"]                # mature + text-only dropped
    assert posts[0].score == 2400 and posts[0].artists == ["artist1"]


def test_tumblr_photos_npf_and_filters():
    src, posts = run(_fetch(sources.Tumblr, {"api.tumblr.com/v2/tagged": (200, fixture("tumblr_tagged.json"))}))
    assert [p.id for p in posts] == ["700000000001", "700000000003"]   # cosplay + text-only dropped
    a, b = posts
    assert a.grid_url.endswith("s640x960/1.jpg") and a.width == 2048 and a.score == 5400
    assert "hatsune_miku" in a.tags and b.file_url.endswith("s2048x3072/3.png")
    assert src._before[2] == 1599980000                       # next page cursor


def test_reddit_listing():
    seen = {}
    def token(req):
        seen["basic"] = req.headers.get("authorization", "")
        return httpx.Response(200, json={"access_token": "R", "expires_in": 3600})
    def search(req):
        seen["path"] = req.url.path
        seen["params"] = dict(req.url.params)
        return httpx.Response(200, json=fixture("reddit_search.json"))
    src, posts = run(_fetch(sources.Reddit, {"access_token": token, "oauth.reddit.com": search}))
    assert seen["basic"].startswith("Basic ") and "/r/awwnime+" in seen["path"]
    assert seen["params"]["sort"] == "top" and seen["params"]["include_over_18"] == "off"
    ids = [p.id for p in posts]
    assert ids == ["abc1", "gal1", "ai1"]                     # NSFW post dropped
    a, g, ai = posts
    assert a.file_url == "https://i.redd.it/abc1.jpg" and a.grid_url.endswith("width=640&s=3")
    assert a.artists == ["artist_one"] and a.score == 4200
    assert g.sample_url.startswith("https://preview.redd.it/m1.png") and g.artists == ["drawer99"]
    assert ai.is_ai and not a.is_ai
    assert src._after[2] == "t3_next"


def test_bluesky_images_only_no_adult_no_cosplay():
    seen = {}
    def session(req):
        seen["login"] = req.content.decode()
        return httpx.Response(200, json={"accessJwt": "J", "did": "did:plc:me"})
    def search(req):
        seen["auth"] = req.headers.get("authorization")
        return httpx.Response(200, json=fixture("bluesky_search.json"))
    src, posts = run(_fetch(sources.Bluesky, {"createSession": session, "searchPosts": search}))
    assert '"identifier": "me.bsky.social"' in seen["login"] or '"identifier":"me.bsky.social"' in seen["login"]
    assert seen["auth"] == "Bearer J"
    assert [p.id for p in posts] == ["3kabc"]
    p = posts[0]
    assert p.post_url == "https://bsky.app/profile/artist.bsky.social/post/3kabc"
    assert p.score == 950 and p.width == 1600 and "fanart" in p.tags
    assert src._cursor[2] == "25"


def test_bad_key_is_reported():
    def token(req):
        return httpx.Response(401, json={"error": "invalid_client"})
    err = None
    try:
        run(_fetch(sources.DeviantArt, {"oauth2/token": token}))
    except sources.SourceError as e:
        err = str(e)
    assert err and "rejected" in err


def test_keyword_helper():
    assert sources.keyword("fern_(sousou_no_frieren)") == "fern"
    assert sources.keyword("hatsune_miku") == "hatsune miku"


def test_untagged_posts_never_in_nsfw():
    assert not safety.allowed(set(), "g", True)
    assert safety.allowed(set(), "g", False)
    assert not safety.allowed({"loli"}, "e", True)


def test_visual_prep_and_similarity():
    import pytest
    np = pytest.importorskip("numpy")
    import io as _io
    from PIL import Image
    from puppytrinity import visual
    buf = _io.BytesIO()
    Image.new("RGB", (640, 360), (200, 30, 30)).save(buf, "JPEG")
    x = visual._prep(buf.getvalue())
    assert x.shape == (3, 224, 224)
    a = np.array([1, 0, 0], np.float16)
    assert visual.similarity(a, a) == 1.0 and visual.similarity(a, np.array([0, 1, 0], np.float16)) == 0.0
