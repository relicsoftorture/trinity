"""Image-board connectors. Each turns its site's API into a common Post format.

All sources return newest posts first. `tag_limit` is how many tags (including a
rating filter) the site accepts per query; extra tags are filtered locally.
"""
from __future__ import annotations

from collections import OrderedDict

import base64
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import httpx

from . import config, net, ranking, safety


@dataclass
class Post:
    source: str
    id: str
    post_url: str
    preview_url: str
    sample_url: str
    file_url: str
    md5: str
    rating: str            # g / s / q / e
    tags: set[str]
    artists: list[str] = field(default_factory=list)
    characters: list[str] = field(default_factory=list)
    copyrights: list[str] = field(default_factory=list)
    width: int = 0
    height: int = 0
    score: int = 0
    ext: str = ""
    original_source: str = ""
    created: str = ""
    also_on: list[dict] = field(default_factory=list)
    pixiv_id: str = ""
    resize_preview: bool = False   # preview is a big image: the proxy shrinks it
    grid_url: str = ""             # sharp mid-size image for the results grid (~500-850 px)
    created_ts: float = 0.0        # unix time, comparable across sites
    rank_hint: float | None = None  # quality for sites without scores (from list position)
    site_rank: int | None = None    # position in the site's best-first list for this search
    trend_rank: int | None = None   # position by vote speed among this site's recent posts
    missing_tags: list[str] = field(default_factory=list)   # searched tags this site lacked
    favs: int | None = None         # "saved to favourites" count, where the site reports it
    family: str = ""                # parent post id: variants of one picture share it
    focus: float = 1.0              # 1.0 = about what you searched; lower = one of many in the picture
    pref: float = 1.0               # personal taste (prefs.py), within +-20%
    why: str = ""                   # why personal taste moved it ("You saved 12 by wlop")
    site_n: int = 0                 # posts the site had returned (in order) when this one arrived: sparse = unreliable rank
    tagged: bool = True             # False: tags are only words from a title/keyword search (no real tag data)
    semantic: float | None = None   # optional image-text match 0..1 (semantic.py), None = not computed
    sig: dict = field(default_factory=dict)       # ranking signals, filled in by ranking.prepare()
    rank_why: list = field(default_factory=list)  # short reasons for its position (ranking.explain)
    full_res: bool = True           # False: file_url is empty/absent because only a reduced preview can be fetched safely

    def __post_init__(self):
        if not self.created_ts:
            self.created_ts = ranking.created_ts(self.created)
        if not self.grid_url:
            self.grid_url = self.sample_url or self.preview_url
        # the grid needs a still image: a video's "sample" can be the video file itself
        if self.grid_url.split("?")[0].lower().endswith((".mp4", ".webm", ".gif", ".zip", ".swf")):
            self.grid_url = self.preview_url

    @property
    def keys(self) -> list[str]:
        """Identity keys for merging the same artwork across sites."""
        k = [self.md5] if self.md5 else []
        return k + ([f"pixiv:{self.pixiv_id}"] if self.pixiv_id else [])

    @property
    def is_video(self) -> bool:
        return self.ext.lower() in ("mp4", "webm", "gif", "zip")

    @property
    def is_ai(self) -> bool:
        return safety.is_ai(self.tags, self.original_source)

    def to_json(self) -> dict:
        remember_served(self)
        return {
            "source": self.source, "id": self.id, "post_url": self.post_url,
            "preview_url": self.preview_url, "sample_url": self.sample_url or self.file_url,
            "file_url": self.file_url, "md5": self.md5, "rating": self.rating,
            "tags": sorted(self.tags), "artists": self.artists, "characters": self.characters,
            "copyrights": self.copyrights, "width": self.width, "height": self.height,
            "score": self.score, "ext": self.ext, "is_video": self.is_video, "is_ai": self.is_ai,
            "original_source": self.original_source, "created": self.created,
            "also_on": self.also_on, "resize_preview": self.resize_preview,
            "grid_url": self.grid_url, "created_ts": self.created_ts, "full_res": self.full_res,
            "missing": self.missing_tags, "favs": self.favs, "why": self.why,
            "rank": {"signals": {k: round(v, 3) for k, v in self.sig.items() if isinstance(v, (int, float))},
                     "reasons": self.rank_why} if self.sig else None,
            # where the site itself put it (lets tools/real_eval.py rebuild the old ranking from saved results)
            "site": {"rank": self.site_rank, "n": self.site_n, "hint": self.rank_hint, "tagged": self.tagged},
        }


class SourceError(Exception):
    pass


# Posts the app has shown, by "source:id": their rating and tags. The GIF maker checks a picture
# from the feed against these (the board's own tags), so it applies the same safety rules.
_SERVED: "OrderedDict[str, tuple[str, frozenset, frozenset]]" = OrderedDict()


def remember_served(p: "Post") -> None:
    """Remember a shown post: its rating and tags AND the exact picture URLs it was shown with, so a
    later request can only borrow this post's tags for one of its own pictures."""
    key = f"{p.source}:{p.id}"
    urls = frozenset(u for u in (p.preview_url, p.grid_url, p.sample_url, p.file_url) if u)
    _SERVED[key] = (p.rating, frozenset(p.tags), urls)
    _SERVED.move_to_end(key)
    while len(_SERVED) > 20000:
        _SERVED.popitem(last=False)


def served(key: str) -> tuple[str, frozenset] | None:
    """(rating, tags) of a post the app showed, or None."""
    v = _SERVED.get(key)
    return (v[0], v[1]) if v else None


def served_urls(key: str) -> frozenset:
    v = _SERVED.get(key)
    return v[2] if v else frozenset()


def served_for_url(key: str, url: str) -> tuple[str, frozenset] | None:
    """The post's (rating, tags), but only if `url` is one of that post's own picture URLs."""
    v = _SERVED.get(key)
    return (v[0], v[1]) if v and url in v[2] else None


def _rating(value: str, s_means_safe: bool = False) -> str:
    """Normalise to g/s/q/e. Careful: on e621, Moebooru and Sankaku 's' means SAFE,
    on Danbooru it means SENSITIVE (treating it as sensitive hid every SFW result there)."""
    v = (value or "").lower()
    if v == "s" and s_means_safe:
        return "g"
    return {"g": "g", "general": "g", "safe": "g", "s": "s", "sensitive": "s",
            "q": "q", "questionable": "q", "e": "e", "explicit": "e"}.get(v, "q")


# Sites that don't label AI images: with "No AI" on, only their posts from before AI image
# generators took off (Aug 2022) are shown.
AI_ERA = 1659312000.0

