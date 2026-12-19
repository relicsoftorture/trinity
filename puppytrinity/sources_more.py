"""Newer sources, built on the same Source/Post machinery, plus a generic board factory.

HONESTY NOTE: written from each provider's published API documentation. They could NOT be called
from the machine that wrote them (their hosts were blocked), so every class here is `beta = True`
and is covered by offline fixtures built from the documented response shapes, not captured from
live servers. Settings > "Test sites" (/api/health) calls each one for real and reports what works.

Families (a new board of one of these kinds needs a few lines in BOARD_SPECS, or a custom board in Settings):
  danbooru   Danbooru-compatible  (/posts.json)          -> Danbooru subclass
  moebooru   Moebooru-compatible  (/post.json)           -> _Moebooru subclass
  gelbooru   Gelbooru 0.2 dapi    (/index.php?page=dapi) -> _GelbooruLike subclass
  philomena  Philomena-compatible (/api/v1/json/search/images): Derpibooru, Furbooru
General sources (Openverse, Brave, Flickr) and social servers (Mastodon, Lemmy) have no per-post
tag data: they are keyword searches, SFW only, `general = True` (not mixed into anime-character searches).
"""
from __future__ import annotations

import re
import time

from . import images
from .sources import (ALL, Danbooru, Post, Source, SourceError, _abs, _GelbooruLike, _int, _Moebooru, _rating,
                      _word_tags)

AI_HASHTAGS = re.compile(r"\b(ai ?art|ai ?generated|aigenerated|stablediffusion|midjourney|novelai|dall-?e|"
                         r"ai content|ai generated)\b", re.I)


def _host(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "").lower()


def safe_original(url: str) -> str:
    """The original (full-size) image URL, if Trinity may fetch it: plain https, no credentials, standard
    port, and a host the image proxy already trusts. Otherwise '' (the caller keeps the preview only and
    links to the page). The proxy re-checks every request, so this is a second gate, not the only one."""
    from urllib.parse import urlparse
    if not isinstance(url, str) or len(url) > 2000:
        return ""
    try:
        u = urlparse(url.strip())
        if u.scheme != "https" or not u.hostname or u.username or u.password or u.port not in (None, 443):
            return ""
    except ValueError:
        return ""
    return url.strip() if images.allowed_host(url.strip()) else ""


def _str(v) -> str:
    """Only real strings from an API response; anything else (a number, null, a list) becomes ''."""
    return v if isinstance(v, str) else ""


def stable_id(*parts: str) -> str:
    """The same result gives the same id in every run (Python's hash() is randomised per process)."""
    import hashlib
    return hashlib.sha1("\x1f".join(p or "" for p in parts).encode("utf-8", "replace")).hexdigest()[:16]


_STOP = frozenset("a an and the of with in on at to for from by is are girl boy anime art picture image".split())


def hashtag_plan(tags) -> tuple[str, list[str]]:
    """Mastodon hashtags can't hold spaces, so a long description must not be squashed into one. Returns
    (main hashtag, up to 3 extra single-word hashtags). One or two words (a name like 'mimi typh') form
    one tag; a longer description uses its single longest meaningful word as the main tag and the next
    longest ones as alternatives. Relevance ranking filters what comes back."""
    words = []
    for t in tags:
        words += [w for w in re.split(r"[^0-9a-zA-Z]+", str(t)) if w]
    meaningful = [w for w in dict.fromkeys(w.lower() for w in words) if w not in _STOP and len(w) > 1]
    if not meaningful:
        return "", []
    if len(meaningful) <= 2:
        return "".join(meaningful)[:40], []
    ranked = sorted(meaningful, key=lambda w: (-len(w), meaningful.index(w)))
    return ranked[0], ranked[1:4]


def _norm_site(raw: str) -> str:
    """User-typed server ('mastodon.social', 'https://lemmy.world/') -> https://host, or '' if unusable."""
    raw = (raw or "").strip().lower()
    raw = re.sub(r"^https?://", "", raw).split("/")[0].strip()
    return f"https://{raw}" if images.valid_public_name(raw) else ""


