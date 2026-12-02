"""Reverse image search: "where is this image from?"

Runs IQDB (free), SauceNAO (free API key) and trace.moe (anime screenshots) in
parallel, then follows the best image-board match to its post to get the
original artist link (Pixiv, X/Twitter, ...), artist and character names.
Your image is uploaded to these services to search; nothing else is.
"""
from __future__ import annotations

import asyncio
import html
import io
import re
from urllib.parse import quote

import httpx
from PIL import Image

from . import config, safety

UA = {"User-Agent": config.USER_AGENT}


def prepare(data: bytes) -> bytes:
    """Any image (png/webp/gif/huge jpg) -> JPEG under the services' size limits."""
    im = Image.open(io.BytesIO(data))
    im.seek(0)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[3])
        im = bg
    im = im.convert("RGB")
    im.thumbnail((2000, 2000))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=90)
    return out.getvalue()


def _abs(url: str) -> str:
    url = html.unescape(url)
    return "https:" + url if url.startswith("//") else url


# ---------------------------------------------------------------- IQDB

_TABLE = re.compile(r"<table>(.*?)</table>", re.S)


async def iqdb(client: httpx.AsyncClient, img: bytes) -> tuple[list[dict], str]:
    r = await client.post("https://iqdb.org/", files={"file": ("image.jpg", img, "image/jpeg")},
                          headers=UA, timeout=40)
    r.raise_for_status()
    page = r.text
    thumb = re.search(r"(/thu/thu_[0-9a-f]+\.jpg)", page)
    thumb_url = "https://iqdb.org" + thumb.group(1) if thumb else ""
    out = []
    for t in _TABLE.findall(page):
        head = re.search(r"<th>([^<]+)</th>", t)
        if not head or "match" not in head.group(1).lower() or "your image" in head.group(1).lower():
            continue
        if "no relevant" in head.group(1).lower():
            continue
        link = re.search(r'<a href="([^"]+)"', t)
        sim = re.search(r"(\d+)% similarity", t)
        alt = re.search(r'alt="([^"]*)"', t)
        img_src = re.search(r"<img src='([^']+)'", t)
        size = re.search(r"<td>(\d+)×(\d+)(?: \[(\w+)\])?</td>", t)
        if not (link and sim):
            continue
        alt_text = html.unescape(alt.group(1)) if alt else ""
        rating = re.search(r"Rating: (\w)", alt_text)
        tags = re.search(r"Tags: (.*)$", alt_text)
        mirrors = [_abs(u) for u in re.findall(r'<span class="el"><a href="([^"]+)"', t)]
        out.append({
            "service": "IQDB", "kind": head.group(1).strip(), "similarity": int(sim.group(1)),
            "url": _abs(link.group(1)), "mirrors": mirrors,
            "thumb": "https://iqdb.org" + img_src.group(1) if img_src and img_src.group(1).startswith("/") else "",
            "rating": {"s": "g", "g": "g", "q": "q", "e": "e"}.get(rating.group(1), "q") if rating else
                      {"safe": "g", "unrated": "", "ero": "q", "explicit": "e"}.get((size.group(3) or "").lower() if size else "", ""),
            "tags": tags.group(1).split() if tags else [],
            "width": int(size.group(1)) if size else 0, "height": int(size.group(2)) if size else 0,
        })
    return out, thumb_url


# ------------------------------------------------------------- SauceNAO

async def saucenao(client: httpx.AsyncClient, img: bytes, key: str, nsfw: bool) -> list[dict]:
    if not key:
        return []
    r = await client.post("https://saucenao.com/search.php", headers=UA, timeout=40,
                          params={"output_type": 2, "numres": 8, "db": 999, "api_key": key,
                                  "hide": 0 if nsfw else 3},
                          files={"file": ("image.jpg", img, "image/jpeg")})
    data = r.json()
    if data.get("header", {}).get("status", 0) < 0:
        raise RuntimeError(data["header"].get("message", "SauceNAO error"))
    out = []
    for res in data.get("results", []) or []:
        h, d = res.get("header", {}), res.get("data", {})
        if h.get("hidden"):
            continue
        urls = d.get("ext_urls") or []
        out.append({
            "service": "SauceNAO", "kind": h.get("index_name", "").split(":")[0].replace("Index #", "").strip(),
            "similarity": round(float(h.get("similarity", 0))), "url": urls[0] if urls else "",
            "mirrors": urls[1:], "thumb": h.get("thumbnail", ""),
            "title": d.get("title") or d.get("source") or d.get("eng_name") or "",
            "author": d.get("member_name") or d.get("author_name") or d.get("creator") or d.get("artist") or "",
            "characters": d.get("characters") or "", "material": d.get("material") or "",
            "original_source": d.get("source") if str(d.get("source", "")).startswith("http") else "",
            "rating": "", "tags": [],
        })
    return out


# ------------------------------------------------------------ trace.moe