_tokens: dict[str, tuple[float, str]] = {}      # OAuth tokens: cache key -> (expires, token)


def keyword(tag: str) -> str:
    """Board tag -> plain words for keyword-search sites: fern_(sousou_no_frieren) -> fern."""
    return re.sub(r"_?\([^)]*\)$", "", tag).replace("_", " ").strip()


def _int(v) -> int:
    """Number from a site field that may be an int, a numeric string, empty or missing."""
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _tagset(v) -> set[str]:
    """Tags given as one space-separated string (most boards) or as a list."""
    if isinstance(v, str):
        return set(v.split())
    if isinstance(v, (list, tuple)):
        return {str(t) for t in v if t}
    return set()


def _site_message(data) -> str | None:
    """The message a site sent instead of results: a JSON string, or an object like
    {"success": false, "message": ...} / {"error": ...} / {"reason": ...}."""
    if isinstance(data, str):
        return data.strip() or None
    if isinstance(data, dict) and not any(k in data for k in ("post", "posts", "data", "results")):
        if data.get("success") is False or any(k in data for k in ("error", "message", "reason")):
            return str(data.get("message") or data.get("reason") or data.get("error") or "error")
    return None


def _family(site: str, parent, own, has_children) -> str:
    """Variants of one picture (a parent post and its children) share a family key."""
    if parent not in (None, "", 0, "0"):
        return f"{site}:{parent}"
    return f"{site}:{own}" if has_children else ""


def _abs(url: str) -> str:
    return "https:" + url if url.startswith("//") else url


class Source:
    key = ""
    name = ""
    tag_limit = 6
    nsfw_only = False
    sfw_only = False                 # never used in NSFW mode
    keyword = False                  # no per-post tags: searched by words, SFW only (see search.py)
    labels_ai = True                 # AI images are tagged there (else: No AI = pre-2022 posts only)
    has_video = False                # can return animations/videos (GIFs & videos filter)
    all_video = False                # everything there is a video
    group = "Anime boards"           # Settings grouping
    beta = False                     # built from the site's documentation; confirm with Test sites
    popular_tag: str | None = None   # metatag that returns highest-scored posts first
    free_rating = False              # the rating metatag doesn't count towards tag_limit
    general = False                  # general-web/photo source: skipped for anime character searches unless chosen
    docs = ""                        # the provider's API documentation (shown in Settings / source check)
    translate_kind = ""              # how Danbooru tag names map here (translate.py): ""=same / moebooru / philomena

    def __init__(self, settings: dict):
        self.settings = settings
        self.popular = False         # set by the search: "Most popular" order
        self.note = ""               # optional message for the user (e.g. sort not available)
        self.fresh = False           # True = skip the response cache (site health checks)

    def ranked(self) -> bool:
        """True when this site returned results best-first (so list position means quality)."""
        return self.popular and bool(self.popular_tag)

    def rating_tag(self, nsfw: bool) -> str | None:
        return None if nsfw else "rating:general"

    def order_tag(self) -> str | None:
        return self.popular_tag if self.popular else None

    def headers(self) -> dict:
        return {"User-Agent": config.USER_AGENT}

    async def fetch(self, client: httpx.AsyncClient, tags: list[str], page: int, nsfw: bool) -> list[Post]:
        raise NotImplementedError

    async def _get(self, client: httpx.AsyncClient, url: str, params: dict, auth=None,
                   headers: dict | None = None):
        r = await self._request(client, url, params, auth, headers)
        if not r.text.strip():
            return []
        try:
            return r.json()
        except ValueError:
            if "just a moment" in r.text[:500].lower():
                raise SourceError(f"{self.name}: blocked by Cloudflare from this network") from None
            raise SourceError(f"{self.name}: unexpected response") from None

    async def _request(self, client: httpx.AsyncClient, url: str, params: dict, auth=None,
                       headers: dict | None = None):
        """GET through the polite/cached layer, with site errors turned into SourceError."""
        try:
            r = await net.get(client, url, params=params, headers=headers or self.headers(), auth=auth,
                              cache=not self.fresh)
        except (httpx.ConnectError, httpx.ProxyError, httpx.ConnectTimeout):
            raise SourceError(f"{self.name}: can't reach the site from this network (offline, "
                              "blocked by a firewall/ISP, or the site is down)") from None
        except httpx.HTTPError as e:
            raise SourceError(f"{self.name}: can't connect ({type(e).__name__})") from None
        if r.status_code in (401, 403):
            body = r.text[:300].lower()
            if "just a moment" in body or "cloudflare" in body:
                raise SourceError(f"{self.name}: blocked by Cloudflare from this network")
            raise SourceError(f"{self.name}: needs an account/API key (Settings)")
        if r.status_code == 429:
            raise SourceError(f"{self.name}: rate limited, try again in a minute")
        if r.status_code >= 400:
            raise SourceError(f"{self.name}: error {r.status_code}")
        return r

    def _refused(self, msg: str) -> "SourceError":
        """A site's own error message, worded for the person (credential problems point to Settings)."""
        msg = " ".join(str(msg).split())[:160]
        low = msg.lower()
        if any(w in low for w in ("authentication", "api key", "api_key", "user id", "user_id", "unauthor", "login")):
            return SourceError(f"{self.name}: your API key / user ID wasn't accepted (check them in Settings). "
                               f"The site said: {msg}")
        return SourceError(f"{self.name}: the site said: {msg}")

    async def _oauth(self, client: httpx.AsyncClient, cache_key: str, url: str, data: dict | None = None,
                     auth=None, json_body: dict | None = None, field_name: str = "access_token",
                     ttl: float | None = None) -> str:
        """Fetch (and cache) a bearer token. Credentials go only to the site's own token URL."""
        hit = _tokens.get(cache_key)
        if hit and hit[0] > time.time():
            return hit[1]
        try:
            r = await client.post(url, data=data, json=json_body, auth=auth, headers=self.headers(), timeout=20)
        except httpx.HTTPError as e:
            raise SourceError(f"{self.name}: can't connect ({type(e).__name__})") from None
        if r.status_code in (400, 401, 403):
            raise SourceError(f"{self.name}: your API key / login was rejected (Settings)")
        if r.status_code >= 400:
            raise SourceError(f"{self.name}: login error {r.status_code}")
        try:
            j = r.json()
            token = j[field_name]
        except (ValueError, KeyError):
            raise SourceError(f"{self.name}: unexpected login response") from None
        life = ttl or float(j.get("expires_in") or 3600)
        _tokens[cache_key] = (time.time() + life - 120, token)
        return token