# ======================================================================== Philomena

class _Philomena(Source):
    """Philomena boards (Derpibooru, Furbooru). Documentation: <site>/pages/api.
    Search: GET <site>/api/v1/json/search/images?q=<comma separated tags>&page=N&per_page=50&sf=score&sd=desc
    Tags have spaces, not underscores ("hatsune miku"); namespaced ones ("artist:name") are people.
    Ratings are ordinary tags: safe / suggestive / questionable / explicit. Anonymous use is allowed;
    a key (?key=...) only applies the account's own filter."""
    site = ""
    tag_limit = 40
    beta = True
    group = "Boards (other communities)"
    translate_kind = "philomena"
    labels_ai = True
    sfw_rating = "safe"
    RATING = {"safe": "g", "suggestive": "s", "questionable": "q", "explicit": "e"}

    def rating_tag(self, nsfw):
        return None if nsfw else self.sfw_rating

    def order_tag(self):
        return None

    def _query(self, tags):
        return ", ".join(t.replace("_", " ") if not t.startswith("-") else "-" + t[1:].replace("_", " ") for t in tags)

    async def fetch(self, client, tags, page, nsfw):
        params = {"q": self._query(tags) or "*", "page": page, "per_page": 50}
        if self.popular:
            params.update(sf="score", sd="desc")
        key = self.settings.get(f"{self.key}_api_key", "")
        if key:
            params["key"] = key
        data = await self._get(client, f"{self.site}/api/v1/json/search/images", params)
        if isinstance(data, dict) and data.get("error"):
            raise self._refused(data["error"])
        out = []
        for im in (data.get("images") if isinstance(data, dict) else None) or []:
            try:
                post = self._post(im)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if post:
                out.append(post)
        return out

    def _post(self, im: dict) -> Post | None:
        if im.get("hidden_from_users") or im.get("deletion_reason"):
            return None
        rep = im.get("representations") or {}
        full = rep.get("full") or im.get("view_url") or ""
        thumb = rep.get("thumb") or rep.get("small") or ""
        if not full or not thumb:
            return None
        raw = [str(t) for t in im.get("tags") or []]
        tags, artists, chars, rating = set(), [], [], "g"
        for t in raw:
            low = t.lower()
            if low in self.RATING:                    # ratings are ordinary tags here: keep the strictest one
                r = self.RATING[low]
                if "gsqe".index(r) > "gsqe".index(rating):
                    rating = r
                continue
            if low.startswith("artist:"):
                artists.append(low[7:].replace(" ", "_"))
                continue
            if low.startswith(("oc:", "character:")):
                chars.append(low.split(":", 1)[1].replace(" ", "_"))
            tags.add(low.replace(" ", "_"))
        if AI_HASHTAGS.search(" ".join(raw)):
            tags.add("ai-generated")
        ext = (im.get("format") or full.rsplit(".", 1)[-1]).lower()
        return Post(
            source=self.key, id=str(im["id"]), post_url=f"{self.site}/images/{im['id']}",
            preview_url=thumb, sample_url=rep.get("large") or rep.get("medium") or full, file_url=full,
            grid_url=rep.get("medium") or rep.get("large") or thumb,
            md5="", rating=rating, tags=tags, artists=artists, characters=chars,
            width=_int(im.get("width")), height=_int(im.get("height")), score=_int(im.get("score")),
            favs=_int(im.get("faves")) if im.get("faves") is not None else None, ext=ext,
            original_source=str(im.get("source_url") or ""), created=str(im.get("created_at") or ""),
            family="")


class Derpibooru(_Philomena):
    key, name, site = "derpibooru", "Derpibooru", "https://derpibooru.org"
    docs = "https://derpibooru.org/pages/api"


