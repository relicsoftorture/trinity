"""Translate Danbooru-style tags into each site's own naming, and check they exist.

danbooru, gelbooru, safebooru, rule34, sankaku: same names, used as-is.
yande.re / konachan: same style, but many tags don't exist there -> checked.
e621: different conventions (1girl -> female + solo ...) -> mapped, then checked.
zerochan: Title Case names ("Hatsune Miku") -> checked (unknown tags redirect).
pixiv: Japanese names from Danbooru's wiki ("初音ミク").
A site that lacks one of your tags is skipped for that search (with a note),
instead of returning results that ignore part of what you asked for.
"""
from __future__ import annotations

import re
import time

import httpx

from . import cachefile, config, net

UA = {"User-Agent": config.USER_AGENT}
_store_file = cachefile.Store("translate")      # "site|tag" -> name there (None = not there)

E621_MAP = {
    "1girl": ["female", "solo"], "1boy": ["male", "solo"], "2girls": ["female", "duo"],
    "2boys": ["male", "duo"], "multiple_girls": ["female", "group"], "multiple_boys": ["male", "group"],
    "solo": ["solo"], "dog_girl": ["canine", "female"], "cat_girl": ["felid", "female"],
    "fox_girl": ["fox", "female"], "animal_ears": ["animal_ears"], "grey_hair": ["grey_hair"],
    "smile": ["smile"], "looking_at_viewer": ["looking_at_viewer"],
}


def _cached(site: str, tag: str):
    return _store_file.get(f"{site}|{tag}")


def _store(site: str, tag: str, value: str | None):
    _store_file.put(f"{site}|{tag}", value)
    return value


def zerochan_name(tag: str) -> str:
    """frieren -> Frieren; hatsune_miku -> Hatsune Miku; mimi_(typh) -> Mimi (Typh)."""
    words = tag.replace("_", " ").split(" ")
    return " ".join(w[:1].upper() + w[1:] if not w.startswith("(") else "(" + w[1:2].upper() + w[2:]
                    for w in words if w)


async def _zerochan(client, tag: str, category: str) -> str | None:
    ok, v = _cached("zerochan", tag)
    if ok:
        return v
    candidates = [zerochan_name(tag)]
    if category in ("character", "copyright") and "(" in tag:
        candidates.append(zerochan_name(re.sub(r"_?\(.*\)$", "", tag)))   # drop "(series)" qualifier
    for name in candidates:
        try:
            r = await client.get(f"https://www.zerochan.net/{name.replace(' ', '+')}", timeout=15,
                                 params={"json": "", "l": 1}, follow_redirects=False,
                                 headers={"User-Agent": config.zerochan_ua()})
        except httpx.HTTPError:
            return None
        # Zerochan answers tag pages with HTTP 500 *and* valid JSON; unknown tags redirect.
        if r.status_code not in (301, 302, 404) and '"items"' in r.text:
            return _store("zerochan", tag, name)
    return _store("zerochan", tag, None)


async def _moebooru(client, site: str, tag: str) -> str | None:
    ok, v = _cached(site, tag)
    if ok:
        return v
    try:
        r = await net.get(client, f"https://{site}/tag.json", params={"name": tag, "limit": 20}, headers=UA, timeout=15)
        names = {t.get("name") for t in r.json() if t.get("count", 0) > 0}
    except (httpx.HTTPError, ValueError):
        return tag   # can't check: try it anyway
    return _store(site, tag, tag if tag in names else None)


async def _philomena(client, site: str, tag: str) -> str | None:
    """Danbooru-style tag -> the board's spelling ("hatsune_miku" -> "hatsune miku"), only if the board has it.
    GET <site>/api/v1/json/search/tags?q=<name> lists tags with their image counts."""
    host = site.split("//", 1)[-1]
    ok, v = _cached(host, tag)
    if ok:
        return v
    name = tag.replace("_", " ")
    try:
        r = await net.get(client, f"{site}/api/v1/json/search/tags", params={"q": name}, headers=UA, timeout=15)
        rows = r.json().get("tags", []) if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        rows = None
    if rows is None:
        return name                       # can't check: try it anyway
    hit = next((t for t in rows if (t.get("name") or "").lower() == name and (t.get("images") or 0) > 0), None)
    return _store(host, tag, name if hit else None)


async def _series_of(client, character: str) -> str | None:
    """The series a character is mostly drawn in (Danbooru related tags), e.g. frieren ->
    sousou_no_frieren."""
    ok, v = _cached("series", character)
    if ok:
        return v
    try:
        r = await net.get(client, "https://danbooru.donmai.us/related_tag.json", headers=UA, timeout=15,
                             params={"query": character, "category": "copyright", "limit": 3})
        rel = [x["tag"] for x in r.json().get("related_tags", []) if (x.get("tag") or {}).get("category") == 3]
        best = next((t["name"] for t in rel if t["name"] != "original"), None)
    except (httpx.HTTPError, ValueError, KeyError, AttributeError):
        return None
    return _store("series", character, best)


