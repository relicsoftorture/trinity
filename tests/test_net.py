"""Polite HTTP layer: cache, Retry-After, circuit breaker."""
import asyncio

import httpx

from conftest import mock_client
from puppytrinity import net

run = asyncio.run


def test_cache_hits_once():
    calls = []
    def h(req):
        calls.append(1)
        return httpx.Response(200, json={"ok": 1})
    async def go():
        async with mock_client({"example.org": h}) as c:
            a = await net.get(c, "https://example.org/a", params={"x": 1})
            b = await net.get(c, "https://example.org/a", params={"x": 1})
            d = await net.get(c, "https://example.org/a", params={"x": 1}, cache=False)
            return a.json(), b.json(), d.json()
    assert run(go()) == ({"ok": 1},) * 3 and len(calls) == 2


def test_retry_after_honoured_once():
    calls = []
    def h(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "0.1"})
        return httpx.Response(200, json={})
    async def go():
        async with mock_client({"example.org": h}) as c:
            return (await net.get(c, "https://example.org/b")).status_code
    assert run(go()) == 200 and len(calls) == 2


def test_circuit_breaker():
    for _ in range(net.FAIL_LIMIT):
        assert net.paused("site") is None
        net.failed("site", "error 500")
    assert "paused" in net.paused("site")
    net.ok("site")
    assert net.paused("site") is None
