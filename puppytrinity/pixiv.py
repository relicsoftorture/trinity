"""Pixiv (app API): one-time login via PKCE, then token refresh + illustration search.

Setup (guided in Settings): open Pixiv's login page in your browser, log in, and
paste back the one-time code Pixiv hands to its app ("pixiv://...code=..."). We
swap it for a long-lived refresh token, stored only on this computer.
"""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
from datetime import datetime, timezone

import httpx

CLIENT_ID = "MOBrBDS8blbauoSck0ZfDbtuzpyT"
CLIENT_SECRET = "lsACyCD94FhDUtGTXi3QzcFE2uU1hqtDaKeqrdwj"
HASH_SECRET = "28c1fdd170a5204386cb1313c7077b34f83e4aaf4aa829ce78c231e05b0bae2c"
AUTH_URL = "https://oauth.secure.pixiv.net/auth/token"
LOGIN_URL = "https://app-api.pixiv.net/web/v1/login"
REDIRECT_URI = "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback"
AUTH_UA = "PixivAndroidApp/5.0.234 (Android 11; Pixel 5)"
API_HEADERS = {"User-Agent": "PixivIOSApp/7.13.3 (iOS 14.6; iPhone13,2)", "App-OS": "ios",
               "App-OS-Version": "14.6", "Accept-Language": "en-us"}

_pending: dict[str, str] = {}          # verifier waiting for its code
_access: dict[str, tuple[str, float]] = {}   # refresh token -> (access token, expiry)


class PixivError(Exception):
    pass


def _client_headers() -> dict:
    t = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    return {"User-Agent": AUTH_UA, "X-Client-Time": t,
            "X-Client-Hash": hashlib.md5((t + HASH_SECRET).encode()).hexdigest()}


def start_login() -> str:
    """Login URL for the user's browser (PKCE)."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    _pending.clear()
    _pending["verifier"] = verifier
    return f"{LOGIN_URL}?code_challenge={challenge}&code_challenge_method=S256&client=pixiv-android"


def extract_code(text: str) -> str:
    """Accepts the bare code, or anything containing code=... (pixiv:// link, console line)."""
    text = text.strip()
    m = re.search(r"[?&]code=([A-Za-z0-9_\-]+)", text)
    return m.group(1) if m else text if re.fullmatch(r"[A-Za-z0-9_\-]{20,}", text) else ""


async def finish_login(client: httpx.AsyncClient, pasted: str) -> dict:
    code = extract_code(pasted)
    if not code:
        raise PixivError("Couldn't find the code in what you pasted. Copy the whole pixiv://... line.")
    verifier = _pending.get("verifier")
    if not verifier:
        raise PixivError("Click 'Open Pixiv login' first, then paste the code.")
    r = await client.post(AUTH_URL, headers=_client_headers(), timeout=30, data={
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "code": code,
        "code_verifier": verifier, "grant_type": "authorization_code",
        "include_policy": "true", "redirect_uri": REDIRECT_URI})
    data = r.json()
    if r.status_code != 200 or "refresh_token" not in data:
        msg = (data.get("errors") or {}).get("system", {}).get("message") or data.get("error") or r.status_code
        raise PixivError(f"Pixiv refused the code ({msg}). Codes expire within about a minute: "
                         "open the login again and paste the new code quickly.")
    _pending.clear()
    _access[data["refresh_token"]] = (data["access_token"], time.time() + data.get("expires_in", 3600) - 60)
    user = data.get("user") or {}
    return {"refresh_token": data["refresh_token"], "user": user.get("name") or user.get("account", "")}


async def access_token(client: httpx.AsyncClient, refresh_token: str) -> str:
    tok = _access.get(refresh_token)
    if tok and tok[1] > time.time():
        return tok[0]
    r = await client.post(AUTH_URL, headers=_client_headers(), timeout=30, data={
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "grant_type": "refresh_token",
        "refresh_token": refresh_token, "include_policy": "true"})
    data = r.json()
    if r.status_code != 200 or "access_token" not in data:
        raise PixivError("Pixiv login expired or was revoked: reconnect Pixiv in Settings.")
    _access[refresh_token] = (data["access_token"], time.time() + data.get("expires_in", 3600) - 60)
    return data["access_token"]


async def search(client: httpx.AsyncClient, refresh_token: str, words: list[str], offset: int = 0,
                 target: str = "exact_match_for_tags", sort: str = "date_desc") -> list[dict]:
    """target: exact_match_for_tags, or partial_match_for_tags (looser).
    sort: date_desc, or popular_desc (Pixiv Premium accounts only)."""
    token = await access_token(client, refresh_token)
    r = await client.get("https://app-api.pixiv.net/v1/search/illust", timeout=30,
                         headers={**API_HEADERS, "Authorization": f"Bearer {token}"},
                         params={"word": " ".join(words), "search_target": target,
                                 "sort": sort, "filter": "for_ios", "offset": offset})
    if r.status_code == 400 and "offset" in r.text.lower():
        return []        # Pixiv stops paging after ~5000 results
    if r.status_code >= 400:
        raise PixivError(f"Pixiv search error {r.status_code}")
    return r.json().get("illusts", [])


async def popular_preview(client: httpx.AsyncClient, refresh_token: str, words: list[str],
                          target: str = "exact_match_for_tags") -> list[dict]:
    """Pixiv's most popular works for a search: the preview free accounts get (~30 works)."""
    token = await access_token(client, refresh_token)
    r = await client.get("https://app-api.pixiv.net/v1/search/popular-preview/illust", timeout=30,
                         headers={**API_HEADERS, "Authorization": f"Bearer {token}"},
                         params={"word": " ".join(words), "search_target": target, "filter": "for_ios"})
    if r.status_code >= 400:
        raise PixivError(f"Pixiv popular preview error {r.status_code}")
    return r.json().get("illusts", [])