async def _e621(client, tags: list[str], headers: dict) -> tuple[list[str], list[str]]:
    mapped, origin = [], {}
    for t in tags:
        for m in E621_MAP.get(t, [t]):
            if m not in mapped:
                mapped.append(m)
                origin[m] = t
    todo = [m for m in mapped if not _cached("e621", m)[0]]
    if todo:
        try:
            r = await client.get("https://e621.net/tags.json", headers=headers, timeout=15,
                                 params={"search[name]": ",".join(todo), "limit": 100})
            found = {t["name"] for t in r.json() if t.get("post_count", 0) > 0} if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            found = None
        if found is None:
            return mapped, []      # couldn't check (e.g. Cloudflare): send the mapped tags
        for m in todo:
            _store("e621", m, m if m in found else None)
    missing = sorted({origin[m] for m in mapped if _cached("e621", m)[1] is None})
    return [m for m in mapped if _cached("e621", m)[1]], missing


async def _pixiv_names(client, tags: list[str]) -> dict[str, str | None]:
    out, todo = {}, []
    for t in tags:
        ok, v = _cached("pixiv", t)
        if ok:
            out[t] = v
        else:
            todo.append(t)
    if todo:
        try:
            r = await net.get(client, "https://danbooru.donmai.us/wiki_pages.json", headers=UA, timeout=15, params={
                "search[title_comma]": ",".join(todo), "only": "title,other_names", "limit": 100})
            pages = {p["title"]: p.get("other_names") or [] for p in r.json()}
        except (httpx.HTTPError, ValueError):
            pages = {}
        kana = re.compile("[぀-ヿ]")     # hiragana/katakana: certainly Japanese
        kanji = re.compile("[㐀-鿿]")    # kanji-only names may be Chinese
        for t in todo:
            names = pages.get(t, [])
            name = (next((n for n in names if kana.search(n)), None)
                    or next((n for n in names if kanji.search(n)), None))
            out[t] = _store("pixiv", t, name)
    return out


async def for_source(client: httpx.AsyncClient, key: str, tags: list[str], info: dict,
                     e621_headers: dict | None = None) -> tuple[list[str], list[str]]:
    """Returns (tags in the site's naming, tags the site doesn't have)."""
    if key in ("danbooru", "gelbooru", "safebooru", "rule34", "sankaku"):
        return list(tags), []
    from . import sources as _sources
    cls = _sources.ALL.get(key)
    kind = getattr(cls, "translate_kind", "")
    if kind == "philomena":
        out, missing = [], []
        for t in tags:
            name = await _philomena(client, cls.site, t)
            (out.append(name) if name else missing.append(t))
        return out, missing
    if kind == "moebooru" and cls is not None and key not in ("yandere", "konachan", "sakugabooru"):
        out, missing = [], []
        host = cls.site.split("//", 1)[-1]
        for t in tags:
            (out if await _moebooru(client, host, t) else missing).append(t)
        return out, missing
    if key == "sakugabooru":
        # tags series and animators, rarely characters: a character maps to its main series
        out, missing = [], []
        for t in tags:
            if await _moebooru(client, "www.sakugabooru.com", t):
                out.append(t)
                continue
            series = await _series_of(client, t) if (info.get(t) or {}).get("category") == "character" else None
            if series and series not in out and await _moebooru(client, "www.sakugabooru.com", series):
                out.append(series)
            else:
                missing.append(t)
        return out, missing
    if key in ("yandere", "konachan"):
        site = "yande.re" if key == "yandere" else "konachan.com"
        out, missing = [], []
        for t in tags:
            (out if await _moebooru(client, site, t) else missing).append(t)
        return out, missing
    if key == "e621":
        return await _e621(client, tags, e621_headers or UA)
    if key == "zerochan":
        out, missing = [], []
        for t in tags:
            name = await _zerochan(client, t, (info.get(t) or {}).get("category", "general"))
            if name:
                out.append(name)
            else:
                missing.append(t)
        return out, missing
    if key == "pixiv":
        # Japanese name from Danbooru's wiki when there is one; otherwise the English words
        # (Pixiv has many English tags, and the source falls back to partial matching).
        names = await _pixiv_names(client, tags)
        kana = re.compile("[぀-ヿ]")
        out = []
        for t in tags:
            n = names.get(t)
            general = (info.get(t) or {}).get("category", "general") == "general"
            if n and general and not kana.search(n):
                n = None   # kanji-only general tags are usually Chinese, rarely used on Pixiv
            out.append(n or re.sub(r"_?\(.*\)$", "", t).replace("_", " "))
        return out, []
    return list(tags), []


async def expansions(client: httpx.AsyncClient, tags: list[str]) -> dict[str, set[str]]:
    """More specific tags that also satisfy a tag (Danbooru implications): cup <- teacup, mug...
    Sites without implications (Gelbooru, Safebooru...) may tag a mug without 'cup'."""
    out = {}
    for t in tags:
        ok, v = _cached("impl", t)
        if ok:
            out[t] = set((v or "").split())
            continue
        try:
            r = await net.get(client, "https://danbooru.donmai.us/tag_implications.json", headers=UA, timeout=15, params={
                "search[consequent_name]": t, "search[status]": "active", "only": "antecedent_name", "limit": 100})
            names = [x["antecedent_name"] for x in r.json()] if r.status_code == 200 else []
        except (httpx.HTTPError, ValueError):
            names = []
        out[t] = set(names)
        _store("impl", t, " ".join(names))
    return out