# ----------------------------------------------------------------- Danbooru

class Danbooru(Source):
    # Free accounts: 2 tags, and order:score counts as one; rating:g does not (checked 2026-12:
    # "frieren rating:g order:score" works, "frieren smile order:score" doesn't).
    key, name, tag_limit = "danbooru", "Danbooru", 2
    site = "https://danbooru.donmai.us"
    popular_tag = "order:score"
    free_rating = True
    has_video = True
    login_fields = ("danbooru_login", "danbooru_api_key")      # settings that hold this site's login (if it has one)

    def rating_tag(self, nsfw):
        return None if nsfw else "rating:g"

    async def fetch(self, client, tags, page, nsfw):
        params = {"tags": " ".join(tags), "limit": 200, "page": page}
        if self.login_fields and all(self.settings.get(f) for f in self.login_fields):
            params.update(login=self.settings[self.login_fields[0]], api_key=self.settings[self.login_fields[1]])
        data = await self._get(client, f"{self.site}/posts.json", params)
        if isinstance(data, dict):
            raise SourceError(f"Danbooru: {data.get('message', 'error')}")
        out = []
        for p in data if isinstance(data, list) else []:
            if not isinstance(p, dict) or not p.get("md5") or not (p.get("preview_file_url") or p.get("media_asset")):
                continue  # deleted / restricted / malformed
            variants = {v.get("type"): v.get("url") for v in (p.get("media_asset") or {}).get("variants", [])}
            out.append(Post(
                source=self.key, id=str(p["id"]), post_url=f"{self.site}/posts/{p['id']}",
                preview_url=variants.get("360x360") or p.get("preview_file_url", ""),
                sample_url=variants.get("sample") or p.get("large_file_url", "") or variants.get("720x720", ""),
                file_url=p.get("file_url", "") or variants.get("original", ""), md5=p["md5"],
                grid_url=variants.get("720x720") or variants.get("sample") or p.get("large_file_url", ""),
                rating=_rating(p.get("rating")), tags=set(p.get("tag_string", "").split()),
                artists=p.get("tag_string_artist", "").split(),
                characters=p.get("tag_string_character", "").split(),
                copyrights=p.get("tag_string_copyright", "").split(),
                width=p.get("image_width", 0), height=p.get("image_height", 0),
                score=p.get("score", 0), ext=p.get("file_ext", ""),
                original_source=p.get("source", ""), created=p.get("created_at", ""),
                pixiv_id=str(p.get("pixiv_id") or ""), favs=p.get("fav_count"),
                family=_family(self.key, p.get("parent_id"), p["id"], p.get("has_children"))))
        return out


# ---------------------------------------------------- Gelbooru-style (0.2 API)

class _GelbooruLike(Source):
    api = ""
    site = ""
    tag_limit = 40
    popular_tag = "sort:score:desc"
    id_key = ""
    key_key = ""
    has_video = True
    s_is_safe = False      # Gelbooru 0.2 installs: rating "s" means safe (no "sensitive" level)

    def _parse_xml(self, text: str) -> list[dict]:
        if "<!DOCTYPE" in text[:500] or "<!ENTITY" in text:
            raise SourceError("unexpected response")
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            raise SourceError("unexpected response") from None
        if root.tag == "error" or (root.tag == "response" and str(root.get("success")).lower() == "false"):
            raise self._refused(root.text or root.get("reason") or root.get("message") or "error")
        return [dict(el.attrib) for el in root.iter("post")]

    def auth_params(self) -> dict:
        uid, key = self.settings.get(self.id_key, ""), self.settings.get(self.key_key, "")
        return {"user_id": uid, "api_key": key} if uid and key else {}

    async def fetch(self, client, tags, page, nsfw):
        params = {"page": "dapi", "s": "post", "q": "index", "json": 1, "limit": 100,
                  "pid": page - 1, "tags": " ".join(tags), **self.auth_params()}
        r = await self._request(client, self.api, params)
        text = r.text.strip()
        if not text:
            return []
        if text.startswith("<"):            # older installs (and Rule34 errors) answer in XML
            try:
                data = self._parse_xml(text)
            except SourceError as e:
                if str(e).startswith(self.name):
                    raise                         # the site's own message
                if "just a moment" in text[:500].lower():
                    raise SourceError(f"{self.name}: blocked by Cloudflare from this network") from None
                raise SourceError(f"{self.name}: unexpected response") from None
        else:
            try:
                data = r.json()
            except ValueError:
                if "just a moment" in text[:500].lower():
                    raise SourceError(f"{self.name}: blocked by Cloudflare from this network") from None
                if len(text) < 400 and not text.startswith(("[", "{")):
                    raise self._refused(text) from None     # plain-text message from the site
                raise SourceError(f"{self.name}: unexpected response") from None
        msg = _site_message(data)
        if msg:
            raise self._refused(msg)
        if isinstance(data, dict):
            data = data.get("post") or []
            if isinstance(data, dict):           # a single result can come as one object
                data = [data]
        out = []
        for p in data if isinstance(data, list) else []:
            if not isinstance(p, dict):
                continue
            try:
                post = self._post(p)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue                          # one malformed post mustn't sink the page
            if post:
                out.append(post)
        return out

    def _post(self, p: dict) -> "Post | None":
        """One post from the API (a dict of strings or numbers), or None if it lacks a file."""
        md5 = p.get("md5") or p.get("hash") or ""
        if not md5:
            return None
        d, img = p.get("directory"), p.get("image") or ""
        stem = img.rsplit(".", 1)[0] if img else md5
        file_url = _abs(p.get("file_url") or (f"{self.site}/images/{d}/{img}" if d and img else ""))
        preview = _abs(p.get("preview_url") or (f"{self.site}/thumbnails/{d}/thumbnail_{stem}.jpg" if d else ""))
        sample = _abs(p.get("sample_url") or "")
        if not sample and d and str(p.get("sample")).lower() in ("1", "true"):
            sample = f"{self.site}/samples/{d}/sample_{stem}.jpg"
        if not file_url or not preview:
            return None
        ext = file_url.rsplit(".", 1)[-1].lower() if "." in file_url else ""
        return Post(
            source=self.key, id=str(p["id"]),
            post_url=f"{self.site}/index.php?page=post&s=view&id={p['id']}",
            preview_url=preview, sample_url=sample or file_url,
            file_url=file_url, md5=md5, rating=_rating(p.get("rating"), self.s_is_safe),
            tags=_tagset(p.get("tags")), width=_int(p.get("width")),
            height=_int(p.get("height")), score=_int(p.get("score")), ext=ext,
            original_source=str(p.get("source") or ""),
            created=str(p.get("created_at") or p.get("change") or ""),
            family=_family(self.key, p.get("parent_id"), p["id"], str(p.get("has_children")).lower() == "true"))


