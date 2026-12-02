"""Polite, resilient HTTP for the image sites.

- Per-host pacing: at most 2 requests in flight per host and a small gap between them,
  so adding many sites never hammers one of them (and fewer 429s).
- Retry-After: a short wait asked by the site is honoured once, then the request is retried.
- Circuit breaker: after 3 failures in a row a site is paused for 10 minutes, so a broken
  or blocking site stops slowing down every search. The UI shows why.
- Response cache: identical API requests within 5 minutes are answered from memory, so
  switching Best/Trending/Newest back and forth or re-running a search is instant.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import OrderedDict
from urllib.parse import urlencode, urlparse

import httpx

GAP = 0.25                 # seconds between request starts to the same host
PER_HOST = 2               # concurrent requests per host
MAX_RETRY_WAIT = 8.0       # longer Retry-After = report "rate limited" instead of waiting
FAIL_LIMIT, PAUSE = 3, 600
CACHE_TTL, CACHE_MAX = 300, 400
CACHE_BYTES = 64 * 1024 * 1024     # memory cap for cached API answers

_sem: dict[str, asyncio.Semaphore] = {}
_next: dict[str, float] = {}
_fails: dict[str, int] = {}
_paused: dict[str, tuple[float, str]] = {}
_cache: OrderedDict[str, tuple[float, int, dict, bytes]] = OrderedDict()
_cache_bytes = 0


class Paused(Exception):
    """The site's circuit breaker is open."""


def paused(site: str) -> str | None:
    """Reason the site is paused, or None."""
    p = _paused.get(site)
    if p and p[0] > time.time():
        mins = max(1, round((p[0] - time.time()) / 60))
        return f"paused for {mins} min after repeated errors ({p[1]})"
    if p:
        _paused.pop(site, None)
    return None


def ok(site: str) -> None:
    _fails.pop(site, None)
    _paused.pop(site, None)


def failed(site: str, why: str) -> None:
    n = _fails.get(site, 0) + 1
    _fails[site] = n
    if n >= FAIL_LIMIT:
        # "slow down" is temporary: a short pause; broken/blocked sites: a longer one
        _paused[site] = (time.time() + (180 if "rate" in why.lower() else PAUSE), why)
        _fails[site] = 0


def reset(site: str | None = None) -> None:
    for d in (_fails, _paused):
        if site is None:
            d.clear()
        else:
            d.pop(site, None)


async def _pace(host: str) -> None:
    now = time.monotonic()
    start = max(now, _next.get(host, 0.0))
    _next[host] = start + GAP
    if start > now:
        await asyncio.sleep(start - now)


class Cached:
    """Minimal stand-in for an httpx.Response served from the cache."""

    def __init__(self, status_code: int, headers: dict, content: bytes):
        self.status_code, self.headers, self.content = status_code, httpx.Headers(headers), content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content)


async def get(client: httpx.AsyncClient, url: str, *, params: dict | None = None,
              headers: dict | None = None, auth=None, timeout: float = 20, cache: bool = True,
              follow_redirects: bool | None = None):
    """GET with pacing, Retry-After and caching. Returns an httpx.Response (or Cached)."""
    key = url + "?" + urlencode(sorted((params or {}).items()), doseq=True)
    if auth:
        key += "#auth"
    if cache:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            _cache.move_to_end(key)
            return Cached(hit[1], hit[2], hit[3])
    host = urlparse(url).hostname or ""
    sem = _sem.setdefault(host, asyncio.Semaphore(PER_HOST))
    for attempt in range(2):
        async with sem:
            await _pace(host)
            kw = {} if follow_redirects is None else {"follow_redirects": follow_redirects}
            r = await client.get(url, params=params, headers=headers, auth=auth, timeout=timeout, **kw)
        if r.status_code in (429, 503) and attempt == 0:
            try:
                wait = float(r.headers.get("retry-after", "2"))
            except ValueError:
                wait = 2.0
            if wait <= MAX_RETRY_WAIT:
                _next[host] = time.monotonic() + wait
                continue
        break
    if cache and r.status_code == 200 and len(r.content) < 3_000_000:
        _remember(key, (time.time(), r.status_code, dict(r.headers), r.content))
    return r


def _remember(key: str, entry: tuple) -> None:
    global _cache_bytes
    old = _cache.pop(key, None)
    if old:
        _cache_bytes -= len(old[3])
    _cache[key] = entry
    _cache_bytes += len(entry[3])
    while _cache and (len(_cache) > CACHE_MAX or _cache_bytes > CACHE_BYTES):
        _, gone = _cache.popitem(last=False)
        _cache_bytes -= len(gone[3])