class Furbooru(_Philomena):
    """Furry art on a Philomena board. Status/API not verified from here: see Test sites."""
    key, name, site = "furbooru", "Furbooru", "https://furbooru.org"
    docs = "https://furbooru.org/pages/api"
    nsfw_only = False


# ======================================================================== Danbooru-like

class Aibooru(Danbooru):
    """A Danbooru-compatible board for AI-generated images (every post is AI: 'No AI' skips it)."""
    key, name, site = "aibooru", "Aibooru", "https://aibooru.online"
    login_fields = ()
    labels_ai = False
    beta = True
    group = "Boards (other communities)"
    docs = "https://aibooru.online/wiki_pages/help:api"
    popular_tag = "order:score"


# ======================================================================== general web images

class _General(Source):
    keyword = sfw_only = beta = general = True
    labels_ai = False
    group = "General web images"
    tag_limit = 1

    def rating_tag(self, nsfw):
        return None

    def ranked(self):
        return self.popular


class Openverse(_General):
    """Openly licensed images (Creative Commons / public domain). Documentation: https://api.openverse.org/v1/
    GET /v1/images/?q=&page=&page_size=&mature=false . Anonymous requests are allowed at a low rate limit.
    Thumbnails are served by Openverse itself (one trusted host); the licence + creator are shown."""
    key, name = "openverse", "Openverse (open licences)"
    docs = "https://api.openverse.org/v1/"
    API = "https://api.openverse.org/v1/images/"

    async def fetch(self, client, tags, page, nsfw):
        params = {"q": " ".join(tags), "page": page, "page_size": 40, "mature": "false",
                  "category": "illustration,digitized_artwork"}
        data = await self._get(client, self.API, params)
        if isinstance(data, dict) and data.get("detail") and "results" not in data:
            raise self._refused(data["detail"])
        out = []
        for r in (data.get("results") if isinstance(data, dict) else None) or []:
            if not isinstance(r, dict) or r.get("mature") or not r.get("id"):
                continue
            rid = str(r["id"])
            thumb = _str(r.get("thumbnail"))
            if not images.allowed_host(thumb):                     # only Openverse's own thumbnail host
                thumb = f"https://api.openverse.org/v1/images/{rid}/thumb/"
            original = safe_original(r.get("url"))           # the real full-size image, if fetchable
            lic = f"{r.get('license', '')}-{r.get('license_version', '')}".strip("-")
            tags_ = _word_tags([_str(t.get("name")) for t in r.get("tags") or [] if isinstance(t, dict)] + _str(r.get("title")).split())
            tags_.add("license:" + lic.lower())
            info = " · ".join(x for x in (lic.upper(), _str(r.get("provider")) or _str(r.get("source")), _str(r.get("license_url"))) if x)
            out.append(Post(
                source=self.key, id=rid, post_url=_str(r.get("foreign_landing_url")) or _str(r.get("detail_url")),
                preview_url=thumb, sample_url=thumb, file_url=original, grid_url=thumb, md5="", rating="g", tags=tags_,
                artists=[_str(r.get("creator")) or _str(r.get("source"))], width=_int(r.get("width")), height=_int(r.get("height")),
                score=0, ext=(_str(r.get("filetype")) or "jpg").lower(), original_source=_str(r.get("url")),
                created=str(r.get("indexed_on") or ""), copyrights=[info], full_res=bool(original)))
        return out