class Gelbooru(_GelbooruLike):
    key, name = "gelbooru", "Gelbooru"
    api, site = "https://gelbooru.com/index.php", "https://gelbooru.com"
    id_key, key_key = "gelbooru_user_id", "gelbooru_api_key"


class Safebooru(_GelbooruLike):
    key, name = "safebooru", "Safebooru"
    api, site = "https://safebooru.org/index.php", "https://safebooru.org"
    sfw_only = True

    def rating_tag(self, nsfw):
        return None  # SFW-only site

    def auth_params(self):
        return {}


class Rule34(_GelbooruLike):
    key, name, nsfw_only = "rule34", "Rule34", True
    api, site = "https://api.rule34.xxx/index.php", "https://rule34.xxx"
    id_key, key_key = "rule34_user_id", "rule34_api_key"
    group = "NSFW boards"


class TBIB(_GelbooruLike):
    """The Big ImageBoard: a large aggregator of other boards (Gelbooru 0.2 API, no key)."""
    key, name = "tbib", "TBIB"
    api, site = "https://tbib.org/index.php", "https://tbib.org"
    s_is_safe = True
    health_tags = ["hatsune_miku"]

    def rating_tag(self, nsfw):
        # valid in both rating schemes (safe/questionable/explicit and general/sensitive/...)
        return None if nsfw else "-rating:explicit -rating:questionable"

    def auth_params(self):
        return {}


class Xbooru(_GelbooruLike):
    """Hentai board (Gelbooru 0.2 API, no key). NSFW mode only."""
    key, name, nsfw_only = "xbooru", "Xbooru", True
    api, site = "https://xbooru.com/index.php", "https://xbooru.com"
    s_is_safe = True
    group = "NSFW boards"

    def auth_params(self):
        return {}


# -------------------------------------------------------------------- e621

class E621(Source):
    key, name, tag_limit = "e621", "e621/e926", 40
    popular_tag = "order:score"
    has_video = True

    def rating_tag(self, nsfw):
        return None  # e926 is the SFW site

    def headers(self):
        user = self.settings.get("e621_username") or "anonymous"
        return {"User-Agent": f"PUPPYTRINITY/1.0 (by {user} on e621)"}

    async def fetch(self, client, tags, page, nsfw):
        host = "https://e621.net" if nsfw else "https://e926.net"
        auth = None
        if self.settings.get("e621_username") and self.settings.get("e621_api_key"):
            auth = (self.settings["e621_username"], self.settings["e621_api_key"])
        data = await self._get(client, f"{host}/posts.json",
                               {"tags": " ".join(tags), "limit": 320, "page": page}, auth=auth)
        out = []
        for p in (data.get("posts", []) if isinstance(data, dict) else []):
            f = p.get("file") or {}
            if not f.get("md5") or not f.get("url"):
                continue
            t = p.get("tags") or {}
            alltags = {x for group in t.values() for x in group}
            out.append(Post(
                source=self.key, id=str(p["id"]), post_url=f"{host}/posts/{p['id']}",
                preview_url=(p.get("preview") or {}).get("url", ""),
                sample_url=(p.get("sample") or {}).get("url") or f["url"], file_url=f["url"],
                md5=f["md5"], rating=_rating(p.get("rating"), True), tags=alltags,
                artists=t.get("artist", []), characters=t.get("character", []),
                copyrights=t.get("copyright", []), width=f.get("width", 0), height=f.get("height", 0),
                score=(p.get("score") or {}).get("total", 0), ext=f.get("ext", ""),
                original_source=(p.get("sources") or [""])[0], created=p.get("created_at", ""),
                favs=p.get("fav_count"),
                family=_family(self.key, (p.get("relationships") or {}).get("parent_id"), p["id"],
                               (p.get("relationships") or {}).get("has_children"))))
        return out


# ---------------------------------------------------------------- Moebooru

class _Moebooru(Source):
    site = ""
    tag_limit = 6
    popular_tag = "order:score"

    def rating_tag(self, nsfw):
        return None if nsfw else "rating:s"

    def post_site(self, nsfw: bool) -> str:
        return self.site

    async def fetch(self, client, tags, page, nsfw):
        data = await self._get(client, f"{self.site}/post.json",
                               {"tags": " ".join(tags), "limit": 100, "page": page})
        msg = _site_message(data)
        if msg:
            raise self._refused(msg)
        out = []
        for p in data if isinstance(data, list) else []:
            if not isinstance(p, dict) or not p.get("md5") or not p.get("preview_url"):
                continue
            file_url = p.get("file_url", "")
            out.append(Post(
                source=self.key, id=str(p["id"]), post_url=f"{self.post_site(nsfw)}/post/show/{p['id']}",
                preview_url=p.get("preview_url", ""),
                sample_url=p.get("sample_url") or p.get("jpeg_url") or file_url, file_url=file_url,
                md5=p["md5"], rating=_rating(p.get("rating"), True), tags=set((p.get("tags") or "").split()),
                width=p.get("width", 0), height=p.get("height", 0), score=p.get("score", 0),
                ext=p.get("file_ext") or file_url.rsplit(".", 1)[-1],
                original_source=p.get("source", ""), created=str(p.get("created_at", "")),
                family=_family(self.key, p.get("parent_id"), p["id"], p.get("has_children"))))
        return out


class Yandere(_Moebooru):
    key, name, site = "yandere", "Yande.re", "https://yande.re"


class Konachan(_Moebooru):
    key, name, site = "konachan", "Konachan", "https://konachan.com"

    def post_site(self, nsfw):
        # in SFW mode, "open post" goes to Konachan's SFW twin (same posts, no adult content)
        return self.site if nsfw else "https://konachan.net"


class Sakugabooru(_Moebooru):
    """Animation clips from anime (key animation, effects). Tags series and animators,
    rarely characters, so character searches use the character's series there."""
    key, name, site = "sakugabooru", "Sakugabooru", "https://www.sakugabooru.com"
    has_video = all_video = True
    group = "Wallpapers & animation"
    health_tags = ["sousou_no_frieren"]


# ---------------------------------------------------------------- Zerochan

