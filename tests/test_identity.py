"""A search-result key may lend its tags/rating only to that post's OWN picture URLs."""
import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from puppytrinity import animate, config, routes_gif, server, sources, storage, vault as V
from puppytrinity.sources import Post


def png():
    b = io.BytesIO()
    Image.new("RGB", (40, 30), "red").save(b, "PNG")
    return b.getvalue()


def post(i, rating, tags, host="https://cdn.donmai.us"):
    return Post(source="danbooru", id=str(i), post_url=f"https://danbooru.donmai.us/posts/{i}", preview_url=f"{host}/p{i}.jpg",
                grid_url=f"{host}/g{i}.jpg", sample_url=f"{host}/s{i}.jpg", file_url=f"{host}/f{i}.png", md5=str(i),
                rating=rating, tags=set(tags))


SAFE = post(1, "g", {"1girl", "solo", "mimi_(typh)"})
RISKY = post(2, "e", {"1girl", "real_person", "nude"})


@pytest.fixture()
def api(tmp_path, monkeypatch):
    pdir = tmp_path / "profile"
    pdir.mkdir()
    (pdir / "settings.json").write_text("{}")
    monkeypatch.setattr(config, "PROFILE_DIR", pdir)
    monkeypatch.setattr(config, "SETTINGS_FILE", pdir / "settings.json")
    monkeypatch.setattr(config, "PROFILE_STATUS", {"source": "default", "state": "ok", "configured": str(pdir)})
    monkeypatch.setattr(config, "VAULT", V.Vault(pdir / "vault.json", backup_dirs=[pdir / "b"], kdf_override={"t": 1, "m_kib": 64, "p": 1}))
    monkeypatch.setattr(storage, "FAV_FILE", pdir / "favorites.json")
    monkeypatch.setattr(storage, "THUMB_DIR", pdir / "thumbs")
    (pdir / "thumbs").mkdir()
    for p in (SAFE, RISKY):
        p.to_json()                                          # what the feed does: remember what was shown
    async def dl(url, allow):
        return png()
    monkeypatch.setattr(routes_gif, "_download", dl)
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        yield tc


def ref(api, key, url):
    return api.post("/api/generate/refs/from-url", data={"key": key, "url": url})


def test_served_urls_are_bound_to_their_post():
    SAFE.to_json(), RISKY.to_json()
    assert sources.served_for_url("danbooru:1", SAFE.file_url) == ("g", frozenset(SAFE.tags))
    assert sources.served_for_url("danbooru:1", RISKY.file_url) is None                 # another post's picture
    assert sources.served_for_url("danbooru:1", "https://cdn.donmai.us/other.png") is None   # same host, unknown picture
    assert sources.served_for_url("danbooru:999", SAFE.file_url) is None


def test_reference_from_search_keeps_only_its_own_tags(api):
    r = ref(api, "danbooru:1", SAFE.sample_url)
    assert r.status_code == 200 and r.json()["origin"] == "search"
    assert r.json()["info"]["rating"] == "g" and "mimi_(typh)" in r.json()["info"]["tags"]
    risky = ref(api, "danbooru:2", RISKY.file_url).json()
    assert risky["info"]["rating"] == "e" and "real_person" in risky["info"]["tags"]    # its own, unflattered


@pytest.mark.parametrize("key,url", [
    ("danbooru:1", RISKY.file_url),                                  # mismatched ID: safe key, other post's picture
    ("danbooru:2", SAFE.file_url),                                   # the reverse
    ("danbooru:1", "https://cdn.donmai.us/unrelated.png"),           # approved host, not any shown picture
    ("danbooru:1", "https://cdn.donmai.us/f1.png?x=1"),              # near-miss URL
])
def test_reference_with_mismatched_key_and_url_is_refused(api, key, url):
    r = ref(api, key, url)
    assert r.status_code == 400 and "doesn't belong" in r.json()["detail"]
    assert library_refs(api) == []


def library_refs(api):
    return api.get("/api/generate/refs").json()["items"]


def test_unknown_key_is_just_an_untrusted_link(api):
    r = ref(api, "danbooru:12345", "https://example.com/x.png")
    assert r.status_code == 200 and r.json()["origin"] == "link" and r.json()["info"] == {}


def test_adult_mode_never_trusts_a_borrowed_identity(api):
    """The attack: claim a safe post's key for an arbitrary picture, then use it as an adult-mode reference."""
    bad = ref(api, "danbooru:1", "https://cdn.donmai.us/unrelated.png")
    assert bad.status_code == 400
    link = ref(api, "", "https://example.com/photo.png").json()
    assert link["origin"] == "link"


# ---- GIF maker uses the same rule

@pytest.fixture()
def gif(api, monkeypatch):
    seen = {}
    monkeypatch.setattr(animate, "installed", lambda: True)

    class J:
        def info(self):
            return {"ok": True}

    def open_image(data, nsfw, board, source):
        seen["board"], seen["source"] = board, source
        return J()
    monkeypatch.setattr(animate, "open_image", open_image)
    return api, seen


def test_gif_open_binds_key_to_url(gif):
    api, seen = gif
    assert api.post("/api/gif/open", data={"key": "danbooru:1", "url": SAFE.file_url}).status_code == 200
    assert seen["board"] == ("g", frozenset(SAFE.tags))
    for key, url in [("danbooru:1", RISKY.file_url), ("danbooru:1", "https://cdn.donmai.us/unrelated.png")]:
        seen.clear()
        r = api.post("/api/gif/open", data={"key": key, "url": url})
        assert r.status_code == 400 and "board" not in seen


def test_gif_open_unknown_key_gets_no_trust(gif):
    api, seen = gif
    assert api.post("/api/gif/open", data={"key": "danbooru:777", "url": "https://example.com/a.png"}).status_code == 200
    assert seen["board"] is None and seen["source"]["kind"] != "upload"


def test_gif_open_favourite_fallback_needs_its_own_url(gif):
    api, seen = gif
    fav = {"key": "gelbooru:5", "rating": "g", "tags": ["1girl"], "file_url": "https://img3.gelbooru.com/f5.png", "sample_url": ""}
    storage._write(storage.FAV_FILE, [fav])
    assert api.post("/api/gif/open", data={"key": "gelbooru:5", "url": fav["file_url"]}).status_code == 200
    assert seen["board"] == ("g", frozenset({"1girl"}))
    seen.clear()
    r = api.post("/api/gif/open", data={"key": "gelbooru:5", "url": "https://img3.gelbooru.com/other.png"})
    assert r.status_code == 400 and "board" not in seen


# ---- favourites can't smuggle better tags/ratings or foreign URLs

def test_favourite_uses_what_the_app_showed_not_what_the_request_claims(api):
    claim = {**RISKY.to_json(), "rating": "g", "tags": ["1girl"], "file_url": "https://cdn.donmai.us/evil.png"}
    r = api.post("/api/favorites", json={"post": claim})
    assert r.status_code == 200
    fav = next(f for f in storage.favorites() if f["key"] == "danbooru:2")
    assert fav["rating"] == "e" and "real_person" in fav["tags"] and fav["file_url"] == ""
    assert fav["sample_url"] == RISKY.sample_url


def test_no_derivatives_licence_cannot_be_a_generation_reference(api):
    nd = post(7, "g", {"1girl", "license:by-nc-nd-4.0"})
    nd.to_json()
    r = ref(api, "danbooru:7", nd.sample_url)
    assert r.status_code == 400 and "derivative" in r.json()["detail"]
    ok = post(8, "g", {"1girl", "license:by-4.0"})
    ok.to_json()
    assert ref(api, "danbooru:8", ok.sample_url).status_code == 200
