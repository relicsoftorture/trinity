"""Shared image fetching (right headers per site, in-memory cache) and perceptual
hashes for spotting near-duplicates (same picture, different size or small edits)."""
from __future__ import annotations

import asyncio
import io
import ipaddress
import socket
import time
from collections import OrderedDict
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image

from . import config, sources

_cache: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
_CACHE_MAX = 400
_CACHE_BYTES = 96 * 1024 * 1024     # memory cap for cached full images
_cache_bytes = 0


_DYNAMIC: dict[str, float] = {}      # user-configured hosts (a Mastodon/Lemmy server, a custom board) -> expiry
DYNAMIC_TTL = 6 * 3600


def valid_public_name(host: str) -> bool:
    """A plain DNS name that could be a public site: no IP literals, no local-network suffixes."""
    host = host.rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(_LOCAL_SUFFIXES) or not _PUBLIC_NAME.match(host):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return True


def register_host(host: str) -> bool:
    """Let the image proxy fetch from this host (and its subdomains) for a while. Refused for anything
    that isn't a public DNS name. Every request to such a host is ALSO checked to resolve to public
    addresses only (safe_get), so a configured name can't be pointed at this PC or your network."""
    host = (host or "").lower().strip().rstrip(".")
    if not valid_public_name(host):
        return False
    _DYNAMIC[host] = time.time() + DYNAMIC_TTL
    return True


def is_dynamic(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    now = time.time()
    return any(exp > now and (host == h or host.endswith("." + h)) for h, exp in _DYNAMIC.items())


def allowed_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return url.startswith(("https://", "http://")) and (any(
        host == h or host.endswith("." + h) for h in sources.IMAGE_HOSTS) or is_dynamic(url))


_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".localdomain", ".intranet", ".corp", ".home.arpa")
_PUBLIC_NAME = __import__("re").compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")


async def is_public(url: str) -> bool:
    """http(s) URL whose host resolves only to public internet addresses: never this PC, the
    home network, or link-local/cloud-metadata addresses (for URLs pasted into Find source)."""
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname.rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES) or (not literal and not _PUBLIC_NAME.match(host)):
        return False
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80),
                                                            type=socket.SOCK_STREAM)
    except OSError:
        # no DNS here (e.g. everything goes through a proxy, which resolves publicly): a normal
        # public-looking domain name is fine, a raw IP address isn't
        return not literal
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            return False
    return True


class Blocked(Exception):
    """A URL (or a redirect) pointing somewhere the app won't fetch from."""


async def safe_get(client: httpx.AsyncClient, url: str, *, allow=None, stream: bool = False,
                   timeout: float = 60, max_redirects: int = 4, headers: dict | None = None) -> httpx.Response:
    """GET that follows redirects itself and checks every hop with `allow` (default: the image
    hosts list), so an allowed site can't redirect the app to somewhere else, e.g. a device on
    your network. `allow` may be sync or async."""
    allow = allow or allowed_host
    for _ in range(max_redirects + 1):
        ok = allow(url)
        if asyncio.iscoroutine(ok):
            ok = await ok
        if ok and is_dynamic(url) and not any(
                (urlparse(url).hostname or "").lower().endswith(h) for h in sources.IMAGE_HOSTS):
            ok = await is_public(url)                 # configured hosts must resolve to public addresses
        if not ok:
            raise Blocked("that address isn't allowed")
        req = client.build_request("GET", url, headers=headers or headers_for(url), timeout=timeout)
        r = await client.send(req, stream=stream, follow_redirects=False)
        if r.is_redirect and r.headers.get("location"):
            await r.aclose()
            url = urljoin(url, r.headers["location"])
            continue
        return r
    raise Blocked("too many redirects")


def headers_for(url: str) -> dict:
    host = urlparse(url).hostname or ""
    h = {"User-Agent": config.USER_AGENT}
    if "pximg.net" in host:
        h["Referer"] = "https://app-api.pixiv.net/"   # Pixiv images 403 without it
    if "zerochan.net" in host:
        h["User-Agent"] = config.zerochan_ua()
    return h


def cache_get(key: str):
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    return None


def cache_put(key: str, data: bytes, ctype: str):
    global _cache_bytes
    old = _cache.pop(key, None)
    if old:
        _cache_bytes -= len(old[0])
    _cache[key] = (data, ctype)
    _cache_bytes += len(data)
    while _cache and (len(_cache) > _CACHE_MAX or _cache_bytes > _CACHE_BYTES):
        _, (gone, _ct) = _cache.popitem(last=False)
        _cache_bytes -= len(gone)


async def fetch(client: httpx.AsyncClient, url: str, max_bytes: int = 15_000_000,
                cache: bool = True) -> tuple[bytes, str]:
    """Download a (small) image with the right headers, using the shared cache."""
    hit = cache_get(url)
    if hit:
        return hit
    r = await safe_get(client, url, timeout=40)
    r.raise_for_status()
    if len(r.content) > max_bytes:
        raise ValueError("image too large")
    ctype = r.headers.get("content-type", "image/jpeg")
    if cache and len(r.content) < 3_000_000:
        cache_put(url, r.content, ctype)
    return r.content, ctype