async def tracemoe(client: httpx.AsyncClient, img: bytes, nsfw: bool) -> dict | None:
    r = await client.post("https://api.trace.moe/search?anilistInfo&cutBorders", content=img,
                          headers={**UA, "Content-Type": "image/jpeg"}, timeout=40)
    data = r.json()
    best = (data.get("result") or [None])[0]
    if not best or best.get("similarity", 0) < 0.87:   # below this it's usually a wrong guess
        return None
    a = best.get("anilist") or {}
    if isinstance(a, dict) and a.get("isAdult") and not nsfw:
        return None
    title = (a.get("title") or {}) if isinstance(a, dict) else {}
    secs = int(best.get("from", 0))
    return {"service": "trace.moe", "similarity": round(best["similarity"] * 100),
            "title": title.get("english") or title.get("romaji") or title.get("native") or best.get("filename", ""),
            "episode": best.get("episode"), "timestamp": f"{secs // 60}:{secs % 60:02d}",
            "url": f"https://anilist.co/anime/{a.get('id')}" if isinstance(a, dict) and a.get("id") else "",
            "thumb": best.get("image", "")}


# ---------------------------------------------- follow a match to its origin

async def resolve(client: httpx.AsyncClient, m: dict, settings: dict) -> None:
    """Fill in original_source / artist / characters / tags from the booru post."""
    url = m.get("url", "")
    try:
        if mm := re.search(r"danbooru\.donmai\.us/posts/(\d+)", url):
            r = await client.get(f"https://danbooru.donmai.us/posts/{mm.group(1)}.json", headers=UA, timeout=15)
            p = r.json()
            m.update(original_source=p.get("source", ""), artists=p.get("tag_string_artist", "").split(),
                     characters=" ".join(p.get("tag_string_character", "").split()),
                     copyrights=p.get("tag_string_copyright", "").split(),
                     tags=p.get("tag_string", "").split(),
                     rating={"g": "g", "s": "s", "q": "q", "e": "e"}.get(p.get("rating"), m.get("rating", "")))
        elif mm := re.search(r"(yande\.re|konachan\.com)/post/show/(\d+)", url):
            r = await client.get(f"https://{mm.group(1)}/post.json", params={"tags": f"id:{mm.group(2)}"},
                                 headers=UA, timeout=15)
            p = (r.json() or [{}])[0]
            m.update(original_source=p.get("source", ""), tags=p.get("tags", "").split(),
                     rating={"s": "g", "q": "q", "e": "e"}.get(p.get("rating"), m.get("rating", "")))
        elif mm := re.search(r"danbooru\.donmai\.us/post/show/(\d+)", url):
            m["url"] = f"https://danbooru.donmai.us/posts/{mm.group(1)}"
            await resolve(client, m, settings)
    except (httpx.HTTPError, ValueError, KeyError, IndexError):
        pass


def web_links(public_url: str) -> dict:
    """Open the same image in other engines (they fetch IQDB's copy of your upload)."""
    if not public_url:
        return {}
    u = quote(public_url, safe="")
    return {
        "Google Lens": f"https://lens.google.com/uploadbyurl?url={u}",
        "Yandex": f"https://yandex.com/images/search?rpt=imageview&url={u}",
        "Bing": f"https://www.bing.com/images/search?view=detailv2&iss=sbi&q=imgurl:{u}",
        "TinEye": f"https://tineye.com/search?url={u}",
        "ascii2d": f"https://ascii2d.net/search/url/{u}",
        "SauceNAO (web)": f"https://saucenao.com/search.php?url={u}",
    }


def _safe(m: dict, nsfw: bool) -> dict | None:
    tags = set(m.get("tags") or [])
    rating = m.get("rating") or ""
    if tags & (safety.MINOR_TAGS | safety.REAL_TAGS) and rating != "g":
        return None   # never shown
    if nsfw and tags & safety.MINOR_TAGS:
        return None
    m["hidden"] = (not nsfw) and rating in ("s", "q", "e")
    m["is_ai"] = safety.is_ai(tags, m.get("original_source", ""))
    return m


async def search(client: httpx.AsyncClient, data: bytes, settings: dict, nsfw: bool) -> dict:
    img = prepare(data)
    errors = []

    async def run(name, coro):
        try:
            return await coro
        except Exception as e:  # noqa: BLE001 - one service failing shouldn't sink the rest
            errors.append(f"{name}: {e}" if str(e) else f"{name}: {type(e).__name__}")
            return None

    iq, sn, tm = await asyncio.gather(
        run("IQDB", iqdb(client, img)),
        run("SauceNAO", saucenao(client, img, settings.get("saucenao_api_key", ""), nsfw)),
        run("trace.moe", tracemoe(client, img, nsfw)))
    iq_matches, thumb_url = iq if iq else ([], "")
    matches = list(iq_matches) + list(sn or [])
    matches.sort(key=lambda m: -m["similarity"])
    good = [m for m in matches if m["similarity"] >= 70][:6]
    await asyncio.gather(*[resolve(client, m, settings) for m in good])
    shown = [x for x in (_safe(m, nsfw) for m in matches) if x]
    best = next((m for m in shown if m["similarity"] >= 80), None)
    if not settings.get("saucenao_api_key"):
        errors.append("SauceNAO skipped: add a free API key in Settings for Pixiv/Twitter matches")
    return {"best": best, "matches": shown, "anime": tm, "web_links": web_links(thumb_url),
            "errors": errors}