ZEROCHAN_SENSITIVE = {"ecchi", "fanservice", "lingerie", "underwear", "panties", "bikini", "swimsuit",
                      "nude", "nipples", "cleavage", "bra", "sideboob", "underboob", "bath", "bathing",
                      "towel", "pantyshot", "topless", "breasts", "large_breasts", "suggestive"}


class Zerochan(Source):
    """SFW-focused board with its own Title Case tags (translated in translate.py)."""
    key, name, tag_limit = "zerochan", "Zerochan", 6

    def ranked(self):
        return self.popular          # s=fav: most favourited first

    def rating_tag(self, nsfw):
        return None

    def headers(self):
        return {"User-Agent": config.zerochan_ua()}

    async def fetch(self, client, tags, page, nsfw):
        import json
        path = ",".join(t.replace(" ", "+") for t in tags)
        try:
            params = {"json": "", "p": page, "l": 100}
            if self.popular:
                params["s"] = "fav"      # most favourited first
            r = await net.get(client, f"https://www.zerochan.net/{path}", headers=self.headers(),
                              params=params, follow_redirects=False, cache=not self.fresh)
        except httpx.HTTPError as e:
            raise SourceError(f"Zerochan: can't connect ({type(e).__name__})") from None
        if r.status_code in (301, 302, 404):
            return []
        if r.status_code == 503 or r.status_code == 429:
            raise SourceError("Zerochan: busy or rate limited, try again shortly")
        # Zerochan wraps its JSON in an extra pair of braces: decode from the real object
        text = r.text
        i = text.find('"items"')
        if i < 0:
            return []
        try:
            data, _ = json.JSONDecoder().raw_decode(text[text.rfind("{", 0, i):])
        except ValueError:
            raise SourceError("Zerochan: unexpected response") from None
        out = []
        for idx, it in enumerate(data.get("items", [])):
            rank = (page - 1) * 100 + idx
            thumb = it.get("thumbnail", "")
            m = __import__("re").search(r"/240/(\d+/\d+/\d+)\.", thumb)
            sample = f"https://s3.zerochan.net/600/{m.group(1)}.jpg" if m else thumb
            full = f"https://s3.zerochan.net/full/{m.group(1)}.jpg" if m else thumb
            ztags = {t.lower().replace(" ", "_") for t in it.get("tags", [])}
            # Zerochan gives no rating; it bans explicit images but allows fanservice
            rating = "s" if ztags & ZEROCHAN_SENSITIVE else "g"
            out.append(Post(
                source=self.key, id=str(it["id"]), post_url=f"https://www.zerochan.net/{it['id']}",
                preview_url=thumb, sample_url=sample, file_url=full, md5=it.get("md5", ""),
                rating=rating, tags=ztags, width=int(it.get("width") or 0), height=int(it.get("height") or 0),
                ext="jpg", original_source=it.get("source", "") or "",
                # No scores or dates in Zerochan's list: quality from its position in the
                # favourites-sorted list; time approximated from position in the newest list.
                rank_hint=(0.9 - 0.45 * min(1.0, rank / 500)) if self.popular else 0.5,
                created_ts=0.0 if self.popular else time.time() - rank * 3 * 3600))   # guess: ~8 posts/day
        return out


# ----------------------------------------------------------------- Sankaku

class Sankaku(Source):
    key, name, tag_limit = "sankaku", "Sankaku", 4   # anonymous limit, incl. rating and order
    popular_tag = "order:quality"
    has_video = True

    def rating_tag(self, nsfw):
        return None if nsfw else "rating:s"

    async def fetch(self, client, tags, page, nsfw):
        data = await self._get(client, "https://sankakuapi.com/v2/posts",
                               {"tags": " ".join(tags), "limit": 100, "page": page, "lang": "en"})
        if isinstance(data, dict):
            if data.get("code", "").endswith("tags-limit"):
                raise SourceError("Sankaku: too many tags for an anonymous search")
            data = data.get("data", [])
        out = []
        for p in data or []:
            if not p.get("md5") or not p.get("preview_url"):
                continue
            tl = p.get("tags") or []
            by = lambda typ: [t.get("tagName") or t.get("name", "") for t in tl if t.get("type") == typ]
            src = p.get("source") or ""
            out.append(Post(
                # Sankaku's anonymous previews are heavily degraded (~2 KB): use the sample, shrunk by our proxy
                source=self.key, id=str(p["id"]), post_url=f"https://www.sankakucomplex.com/posts/{p['id']}",
                preview_url=p.get("sample_url") or p["preview_url"], resize_preview=bool(p.get("sample_url")),
                sample_url=p.get("sample_url") or p.get("file_url", ""),
                file_url=p.get("file_url", ""), md5=p["md5"], rating=_rating(p.get("rating"), True),
                tags={t.get("tagName") or t.get("name", "") for t in tl}, artists=by(1), characters=by(4),
                copyrights=by(3), width=p.get("width", 0), height=p.get("height", 0),
                score=p.get("total_score", 0), ext=p.get("file_ext", ""), favs=p.get("fav_count"),
                family=_family(self.key, p.get("parent_id"), p["id"], p.get("has_children")),
                original_source=src if src.startswith("http") else "",
                created=str((p.get("created_at") or {}).get("s", "")) if isinstance(p.get("created_at"), dict)
                else str(p.get("created_at") or "")))
        return out


# ------------------------------------------------------------------- Pixiv