class Brave(_General):
    """Brave Search image API. Documentation: https://api-dashboard.search.brave.com/app/documentation/image-search
    GET https://api.search.brave.com/res/v1/images/search?q=&count=&safesearch=strict with the header
    X-Subscription-Token: <key>. Needs a (free-tier) API key. One page of up to 100 results per search."""
    key, name = "brave", "Brave Image Search"
    docs = "https://api-dashboard.search.brave.com/app/documentation/image-search/get-started"
    API = "https://api.search.brave.com/res/v1/images/search"

    def headers(self):
        h = super().headers()
        h["X-Subscription-Token"] = self.settings.get("brave_api_key", "")
        h["Accept"] = "application/json"
        return h

    async def fetch(self, client, tags, page, nsfw):
        if page > 1:
            return []                                   # the API returns one batch per query
        data = await self._get(client, self.API, {"q": " ".join(tags) + " anime art", "count": 100,
                                                  "safesearch": "strict", "search_lang": "en"})
        out, seen = [], set()
        for r in (data.get("results") if isinstance(data, dict) else None) or []:
            if not isinstance(r, dict):
                continue
            th_info = r.get("thumbnail") if isinstance(r.get("thumbnail"), dict) else {}
            props = r.get("properties") if isinstance(r.get("properties"), dict) else {}
            th = _str(th_info.get("src"))
            if not th or not images.allowed_host(th):               # thumbnails come from Brave's own proxy host
                continue
            original = safe_original(props.get("url"))
            page = _str(r.get("url"))
            pid = stable_id(_str(props.get("url")), page, th)
            if pid in seen:
                continue
            seen.add(pid)
            out.append(Post(
                source=self.key, id=pid, post_url=page, preview_url=th, sample_url=th, file_url=original, grid_url=th,
                md5="", rating="g", tags=_word_tags(_str(r.get("title")).split()) | {"license:unknown"},
                artists=[_str(r.get("source"))], copyrights=["licence not stated (web result: check the page)"],
                # width/height describe the ORIGINAL when Brave gives them; a thumbnail's size is never reported as theirs
                width=_int(props.get("width")) if _str(props.get("url")) else 0,
                height=_int(props.get("height")) if _str(props.get("url")) else 0, score=0, ext="jpg",
                original_source=_str(props.get("url")) or page, full_res=bool(original)))
        return out


