"""Mimi (Typh) as a first-class character target (offline: fake Danbooru from test_interpret)."""
import pytest

import test_interpret as ti
from puppytrinity import characters, config, tags, translate


@pytest.fixture(autouse=True)
def _mimi_tags(monkeypatch):
    for store in (tags._tagcache, tags._accache, translate._store_file):
        store._data.clear()
        store._loaded = True
    for name, v in {"mimi_(typh)": (1500, 4), "mimi_(princess_connect!)": (9000, 4), "mimi_(other_series)": (800, 4),
                    "typh": (300, 1), "holding_cup": (40000, 0), "cup": (90000, 0), "smile": (4342197, 0),
                    "outdoors": (900000, 0), "maid": (200000, 0), "nekomimi": (300000, 0), "sitting": (800000, 0),
                    "hat": (1762587, 0), "frieren": (16761, 4)}.items():
        monkeypatch.setitem(ti.TAGS, name, v)
    monkeypatch.setitem(ti.SERIES, "mimi_(typh)", "")
    yield


def names(r):
    return ti.names(r)


def test_exact_canonical_tag_from_every_way_of_typing_it():
    for text in ("mimi (typh)", "mimi typh", "Mimi (Typh)", "mimi_(typh)", "typh mimi", "mimi (typh"):
        r = ti.interp(text)
        assert names(r) == ["mimi_(typh)"], text
        assert r["presets"][0]["preset"] == "mimi"


def test_combinations_keep_every_descriptive_tag():
    r = ti.interp("mimi (typh) holding a cup")
    assert names(r) == ["mimi_(typh)", "holding_cup"]
    assert names(ti.interp("mimi typh smiling outdoors")) == ["mimi_(typh)", "smile", "outdoors"]
    assert names(ti.interp("mimi typh maid")) == ["mimi_(typh)", "maid"]


def test_lone_name_means_mimi_typh_but_keeps_other_mimis_one_click_away():
    r = ti.interp("mimi holding a cup")
    assert names(r) == ["mimi_(typh)", "holding_cup"]
    alts = {a["name"] for a in r["tags"][0]["alternatives"]}
    assert "mimi_(princess_connect!)" in alts and "mimi_(typh)" not in alts


def test_lone_name_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(config, "load", lambda: {"preset_bare_name": "0", "anthropic_api_key": ""})
    r = ti.interp("mimi")
    assert "presets" in r and r["presets"] == []
    assert "mimi_(typh)" not in names(r)              # back to the plain resolver: the most popular Mimi


def test_other_series_qualifier_is_not_overridden():
    r = ti.interp("mimi (princess connect!)")
    assert "mimi_(typh)" not in names(r)
    assert ti.interp("mimi from princess connect")["presets"] == []


def test_typh_alone_is_the_artist_not_the_character():
    r = ti.interp("typh")
    assert "mimi_(typh)" not in names(r)


def test_nekomimi_is_not_mimi():
    r = ti.interp("nekomimi maid")
    assert "mimi_(typh)" not in names(r) and "nekomimi" in names(r)


def test_exclusions_with_mimi():
    r = ti.interp("mimi typh without hat")
    assert names(r) == ["mimi_(typh)"] and [t["name"] for t in r["exclude"]] == ["hat"]
    r = ti.interp("mimi typh -cup")
    assert [t["name"] for t in r["exclude"]] == ["cup"]


def test_multiple_characters_mimi_and_another():
    r = ti.interp("mimi typh and frieren")
    assert set(names(r)) == {"mimi_(typh)", "frieren"}
    r = ti.interp("frieren with mimi (typh) holding a cup")
    assert set(names(r)) == {"frieren", "mimi_(typh)", "holding_cup"}


def test_unverified_when_the_tag_list_is_unreachable(monkeypatch):
    monkeypatch.delitem(ti.TAGS, "mimi_(typh)")           # not in the (fake) database
    r = ti.interp("mimi typh")
    t = r["tags"][0]
    assert t["name"] == "mimi_(typh)" and t.get("verified") is False      # never presented as verified


def test_safety_still_applies_to_mimi_searches():
    from puppytrinity import safety
    with pytest.raises(safety.Blocked):
        safety.check_query("mimi typh loli", False)


def test_preset_helpers():
    p = characters.get("mimi")
    assert p.tag == "mimi_(typh)" and characters.for_query(["x", "mimi_(typh)"]) is p
    assert characters.for_query(["frieren"]) is None
    assert characters.other_same_name(p, "mimi_(princess_connect!)") and not characters.other_same_name(p, "mimi_(typh)")
    assert not characters.other_same_name(p, "nekomimi") and not characters.other_same_name(p, "mimiko_(x)")
    assert characters.conflicts({"mimi_(princess_connect!)"}, [], p)
    assert not characters.conflicts({"mimi_(princess_connect!)", "mimi_(typh)"}, [], p)
