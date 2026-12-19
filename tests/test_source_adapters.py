"""Adapters for the newer sources: original vs thumbnail, URL security, licences, stable ids, hashtags,
pagination, rate limits, expired keys, malformed and missing images."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from conftest import mock_client
from puppytrinity import images, sources, sources_more as sm

run = asyncio.run
ROOT = Path(__file__).parent.parent


def fetch(src, routes, tags=("frieren",), page=1):
    async def go():
        async with mock_client(routes) as c:
            return await src.fetch(c, list(tags), page, False)
    return run(go())


def ov(**kw):
    r = {"id": "id-1", "title": "A drawing", "foreign_landing_url": "https://commons.wikimedia.org/wiki/File:A.jpg",
         "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/A.jpg", "creator": "Jane", "license": "by",
         "license_version": "4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/", "provider": "wikimedia",
         "filetype": "jpg", "tags": [{"name": "drawing"}], "mature": False, "width": 4000, "height": 3000,
         "thumbnail": "https://api.openverse.org/v1/images/id-1/thumb/"}
    r.update(kw)
    return r


def openverse(*results):
    return fetch(sm.Openverse({}), {"api.openverse.org/v1/images": (200, {"results": list(results)})})


# ---------------------------------------------------------------- Openverse: original vs thumbnail

def test_openverse_keeps_the_full_resolution_url_separate_from_the_thumbnail():
    a = openverse(ov())[0]
    assert a.file_url == "https://upload.wikimedia.org/wikipedia/commons/a/a1/A.jpg" and a.full_res
    assert a.preview_url == a.grid_url == a.sample_url == "https://api.openverse.org/v1/images/id-1/thumb/"
    assert a.file_url != a.preview_url and (a.width, a.height) == (4000, 3000)
    assert "creativecommons.org/licenses/by/4.0" in a.copyrights[0] and "license:by-4.0" in a.tags
    assert a.to_json()["full_res"] is True


@pytest.mark.parametrize("bad", [
    "https://upload.example.org/blossom.jpg",            # a host Trinity doesn't trust
    "http://upload.wikimedia.org/a.jpg",                 # not https
    "https://user:pw@upload.wikimedia.org/a.jpg",        # credentials in the URL
    "https://upload.wikimedia.org:8443/a.jpg",           # odd port
    "https://127.0.0.1/a.jpg", "https://localhost/a.jpg", "https://192.168.1.4/a.jpg", "https://nas.local/a.jpg",
    "file:///etc/passwd", "javascript:alert(1)", "", None, 12345,
    "https://upload.wikimedia.org.evil.example/a.jpg",   # look-alike host
])
def test_openverse_never_exposes_an_unsafe_original(bad):
    a = openverse(ov(url=bad))[0]
    assert a.file_url == "" and a.full_res is False       # preview only; the thumbnail is NOT passed off as the original
    assert a.preview_url.startswith("https://api.openverse.org/") and images.allowed_host(a.preview_url)
    assert a.to_json()["file_url"] == ""


def test_openverse_foreign_thumbnail_host_is_replaced_by_openverses_own():
    a = openverse(ov(thumbnail="https://evil.example/t.jpg"))[0]
    assert a.preview_url == "https://api.openverse.org/v1/images/id-1/thumb/"


def test_openverse_skips_mature_and_junk_entries():
    posts = openverse(ov(id="ok"), ov(id="m", mature=True), "junk", None, {"title": "no id"}, ov(id="ok2", tags=[None, "x"]))
    assert [p.id for p in posts] == ["ok", "ok2"]


# ---------------------------------------------------------------- Brave

def brave(*results, tag="frieren"):
    return fetch(sm.Brave({"brave_api_key": "BSA-key-1234"}), {"api.search.brave.com": (200, {"results": list(results)})},
                 tags=(tag,))


def bres(**kw):
    r = {"title": "Frieren fanart", "url": "https://blog.example.org/frieren", "source": "blog.example.org",
         "thumbnail": {"src": "https://imgs.search.brave.com/abc/thumb1", "width": 500, "height": 700},
         "properties": {"url": "https://i.imgur.com/frieren.jpg", "width": 1800, "height": 2400}}
    r.update(kw)
    return r


def test_brave_original_and_thumbnail_are_separate_and_dimensions_are_the_originals():
    a = brave(bres())[0]
    assert a.file_url == "https://i.imgur.com/frieren.jpg" and a.full_res
    assert a.preview_url == "https://imgs.search.brave.com/abc/thumb1" and (a.width, a.height) == (1800, 2400)
    assert a.post_url == "https://blog.example.org/frieren" and "license:unknown" in a.tags
    assert "licence not stated" in a.copyrights[0]


def test_brave_untrusted_original_is_not_fetchable_and_thumbnail_size_is_not_reported_as_original():
    a = brave(bres(properties={"url": "https://blog.example.org/img/f.jpg"}))[0]
    assert a.file_url == "" and a.full_res is False and a.original_source.endswith("f.jpg")
    assert (a.width, a.height) == (0, 0)                  # never the thumbnail's 500x700
    b = brave(bres(properties={}), tag="other")[0]
    assert (b.width, b.height) == (0, 0) and b.file_url == "" and b.original_source == "https://blog.example.org/frieren"


def test_brave_ids_are_stable_across_python_runs():
    code = ("import sys; sys.path.insert(0, 'tests'); from test_source_adapters import brave, bres; "
            "print(brave(bres())[0].id, brave(bres(url='https://other.example/x'), tag='b')[0].id)")
    outs = set()
    for seed in ("1", "2", "random"):
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                           env={**os.environ, "PYTHONHASHSEED": seed, "PUPPYTRINITY_HOME": os.environ.get("PUPPYTRINITY_HOME", "")})
        assert r.returncode == 0, r.stderr
        outs.add(r.stdout.strip().splitlines()[-1])
    assert len(outs) == 1                                  # same ids whatever the process hash seed
    a, b = outs.pop().split()
    assert a != b and len(a) == 16 and all(c in "0123456789abcdef" for c in a)


def test_brave_duplicates_foreign_thumbnails_and_junk_are_dropped():
    posts = brave(bres(), bres(), bres(url="https://other.example/2", properties={"url": "https://i.imgur.com/2.jpg"}),
                  bres(thumbnail={"src": "https://evil.example/t.jpg"}), bres(thumbnail="x"), "junk", None, {"thumbnail": {}})
    assert len(posts) == 2 and len({p.id for p in posts}) == 2


# ---------------------------------------------------------------- Mastodon hashtags

@pytest.mark.parametrize("tags,main,extra", [
    (["frieren"], "frieren", []),
    (["mimi_(typh)"], "mimityph", []),
    (["mimi typh"], "mimityph", []),
    (["anime girl with long blue hair holding a red umbrella in the rain"], "umbrella", ["holding", "long", "blue"]),
    ([], "", []), (["!!!"], "", []), (["the a of"], "", []),
])
def test_mastodon_hashtag_plan(tags, main, extra):
    got_main, got_extra = sm.hashtag_plan(tags)
    assert (got_main, got_extra) == (main, extra)
    assert " " not in got_main and len(got_main) <= 40


def test_mastodon_never_sends_a_whole_description_as_one_hashtag():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["any"] = request.url.params.get_list("any[]")
        return httpx.Response(200, json=[])
    desc = "anime girl with long blue hair holding a red umbrella in the rain"
    fetch(sm.Mastodon({"mastodon_instance": "mastodon.example"}), {"mastodon.example": handler}, [desc])
    tag = seen["path"].rsplit("/", 1)[1]
    assert tag == "umbrella" and len(tag) < 15 and seen["any"] == ["holding", "long", "blue"]


# ---------------------------------------------------------------- pagination, rate limits, auth, malformed

def test_flickr_requests_the_page_asked_for():
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json={"photos": {"photo": []}})
    fetch(sm.Flickr({"flickr_api_key": "k" * 12}), {"flickr.com": handler}, page=3)
    assert seen["page"] == "3"


def test_openverse_requests_the_page_asked_for():
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json={"results": []})
    fetch(sm.Openverse({}), {"openverse.org": handler}, page=4)
    assert seen["page"] == "4" and seen["mature"] == "false"


def test_lemmy_requests_the_page_asked_for():
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json={"posts": []})
    fetch(sm.Lemmy({"lemmy_instance": "lemmy.example"}), {"lemmy.example": handler}, page=2)
    assert seen["page"] == "2"


SOURCES = [("openverse", sm.Openverse, {}), ("brave", sm.Brave, {"brave_api_key": "BSA-key-1234"}),
           ("flickr", sm.Flickr, {"flickr_api_key": "k" * 12}),
           ("mastodon", sm.Mastodon, {"mastodon_instance": "mastodon.example"}),
           ("lemmy", sm.Lemmy, {"lemmy_instance": "lemmy.example"}),
           ("derpibooru", sm.Derpibooru, {}), ("furbooru", sm.Furbooru, {}), ("aibooru", sm.Aibooru, {})]
ANY = {"": lambda r: httpx.Response(200)}


@pytest.mark.parametrize("name,cls,cfg", SOURCES)
def test_rate_limit_is_a_clear_message_not_a_crash(name, cls, cfg):
    with pytest.raises(sources.SourceError, match="rate limited"):
        fetch(cls(cfg), {"": (429, "slow down")})


@pytest.mark.parametrize("name,cls,cfg", SOURCES)
def test_expired_or_rejected_key_points_to_settings(name, cls, cfg):
    for status in (401, 403):
        with pytest.raises(sources.SourceError, match="account/API key|Settings"):
            fetch(cls(cfg), {"": (status, "invalid token")})


@pytest.mark.parametrize("name,cls,cfg", SOURCES)
def test_server_errors_and_non_json_are_source_errors(name, cls, cfg):
    with pytest.raises(sources.SourceError):
        fetch(cls(cfg), {"": (500, "boom")})
    with pytest.raises(sources.SourceError):
        fetch(cls(cfg), {"": (200, "<html>not json</html>")})


@pytest.mark.parametrize("name,cls,cfg", SOURCES)
@pytest.mark.parametrize("body", [[], {}, {"results": None}, {"posts": None}, [None, 1, "x"], {"photos": None},
                                  {"images": [None, 3]}, {"results": "oops"}, {"photos": {"photo": [None]}}])
def test_malformed_but_valid_json_never_crashes(name, cls, cfg, body):
    try:
        out = fetch(cls(cfg), {"": (200, body)})
    except sources.SourceError:
        return                                             # a clear refusal is fine; an exception of another kind is not
    assert isinstance(out, list)


def test_auth_expiry_midway_is_reported_by_the_session_not_hidden():
    """A key that stops working after page 1 makes that source error out; other sources still answer."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(200, json={"results": [ov()]}) if calls["n"] == 1 else httpx.Response(401, text="expired")
    src = sm.Openverse({})
    assert len(fetch(src, {"openverse.org": handler}, page=1)) == 1
    with pytest.raises(sources.SourceError, match="API key"):
        fetch(src, {"openverse.org": handler}, page=2)
