"""Description -> tags resolver, against a small fake Danbooru (no network)."""
import asyncio
import json
import re
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from conftest import mock_client
from puppytrinity import tags, translate

run = asyncio.run

# name: (post_count, category)  0 general, 1 artist, 3 copyright, 4 character
TAGS = {
    "frieren": (16761, 4), "fern": (1187, 0), "fern_(sousou_no_frieren)": (10039, 4), "sousou_no_frieren": (28059, 3),
    "eating": (119888, 0), "holding_hands": (152151, 0), "1girl": (8737785, 0), "long_hair": (6465038, 0),
    "grey_hair": (1073788, 0), "red_eyes": (1843443, 0), "rain": (50543, 0), "hatsune_miku": (150386, 4),
    "twintails": (1277881, 0), "hat": (1762587, 0), "souryuu_asuka_langley": (17859, 4), "ayanami_rei": (10723, 4),
    "rei_(pokemon)": (9000, 4), "neon_genesis_evangelion": (60000, 3), "pokemon": (500000, 3),
    "rem_(re:zero)": (10487, 4), "re:zero_kara_hajimeru_isekai_seikatsu": (40000, 3), "smile": (4342197, 0),
    "remilia_scarlet": (63980, 4), "greyscale": (720151, 0), "short_hair": (3245670, 0), "black_hair": (2292365, 0),
    "nezuko": (258, 1), "kamado_nezuko": (3429, 4), "rinny_(loli_version)": (900, 4), "city": (36349, 0),
    "night": (178464, 0), "rainy_(mechanical_buddy_universe)": (700, 4), "kitagawa": (300, 1), "kitagawa_marin": (6680, 4),
    "cosplay": (196134, 0), "kitagawa_marin_(cosplay)": (86, 0), "no_humans": (300000, 0), "scenery": (77113, 0),
}
ALIASES = {"silver_hair": "grey_hair", "smiling": "smile", "black_and_white": "greyscale", "re_zero": "re:zero_kara_hajimeru_isekai_seikatsu"}
SERIES = {"frieren": "sousou_no_frieren", "fern_(sousou_no_frieren)": "sousou_no_frieren",
          "souryuu_asuka_langley": "neon_genesis_evangelion", "ayanami_rei": "neon_genesis_evangelion",
          "rei_(pokemon)": "pokemon", "rem_(re:zero)": "re:zero_kara_hajimeru_isekai_seikatsu",
          "kamado_nezuko": "kimetsu_no_yaiba", "kitagawa_marin": "sono_bisque_doll_wa_koi_wo_suru"}


def _t(name):
    c, cat = TAGS[name]
    return {"name": name, "post_count": c, "category": cat}


def fake_danbooru(request: httpx.Request) -> httpx.Response:
    u = urlparse(str(request.url))
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if u.path == "/tags.json":
        if "search[name_comma]" in q:
            return httpx.Response(200, json=[_t(n) for n in q["search[name_comma]"].split(",") if n in TAGS])
        if "search[name_matches]" in q:
            pre = q["search[name_matches]"].rstrip("*")
            hits = sorted((n for n in TAGS if n.startswith(pre)), key=lambda n: -TAGS[n][0])
            return httpx.Response(200, json=[_t(n) for n in hits])
        if "search[fuzzy_name_matches]" in q:
            want = q["search[fuzzy_name_matches]"]
            hits = [n for n in TAGS if tags._edit(want, n) <= 2]
            return httpx.Response(200, json=[_t(n) for n in hits])
    if u.path == "/tag_aliases.json":
        asked = q.get("search[antecedent_name_comma]", "").split(",")
        return httpx.Response(200, json=[{"antecedent_name": a, "consequent_name": ALIASES[a]} for a in asked if a in ALIASES])
    if u.path == "/autocomplete.json":
        words = q["search[query]"].replace("_", " ").split()
        hits = []
        for n in TAGS:
            base = re.split(r"_\(", n)[0].split("_")
            if all(w in base for w in words):
                hits.append(n)
        hits.sort(key=lambda n: -TAGS[n][0])
        return httpx.Response(200, json=[{"type": "tag-word", "value": n, "post_count": TAGS[n][0],
                                          "category": TAGS[n][1]} for n in hits[:10]])
    if u.path == "/related_tag.json":
        s = SERIES.get(q["query"])
        return httpx.Response(200, json={"related_tags": [{"tag": _t(s) if s in TAGS else
                                                            {"name": s, "post_count": 1000, "category": 3}}] if s else []})
    return httpx.Response(404)