def resize_jpeg(data: bytes, width: int) -> bytes:
    im = Image.open(io.BytesIO(data))
    im.thumbnail((width, width * 4))
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=85)
    return buf.getvalue()


def dhash(data: bytes) -> int | None:
    """64-bit difference hash: survives resizing, recompression and small edits."""
    try:
        im = Image.open(io.BytesIO(data))
        im.seek(0)
        if im.format == "JPEG":
            im.draft("L", (64, 64))            # tiny decode: we only need 9x8 pixels
        g = im.convert("L").resize((9, 8), Image.BILINEAR)
    except Exception:  # noqa: BLE001 - unreadable/animated formats: no hash
        return None
    px = list(g.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


# ------------------------------------------------------- grid thumbnails
# One pipeline for the results grid and the near-duplicate check: fetch the site's
# mid-size image once, shrink only if it's big (JPEG "draft" decoding makes that cheap),
# and keep the result on disk so nothing is processed twice, even across restarts.
import asyncio as _asyncio
import hashlib as _hashlib
import os as _os
import time as _time
from concurrent.futures import ThreadPoolExecutor as _Pool

THUMB_DIR = config.DATA_DIR / "_cache" / "thumbs"
THUMB_DIR.mkdir(parents=True, exist_ok=True)
THUMB_CAP = 500 * 1024 * 1024
_pool = _Pool(max_workers=2, thread_name_prefix="thumbs")   # bounded CPU use
_writes = 0
_EXT = {"image/jpeg": "jpg", "image/webp": "webp", "image/png": "png", "image/gif": "gif", "image/avif": "avif"}
_CT = {v: k for k, v in _EXT.items()}


def _thumb_path(url: str, width: int):
    h = _hashlib.sha1(f"{url}|{width}".encode()).hexdigest()
    for ext in _CT:
        p = THUMB_DIR / f"{h}.{ext}"
        if p.exists():
            return p, True
    return THUMB_DIR / h, False


def _shrink(data: bytes, ctype: str, width: int) -> tuple[bytes, str]:
    """Pass small images through untouched; shrink big ones."""
    im = Image.open(io.BytesIO(data))          # reads the header only
    if im.width <= width * 1.6 and ctype in _EXT and len(data) <= 200_000:
        return data, ctype        # already small: no decoding at all
    if im.format == "JPEG":
        im.draft("RGB", (width, int(width * im.height / max(1, im.width))))   # decode at 1/2..1/8 scale
    im = im.convert("RGB")
    im.thumbnail((width, width * 4), Image.BILINEAR)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return buf.getvalue(), "image/jpeg"


def _evict():
    files = [(f.stat().st_atime, f.stat().st_size, f) for f in THUMB_DIR.iterdir() if f.is_file()]
    total = sum(s for _, s, _ in files)
    for _, size, f in sorted(files):
        if total <= THUMB_CAP * 0.8:
            break
        f.unlink(missing_ok=True)
        total -= size


_inflight: dict[str, _asyncio.Future] = {}


async def thumb(client: httpx.AsyncClient, url: str, width: int = 480) -> tuple[bytes, str]:
    """Grid thumbnail, from the disk cache or made once. Concurrent requests for the same
    image (duplicate check + the browser) share one download and one resize."""
    path, hit = _thumb_path(url, width)
    if hit:
        _os.utime(path)                        # mark as recently used (LRU)
        return path.read_bytes(), _CT[path.suffix[1:]]
    key = f"{url}|{width}"
    if key in _inflight:
        return await _asyncio.shield(_inflight[key])
    fut = _asyncio.get_running_loop().create_future()
    _inflight[key] = fut
    try:
        res = await _make_thumb(client, url, width, path)
        fut.set_result(res)
        return res
    except BaseException as e:
        fut.set_exception(e)
        fut.exception()                        # mark retrieved: no "never retrieved" warning
        raise
    finally:
        _inflight.pop(key, None)


async def _make_thumb(client: httpx.AsyncClient, url: str, width: int, path) -> tuple[bytes, str]:
    global _writes
    data, ctype = await fetch(client, url, cache=False)   # result is cached on disk instead
    ctype = ctype.split(";")[0].strip()
    loop = _asyncio.get_running_loop()
    small, sctype = await loop.run_in_executor(_pool, _shrink, data, ctype, width)
    ext = _EXT.get(sctype, "jpg")
    path.with_suffix(f".{ext}").write_bytes(small)
    _writes += 1
    if _writes % 200 == 0:
        loop.run_in_executor(_pool, _evict)
    return small, sctype


async def thumb_dhash(client: httpx.AsyncClient, url: str) -> int | None:
    data, _ = await thumb(client, url)
    loop = _asyncio.get_running_loop()
    return await loop.run_in_executor(_pool, dhash, data)
