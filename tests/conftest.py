"""Test setup: a throwaway data folder, and a fake network that serves fixtures."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("PUPPYTRINITY_HOME", tempfile.mkdtemp(prefix="puppytrinity-test-"))
# the per-user profile goes to a throwaway folder too, already "adopted" so nothing is searched for
_profile = Path(tempfile.mkdtemp(prefix="puppytrinity-profile-"))
(_profile / ".adopted").write_text("{}")
os.environ.setdefault("PUPPYTRINITY_PROFILE", str(_profile))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
import pytest  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def fixture(name: str):
    text = (FIX / name).read_text(encoding="utf-8")
    return json.loads(text) if name.endswith(".json") else text


def mock_client(routes: dict) -> httpx.AsyncClient:
    """routes: substring of the URL -> (status, body) or a callable(request) -> httpx.Response.
    Unknown URLs get a 404 so nothing ever reaches the real network."""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for key, val in routes.items():
            if key in url:
                if callable(val):
                    return val(request)
                status, body = val
                if isinstance(body, (dict, list)):
                    return httpx.Response(status, json=body)
                return httpx.Response(status, text=body)
        return httpx.Response(404, text="")
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def _fresh_net():
    from puppytrinity import net, sources
    net._cache.clear()
    net._cache_bytes = 0
    net.reset()
    net._next.clear()
    net._sem.clear()
    sources._tokens.clear()
    gap = net.GAP
    net.GAP = 0.0          # no politeness delay against the fake network
    yield
    net.GAP = gap