@pytest.fixture(autouse=True)
def _clear_tag_caches():
    for store in (tags._tagcache, tags._accache, translate._store_file):
        store._data.clear()
        store._loaded = True
    yield


def interp(text, nsfw=False):
    async def go():
        async with mock_client({"danbooru.donmai.us": fake_danbooru}) as c:
            return await tags.interpret(c, text, nsfw=nsfw)
    return run(go())


def names(res):
    return [t["name"] for t in res["tags"]]


def test_fern_is_the_character_in_context():
    r = interp("frieren and fern eating")
    assert names(r) == ["frieren", "fern_(sousou_no_frieren)", "eating"]
    assert r["tags"][1]["alternatives"][0]["name"] == "fern"          # the plant stays one click away


def test_and_is_a_boundary_and_series_breaks_ties():
    assert set(names(interp("asuka and rei"))) == {"souryuu_asuka_langley", "ayanami_rei"}


def test_phrase_tags_may_cross_and():
    assert names(interp("black and white")) == ["greyscale"]


def test_attribute_spreading():
    assert names(interp("girl with long silver hair and red eyes in the rain")) == \
        ["1girl", "long_hair", "grey_hair", "red_eyes", "rain"]
    assert names(interp("short black hair")) == ["short_hair", "black_hair"]


def test_negation():
    r = interp("miku no twintails")
    assert names(r) == ["hatsune_miku"] and [t["name"] for t in r["exclude"]] == ["twintails"]
    r = interp("frieren without hat")
    assert names(r) == ["frieren"] and [t["name"] for t in r["exclude"]] == ["hat"]
    r = interp("frieren -hat")
    assert [t["name"] for t in r["exclude"]] == ["hat"]


def test_no_humans_is_a_tag_not_a_negation():
    r = interp("scenery no humans")
    assert names(r) == ["scenery", "no_humans"] and r["exclude"] == []


def test_implied_series_dropped():
    r = interp("rem from re zero smiling")
    assert names(r) == ["rem_(re:zero)", "smile"]
    assert r["implied"][0]["name"] == "re:zero_kara_hajimeru_isekai_seikatsu"


def test_rare_artist_tag_loses_to_character():
    r = interp("nezuko")
    assert names(r) == ["kamado_nezuko"]
    assert interp("artist nezuko")["tags"][0]["name"] == "nezuko"     # asked for the artist


def test_name_word_order_and_weak_word_joins_name():
    assert names(interp("marin kitagawa")) == ["kitagawa_marin"]
    assert names(interp("marin kitagawa cosplay")) == ["kitagawa_marin", "cosplay"]


def test_typo_fixed_and_reported():
    r = interp("hatsume miku")
    assert names(r) == ["hatsune_miku"] and r["did_you_mean"][0]["to"] == "hatsune_miku"


def test_adjective_stem_beats_obscure_character():
    assert names(interp("rainy city at night")) == ["rain", "city", "night"]


def test_nsfw_drops_resolved_names_that_are_refused():
    r = interp("rinny", nsfw=True)
    assert names(r) == [] and r["removed"] == ["rinny_(loli_version)"]
    r = interp("rinny", nsfw=False)                      # sexualised-minor names: refused in SFW too
    assert names(r) == [] and r["removed"] == ["rinny_(loli_version)"]


def test_cache_survives(tmp_path, monkeypatch):
    from puppytrinity import cachefile
    st = cachefile.Store("unit_test_cache")
    st.path = tmp_path / "c.json"
    st.put("a", {"x": 1})
    st.put("b", None)
    st.save()
    st2 = cachefile.Store("unit_test_cache2")
    st2.path = tmp_path / "c.json"
    assert st2.get("a") == (True, {"x": 1}) and st2.get("b") == (True, None) and st2.get("zz") == (False, None)
    assert json.loads((tmp_path / "c.json").read_text())["a"][1] == {"x": 1}