class Pixiv(Source):
    """Needs a one-time login (Settings). Searches exact Pixiv tags (Japanese names) first;
    if that finds nothing, retries with partial tag matching (looser, finds more)."""
    key, name, tag_limit = "pixiv", "Pixiv", 10
    group = "Artists & communities"

    def ranked(self):
        # popular_desc needs Premium; without it only the popular-preview page is best-first
        return self.popular and (not getattr(self, "_no_popular", False) or self._preview_page)

    def __init__(self, settings):
        super().__init__(settings)
        self.target = "exact_match_for_tags"
        self._preview_page = False

    async def _free_popular(self, client, token, tags, page):
        """No Premium: page 1 = Pixiv's own top works for the search, then newest pages."""
        from . import pixiv
        self._preview_page = page == 1
        if page == 1:
            return await pixiv.popular_preview(client, token, tags, target=self.target)
        return await pixiv.search(client, token, tags, offset=(page - 2) * 30, target=self.target)

    def rating_tag(self, nsfw):
        return None

    async def fetch(self, client, tags, page, nsfw):
        from . import pixiv
        token = self.settings.get("pixiv_refresh_token")
        if not token:
            return []
        sort = "popular_desc" if self.popular and not getattr(self, "_no_popular", False) else "date_desc"
        self._preview_page = False
        try:
            try:
                if self.popular and getattr(self, "_no_popular", False):
                    illusts = await self._free_popular(client, token, tags, page)
                else:
                    illusts = await pixiv.search(client, token, tags, offset=(page - 1) * 30,
                                                 target=self.target, sort=sort)
            except pixiv.PixivError:
                if sort != "popular_desc":
                    raise
                # popularity sort is a Pixiv Premium feature
                self._no_popular = True
                self.note = ("Pixiv: full popularity sorting needs Premium, so Pixiv's top preview comes "
                             "first, then newer works ranked by bookmarks")
                illusts = await self._free_popular(client, token, tags, page)
            if not illusts and page == 1 and self.target == "exact_match_for_tags":
                self.target = "partial_match_for_tags"
                if self.popular and getattr(self, "_no_popular", False):
                    illusts = await self._free_popular(client, token, tags, page)
                else:
                    illusts = await pixiv.search(client, token, tags, offset=0, target=self.target, sort=sort)
        except pixiv.PixivError as e:
            raise SourceError(f"Pixiv: {e}") from None
        out = []
        for il in illusts:
            urls = il.get("image_urls") or {}
            single = (il.get("meta_single_page") or {}).get("original_image_url")
            pages = il.get("meta_pages") or []
            original = single or ((pages[0].get("image_urls") or {}).get("original") if pages else "")
            ptags = set()
            for t in il.get("tags") or []:
                if t.get("name"):
                    ptags.add(t["name"].lower())
                if t.get("translated_name"):
                    ptags.add(t["translated_name"].lower().replace(" ", "_"))
            if il.get("illust_ai_type") == 2:
                ptags.add("ai-generated")
            xr, sanity = il.get("x_restrict", 0), il.get("sanity_level", 2)
            rating = "e" if xr else ("s" if sanity >= 4 else "g")
            user = il.get("user") or {}
            out.append(Post(
                source=self.key, id=str(il["id"]), post_url=f"https://www.pixiv.net/en/artworks/{il['id']}",
                preview_url=urls.get("square_medium") or urls.get("medium", ""),
                sample_url=urls.get("large") or urls.get("medium", ""), file_url=original or urls.get("large", ""),
                md5="", rating=rating, tags=ptags, artists=[user.get("name", "")] if user.get("name") else [],
                width=il.get("width", 0), height=il.get("height", 0), score=il.get("total_bookmarks", 0),
                ext="ugoira" if il.get("type") == "ugoira" else (original.rsplit(".", 1)[-1] if original else "jpg"),
                original_source=f"https://www.pixiv.net/en/artworks/{il['id']}",
                created=il.get("create_date", ""), pixiv_id=str(il["id"]),
                grid_url=urls.get("medium") or urls.get("large", "")))
        return out


# --------------------------------------------------- keyword (untagged) sites
# These have no per-post tags, so they're searched by the character/series/artist name,
# shown in SFW mode only, and ranked lower when your search has extra descriptive tags.

PHOTO_TAGS = {"cosplay", "cosplayer", "photography", "photo", "photos", "irl", "real_life", "selfie"}
ADULT_TAGS = {"nsfw", "18+", "lewd", "ecchi", "hentai", "nude", "nudity", "porn", "r18", "r-18"}
# not the bare word "ai": it's also a name (Ai Hoshino, Ai Haibara...)
AI_WORDS = {"aiart", "ai_art", "aiartwork", "ai_generated", "aigenerated", "stablediffusion",
            "stable_diffusion", "midjourney", "nijijourney", "novelai", "dalle", "aiartcommunity"}


AI_PHRASE = re.compile(r"\bai[ -]?(art|generated|assisted|artwork|image)\b|\[ai\]|\(ai\)|midjourney|"
                       r"stable ?diffusion|nijijourney|novelai")


def _word_tags(words) -> set[str]:
    out = set()
    for w in words or []:
        w = str(w).strip().lower().lstrip("#").replace(" ", "_")
        if w:
            out.add(w)
    if out & AI_WORDS:
        out.add("ai-generated")
    return out


class Wallhaven(Source):
    """Anime wallpapers (category "anime", purity SFW only). Sorted by favourites for Best."""
    key, name, tag_limit = "wallhaven", "Wallhaven", 1
    sfw_only = keyword = True
    labels_ai = False
    group = "Wallpapers & animation"
    health_tags = ["hatsune miku"]

    def ranked(self):
        return self.popular

    def rating_tag(self, nsfw):
        return None

    async def fetch(self, client, tags, page, nsfw):
        params = {"q": " ".join(tags), "categories": "010", "purity": "100", "page": page,
                  "sorting": "favorites" if self.popular else "date_added", "order": "desc"}
        data = await self._get(client, "https://wallhaven.cc/api/v1/search", params)
        out = []
        for w in (data.get("data") if isinstance(data, dict) else None) or []:
            if w.get("purity") != "sfw" or w.get("category") != "anime" or not w.get("path"):
                continue
            th, full = w.get("thumbs") or {}, w["path"]
            out.append(Post(
                source=self.key, id=str(w["id"]), post_url=w.get("url") or f"https://wallhaven.cc/w/{w['id']}",
                preview_url=th.get("small") or th.get("original", ""), grid_url=th.get("original") or th.get("large", ""),
                sample_url=full, file_url=full, md5="", rating="g", tags=set(),
                width=int(w.get("dimension_x") or 0), height=int(w.get("dimension_y") or 0),
                score=int(w.get("favorites") or 0), ext=full.rsplit(".", 1)[-1].lower(),
                original_source=w.get("source") or "", created=str(w.get("created_at") or "")))
        return out