class Flickr(_General):
    """Flickr photos and artwork. Documentation: https://www.flickr.com/services/api/flickr.photos.search.html
    Needs a (non-commercial) API key. Sorted by 'interestingness'."""
    key, name = "flickr", "Flickr"
    docs = "https://www.flickr.com/services/api/flickr.photos.search.html"
    API = "https://www.flickr.com/services/rest/"

    async def fetch(self, client, tags, page, nsfw):
        params = {"method": "flickr.photos.search", "api_key": self.settings.get("flickr_api_key", ""),
                  "text": " ".join(tags), "safe_search": 1, "content_type": 1, "media": "photos", "per_page": 60,
                  "page": page, "sort": "interestingness-desc", "format": "json", "nojsoncallback": 1,
                  "extras": "url_m,url_l,url_o,owner_name,date_upload,tags,views,o_dims"}
        data = await self._get(client, self.API, params)
        if isinstance(data, dict) and data.get("stat") == "fail":
            raise self._refused(data.get("message") or "error")
        out = []
        photos = (data.get("photos") if isinstance(data, dict) else None)
        for ph in (photos.get("photo") if isinstance(photos, dict) else None) or []:
            if not isinstance(ph, dict) or not ph.get("id"):
                continue
            big = ph.get("url_l") or ph.get("url_o") or ph.get("url_m") or ""
            th = ph.get("url_m") or big
            if not big:
                continue
            out.append(Post(
                source=self.key, id=str(ph["id"]), post_url=f"https://www.flickr.com/photos/{ph.get('owner')}/{ph['id']}",
                preview_url=th, sample_url=big, file_url=big, grid_url=big, md5="", rating="g",
                tags=_word_tags((ph.get("tags") or "").split() + (ph.get("title") or "").split()),
                artists=[ph.get("ownername") or ph.get("owner") or ""],
                width=_int(ph.get("width_l") or ph.get("width_o") or ph.get("width_m")),
                height=_int(ph.get("height_l") or ph.get("height_o") or ph.get("height_m")),
                score=_int(ph.get("views")) // 50, ext="jpg", created=str(ph.get("dateupload") or "")))
        return out


# ======================================================================== social servers

class Mastodon(_General):
    """Public posts with pictures under a hashtag on a Mastodon server you choose (Settings).
    Documentation: https://docs.joinmastodon.org/methods/timelines/#tag
    GET <server>/api/v1/timelines/tag/<tag>?only_media=true&limit=40&max_id=... Many servers allow this without
    an account; some require a token (Settings). Posts marked sensitive are skipped."""
    key, name = "mastodon", "Mastodon"
    group = "Artists & communities"
    docs = "https://docs.joinmastodon.org/methods/timelines/#tag"
    general = False                                 # artists tag their art by character: fine for character searches

    def __init__(self, settings):
        super().__init__(settings)
        self._max: dict[int, str] = {}

    def headers(self):
        h = super().headers()
        if self.settings.get("mastodon_token"):
            h["Authorization"] = "Bearer " + self.settings["mastodon_token"]
        return h

    async def fetch(self, client, tags, page, nsfw):
        site = _norm_site(self.settings.get("mastodon_instance") or "")
        if not site:
            raise SourceError("Mastodon: choose a server in Settings (e.g. mastodon.social)")
        images.register_host(_host(site))
        if page > 1 and page not in self._max:
            return []
        tag, extra = hashtag_plan(tags)
        if not tag:
            return []
        params = {"only_media": "true", "limit": 40}
        if extra:
            params["any[]"] = extra
        if page in self._max:
            params["max_id"] = self._max[page]
        data = await self._get(client, f"{site}/api/v1/timelines/tag/{tag}", params)
        if isinstance(data, dict):
            raise self._refused(data.get("error") or "error")
        out = []
        for st in data if isinstance(data, list) else []:
            if not isinstance(st, dict) or not st.get("id") or st.get("sensitive") or st.get("spoiler_text"):
                continue
            att = next((a for a in st.get("media_attachments") or [] if a.get("type") == "image"), None)
            if not att or not att.get("url"):
                continue
            acct = st.get("account") or {}
            htags = {t.get("name", "").lower() for t in st.get("tags") or []}
            body = re.sub(r"<[^>]+>", " ", st.get("content") or "")
            ptags = set(htags) | _word_tags(body.split()[:30])
            if AI_HASHTAGS.search(" ".join(htags) + " " + body):
                ptags.add("ai-generated")
            meta = (att.get("meta") or {}).get("original") or {}
            out.append(Post(
                source=self.key, id=str(st["id"]), post_url=st.get("url") or "", preview_url=att.get("preview_url") or att["url"],
                sample_url=att["url"], file_url=att.get("remote_url") or att["url"], grid_url=att["url"], md5="",
                rating="g", tags=ptags, artists=[acct.get("display_name") or acct.get("acct") or ""],
                width=_int(meta.get("width")), height=_int(meta.get("height")),
                score=_int(st.get("favourites_count")) + _int(st.get("reblogs_count")), ext="jpg",
                original_source=st.get("url") or "", created=str(st.get("created_at") or "")))
        if isinstance(data, list) and data:
            last = data[-1]
            if isinstance(last, dict) and last.get("id"):
                self._max[page + 1] = str(last["id"])
        return out


class Lemmy(_General):
    """Image posts from a Lemmy server you choose (Settings). Documentation: https://join-lemmy.org/api/
    GET <server>/api/v3/search?q=&type_=Posts&sort=TopAll&page=N&limit=40. Newer Lemmy releases moved the API to a new
    version; Test sites shows whether the chosen server still answers this one. NSFW posts are skipped."""
    key, name = "lemmy", "Lemmy"
    group = "Artists & communities"
    docs = "https://join-lemmy.org/api/"
    IMG = re.compile(r"\.(jpe?g|png|webp|gif)(\?|$)", re.I)

    async def fetch(self, client, tags, page, nsfw):
        site = _norm_site(self.settings.get("lemmy_instance") or "")
        if not site:
            raise SourceError("Lemmy: choose a server in Settings (e.g. lemmy.world)")
        images.register_host(_host(site))
        data = await self._get(client, f"{site}/api/v3/search", {
            "q": " ".join(tags), "type_": "Posts", "sort": "TopAll" if self.popular else "New", "page": page,
            "limit": 40, "listing_type": "All"})
        if isinstance(data, dict) and data.get("error"):
            raise self._refused(data["error"])
        out = []
        for pv in (data.get("posts") if isinstance(data, dict) else None) or []:
            po, com, cr = pv.get("post") or {}, pv.get("community") or {}, pv.get("creator") or {}
            url = po.get("url") or ""
            if po.get("nsfw") or com.get("nsfw") or not (self.IMG.search(url) or po.get("thumbnail_url")):
                continue
            img = url if self.IMG.search(url) else po["thumbnail_url"]
            th = po.get("thumbnail_url") or img
            counts = pv.get("counts") or {}
            ptags = _word_tags((po.get("name") or "").split() + [com.get("name", "")])
            if AI_HASHTAGS.search((po.get("name") or "") + " " + (com.get("name") or "")):
                ptags.add("ai-generated")
            out.append(Post(
                source=self.key, id=str(po.get("id")), post_url=po.get("ap_id") or f"{site}/post/{po.get('id')}",
                preview_url=th, sample_url=img, file_url=img, grid_url=img, md5="", rating="g", tags=ptags,
                artists=[cr.get("display_name") or cr.get("name") or ""], score=_int(counts.get("score")), ext="jpg",
                original_source=po.get("ap_id") or "", created=str(po.get("published") or "")))
        return out


# ======================================================================== board factory

BOARD_SPECS: list[dict] = []        # built-in extra boards would go here: {"key","name","family","url"}
_FAMILIES = {"danbooru": Danbooru, "moebooru": _Moebooru, "gelbooru": _GelbooruLike, "philomena": _Philomena}
_custom_keys: set[str] = set()


def make_board(spec: dict):
    """A Source class for a board of a known family from {"key","name","family","url"}.
    Raises ValueError for anything that isn't a public https site of a known family."""
    family = (spec.get("family") or "").lower()
    base = _FAMILIES.get(family)
    key = re.sub(r"[^a-z0-9_]", "", (spec.get("key") or "").lower())
    site = _norm_site(spec.get("url") or "")
    if not base or not key or not site:
        raise ValueError("a custom board needs a key, a known family (danbooru / moebooru / gelbooru / philomena) "
                         "and a public https site")
    if key in ALL and key not in _custom_keys:
        raise ValueError(f"'{key}' is already a built-in source")
    attrs = {"key": key, "name": spec.get("name") or key, "site": site, "beta": True, "group": "Custom boards"}
    if family == "gelbooru":
        attrs.update(api=f"{site}/index.php", id_key="", key_key="")
    if family == "danbooru":
        attrs["login_fields"] = ()
        attrs["labels_ai"] = bool(spec.get("labels_ai", True))
    if family == "moebooru":
        attrs["translate_kind"] = "moebooru"
    cls = type(f"Custom_{key}", (base,), attrs)
    images.register_host(_host(site))
    return cls


def register_custom(specs: list[dict]) -> list[str]:
    """Replace the user's custom boards. Returns problems (one line each); bad entries are skipped."""
    for k in list(_custom_keys):
        ALL.pop(k, None)
    _custom_keys.clear()
    problems = []
    for spec in specs or []:
        try:
            cls = make_board(spec)
        except ValueError as e:
            problems.append(f"{spec.get('name') or spec.get('key') or '?'}: {e}")
            continue
        ALL[cls.key] = cls
        _custom_keys.add(cls.key)
    return problems


def custom_keys() -> list[str]:
    return sorted(_custom_keys)


for _spec in BOARD_SPECS:
    _c = make_board(_spec)
    ALL[_c.key] = _c

for _cls in (Derpibooru, Furbooru, Aibooru, Openverse, Brave, Flickr, Mastodon, Lemmy):
    ALL[_cls.key] = _cls