class DeviantArt(Source):
    """Needs a free DeviantArt app (client ID + secret). Mature content is never requested."""
    key, name, tag_limit = "deviantart", "DeviantArt", 1
    sfw_only = keyword = beta = True
    labels_ai = False
    group = "Artists & communities"

    def ranked(self):
        return self.popular

    def rating_tag(self, nsfw):
        return None

    async def fetch(self, client, tags, page, nsfw):
        cid = self.settings.get("deviantart_client_id", "")
        token = await self._oauth(client, f"da:{cid}", "https://www.deviantart.com/oauth2/token", data={
            "grant_type": "client_credentials", "client_id": cid,
            "client_secret": self.settings.get("deviantart_client_secret", "")})
        endpoint = "popular" if self.popular else "newest"
        params = {"q": " ".join(tags), "offset": (page - 1) * 24, "limit": 24, "mature_content": "false"}
        if self.popular:
            params["timerange"] = "alltime"
        data = await self._get(client, f"https://www.deviantart.com/api/v1/oauth2/browse/{endpoint}", params,
                               headers={**self.headers(), "Authorization": f"Bearer {token}"})
        out = []
        for d in (data.get("results") if isinstance(data, dict) else None) or []:
            content, prev = d.get("content") or {}, d.get("preview") or {}
            if d.get("is_mature") or not content.get("src") or d.get("is_deleted"):
                continue
            t = set()
            if d.get("is_ai_generated") or d.get("is_ai"):
                t.add("ai-generated")
            out.append(Post(
                source=self.key, id=str(d.get("deviationid")), post_url=d.get("url", ""),
                preview_url=((d.get("thumbs") or [{}])[-1] or {}).get("src") or prev.get("src", ""),
                grid_url=prev.get("src") or content["src"], sample_url=content["src"], file_url=content["src"],
                md5="", rating="g", tags=t, artists=[(d.get("author") or {}).get("username", "")],
                width=int(content.get("width") or 0), height=int(content.get("height") or 0),
                score=int((d.get("stats") or {}).get("favourites") or 0), ext="jpg",
                original_source=d.get("url", ""), created=str(d.get("published_time") or "")))
        return out


class Tumblr(Source):
    """Needs a free Tumblr API key. Searches a tag (e.g. "hatsune miku"), image posts only;
    cosplay/photo and adult-tagged posts are left out."""
    key, name, tag_limit = "tumblr", "Tumblr", 1
    sfw_only = keyword = beta = True
    labels_ai = False
    group = "Artists & communities"

    def __init__(self, settings):
        super().__init__(settings)
        self._before: dict[int, int] = {}

    def rating_tag(self, nsfw):
        return None

    async def fetch(self, client, tags, page, nsfw):
        params = {"tag": " ".join(tags), "api_key": self.settings.get("tumblr_api_key", ""), "limit": 20}
        if page > 1:
            if page not in self._before:
                return []
            params["before"] = self._before[page]
        data = await self._get(client, "https://api.tumblr.com/v2/tagged", params)
        posts = (data.get("response") if isinstance(data, dict) else None) or []
        out = []
        for p in posts:
            ptags = _word_tags(p.get("tags"))
            if ptags & (PHOTO_TAGS | ADULT_TAGS) or p.get("is_nsfw") or p.get("classification") == "nsfw":
                continue
            img = None
            if p.get("photos"):
                ph = p["photos"][0]
                sizes = [ph.get("original_size") or {}] + list(ph.get("alt_sizes") or [])
                big = sizes[0]
                mid = min((s for s in sizes if s.get("width", 0) >= 480), key=lambda s: s.get("width", 0), default=big)
                img = (big, mid)
            else:                                   # newer posts: image blocks in "content"
                for blk in p.get("content") or []:
                    media = blk.get("media") if blk.get("type") == "image" else None
                    if media:
                        big = max(media, key=lambda m: m.get("width", 0))
                        mid = min((m for m in media if m.get("width", 0) >= 480), key=lambda m: m.get("width", 0), default=big)
                        img = (big, mid)
                        break
            if not img or not img[0].get("url"):
                continue
            big, mid = img
            out.append(Post(
                source=self.key, id=str(p.get("id_string") or p.get("id")), post_url=p.get("post_url", ""),
                preview_url=mid.get("url", ""), grid_url=mid.get("url", ""), sample_url=big["url"], file_url=big["url"],
                md5="", rating="g", tags=ptags, artists=[p.get("blog_name", "")] if p.get("blog_name") else [],
                width=int(big.get("width") or 0), height=int(big.get("height") or 0),
                score=int(p.get("note_count") or 0), ext=big["url"].rsplit(".", 1)[-1].split("?")[0].lower(),
                original_source=p.get("post_url", ""), created=str(p.get("timestamp") or "")))
        stamps = [int(p["timestamp"]) for p in posts if p.get("timestamp")]
        if stamps:
            self._before[page + 1] = min(stamps)
        return out


REDDIT_SUBS = "awwnime+Moescape+Animewallpaper+AnimeART+Patchuu"


class Reddit(Source):
    """Curated SFW anime-art communities only (never NSFW subreddits: real people).
    Needs a free Reddit "installed app" client ID."""
    key, name, tag_limit = "reddit", "Reddit", 1
    sfw_only = keyword = beta = True
    labels_ai = False
    group = "Artists & communities"

    def __init__(self, settings):
        super().__init__(settings)
        self._after: dict[int, str] = {}

    def ranked(self):
        return self.popular

    def rating_tag(self, nsfw):
        return None

    async def fetch(self, client, tags, page, nsfw):
        cid = self.settings.get("reddit_client_id", "")
        token = await self._oauth(client, f"reddit:{cid}", "https://www.reddit.com/api/v1/access_token",
                                  data={"grant_type": "https://oauth.reddit.com/grants/installed_client",
                                        "device_id": "DO_NOT_TRACK_THIS_DEVICE"}, auth=(cid, ""))
        params = {"q": " ".join(tags), "restrict_sr": "1", "sort": "top" if self.popular else "new",
                  "t": "all", "limit": 100, "raw_json": 1, "include_over_18": "off"}
        if page > 1:
            if page not in self._after:
                return []
            params["after"] = self._after[page]
        data = await self._get(client, f"https://oauth.reddit.com/r/{REDDIT_SUBS}/search", params,
                               headers={**self.headers(), "Authorization": f"bearer {token}"})
        listing = (data.get("data") if isinstance(data, dict) else None) or {}
        out = []
        for ch in listing.get("children") or []:
            d = ch.get("data") or {}
            if d.get("over_18") or d.get("is_video") or d.get("spoiler"):
                continue
            big = mid = None
            imgs = ((d.get("preview") or {}).get("images") or [])
            if imgs:
                big = imgs[0].get("source") or {}
                big = {"url": big.get("url"), "width": big.get("width"), "height": big.get("height")}
                res = [r for r in imgs[0].get("resolutions") or [] if r.get("width", 0) >= 480]
                mid = min(res, key=lambda r: r["width"]) if res else big
            elif d.get("is_gallery") and d.get("media_metadata"):
                first = ((d.get("gallery_data") or {}).get("items") or [{}])[0].get("media_id")
                m = (d["media_metadata"].get(first) or {}) if first else {}
                s = m.get("s") or {}
                if s.get("u"):
                    big = {"url": s["u"], "width": s.get("x"), "height": s.get("y")}
                    res = [{"url": r.get("u"), "width": r.get("x", 0)} for r in m.get("p") or [] if r.get("x", 0) >= 480]
                    mid = min(res, key=lambda r: r["width"]) if res else big
            if not big or not big.get("url"):
                continue
            link = d.get("url_overridden_by_dest") or d.get("url") or ""
            file_url = link if re.match(r"https://(i\.redd\.it|i\.imgur\.com)/", link) else big["url"]
            title = d.get("title", "")
            words = set(re.findall(r"\w+", title.lower()))
            flair = (d.get("link_flair_text") or "").lower()
            is_ai = bool(words & AI_WORDS) or bool(AI_PHRASE.search(title.lower())) or bool(AI_PHRASE.search(flair))
            artist = re.search(r"\(([^()]{2,40})\)\s*$", title) or re.search(r"\bby\s+@?(\w[\w.-]{1,30})", title, re.I)
            out.append(Post(
                source=self.key, id=str(d.get("id")), post_url="https://www.reddit.com" + d.get("permalink", ""),
                preview_url=mid["url"], grid_url=mid["url"], sample_url=big["url"], file_url=file_url,
                md5="", rating="g", tags={"ai-generated"} if is_ai else set(),
                artists=[artist.group(1)] if artist else [],
                width=int(big.get("width") or 0), height=int(big.get("height") or 0),
                score=int(d.get("score") or 0), ext=file_url.rsplit(".", 1)[-1].split("?")[0].lower()[:4],
                original_source="", created=str(int(d.get("created_utc") or 0))))
        if listing.get("after"):
            self._after[page + 1] = listing["after"]
        return out


class Bluesky(Source):
    """Artists posting on Bluesky. Needs your handle + an app password (Settings → App
    passwords on Bluesky). Posts labelled adult are left out; image posts only."""
    key, name, tag_limit = "bluesky", "Bluesky", 1
    sfw_only = keyword = beta = True
    labels_ai = False
    group = "Artists & communities"
    ADULT_LABELS = {"porn", "sexual", "nudity", "graphic-media", "sexual-figurative", "gore", "nsfl"}

    def __init__(self, settings):
        super().__init__(settings)
        self._cursor: dict[int, str] = {}

    def ranked(self):
        return self.popular

    def rating_tag(self, nsfw):
        return None

    async def fetch(self, client, tags, page, nsfw):
        handle = self.settings.get("bluesky_handle", "").lstrip("@")
        token = await self._oauth(client, f"bsky:{handle}", "https://bsky.social/xrpc/com.atproto.server.createSession",
                                  json_body={"identifier": handle,
                                             "password": self.settings.get("bluesky_app_password", "")},
                                  field_name="accessJwt", ttl=90 * 60)
        params = {"q": " ".join(tags), "sort": "top" if self.popular else "latest", "limit": 100}
        if page > 1:
            if page not in self._cursor:
                return []
            params["cursor"] = self._cursor[page]
        data = await self._get(client, "https://bsky.social/xrpc/app.bsky.feed.searchPosts", params,
                               headers={**self.headers(), "Authorization": f"Bearer {token}"})
        out = []
        for p in (data.get("posts") if isinstance(data, dict) else None) or []:
            labels = {lb.get("val") for lb in (p.get("labels") or []) + ((p.get("author") or {}).get("labels") or [])}
            if labels & self.ADULT_LABELS:
                continue
            emb = p.get("embed") or {}
            images = emb.get("images") or ((emb.get("media") or {}).get("images")) or []
            if not images or not images[0].get("fullsize"):
                continue
            rec, author = p.get("record") or {}, p.get("author") or {}
            text = rec.get("text") or ""
            hashtags = re.findall(r"#(\w+)", text)
            for f in rec.get("facets") or []:
                hashtags += [x.get("tag", "") for x in f.get("features") or [] if x.get("tag")]
            ptags = _word_tags(hashtags)
            if ptags & (PHOTO_TAGS | ADULT_TAGS):
                continue
            if AI_PHRASE.search(text.lower()):
                ptags.add("ai-generated")
            im, ar = images[0], images[0].get("aspectRatio") or {}
            rkey = p.get("uri", "").rsplit("/", 1)[-1]
            out.append(Post(
                source=self.key, id=rkey, post_url=f"https://bsky.app/profile/{author.get('handle', '')}/post/{rkey}",
                preview_url=im.get("thumb") or im["fullsize"], grid_url=im["fullsize"], sample_url=im["fullsize"],
                file_url=im["fullsize"], md5="", rating="g", tags=ptags,
                artists=[author.get("displayName") or author.get("handle", "")],
                width=int(ar.get("width") or 0), height=int(ar.get("height") or 0),
                score=int(p.get("likeCount") or 0), ext="jpg",
                original_source=f"https://bsky.app/profile/{author.get('handle', '')}/post/{rkey}",
                created=str(rec.get("createdAt") or p.get("indexedAt") or "")))
        if isinstance(data, dict) and data.get("cursor"):
            self._cursor[page + 1] = data["cursor"]
        return out


ALL = {c.key: c for c in (Danbooru, Gelbooru, Safebooru, E621, Yandere, Konachan, Zerochan, Sankaku,
                          Pixiv, TBIB, Wallhaven, Sakugabooru, DeviantArt, Tumblr, Reddit, Bluesky,
                          Rule34, Xbooru)}

# Hosts the image proxy may fetch from (thumbnails/files of the sources above).
IMAGE_HOSTS = ("donmai.us", "gelbooru.com", "safebooru.org", "e621.net", "e926.net", "yande.re",
               "konachan.com", "konachan.net", "rule34.xxx", "iqdb.org", "saucenao.com",
               "trace.moe", "pximg.net", "anime-pictures.net", "zerochan.net", "sankakucomplex.com",
               "img.anili.st", "s4.anilist.co", "tbib.org", "xbooru.com", "wallhaven.cc",
               "sakugabooru.com", "wixmp.com", "media.tumblr.com", "redd.it", "i.imgur.com",
               "cdn.bsky.app", "derpicdn.net", "furbooru.org", "api.openverse.org", "imgs.search.brave.com",
               "staticflickr.com", "aibooru.online", "upload.wikimedia.org")


from . import sources_more  # noqa: E402,F401  (registers the newer sources into ALL)


def basic_auth(user: str, key: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{key}".encode()).decode()
