"""Local web server: JSON API + image proxy + the UI page.

Listens on 127.0.0.1 only, unless "phone access" is switched on in Settings: then
it also listens on your Wi-Fi network and every non-local visitor must log in with
the password you set.
"""
from __future__ import annotations

import asyncio
import csv
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel

from . import aidetect, characters, semantic, config, credentials, images, sources_more, lens, net, pixiv, prefs, ranking, safety, search, sources, storage, tags, vault, visual

client: httpx.AsyncClient | None = None


@asynccontextmanager
async def lifespan(app):
    global client
    client = httpx.AsyncClient(follow_redirects=True, http2=False,
                               limits=httpx.Limits(max_connections=40, max_keepalive_connections=20))

    async def calibrate_later():
        await asyncio.sleep(20)              # after startup work; scores only, monthly at most
        try:
            await ranking.calibrate(client, config.load())
        except Exception:  # noqa: BLE001 - optional background job
            pass
    cal = asyncio.create_task(calibrate_later())
    yield
    cal.cancel()
    await client.aclose()


app = FastAPI(lifespan=lifespan, title="PUPPYTRINITY")


def _routes():
    from . import routes_agent, routes_generate, routes_gif, routes_vault
    app.include_router(routes_vault.router)
    app.include_router(routes_generate.router)
    app.include_router(routes_gif.router)
    app.include_router(routes_agent.router)
STATIC = config.ROOT / "static"


# ------------------------------------------------------- phone/LAN access

_sessions: dict[str, float] = {}       # session token -> absolute expiry
SESSION_TTL = 30 * 24 * 60 * 60
_fails: dict[str, list[float]] = {}
LOCAL = {"127.0.0.1", "::1", "localhost"}
LOCAL_ONLY = {"/api/open", "/api/open_saved", "/api/pixiv/start"}   # act on the PC itself
LOCAL_ONLY_PREFIXES = ("/api/vault/", "/api/profile/", "/api/generate/")                # vault, profile folder, image generation (GPU/disk)


def is_local(request: Request) -> bool:
    return (request.client.host if request.client else "") in LOCAL


class LanGuardMiddleware:
    """Require a password for every non-local client; keep machine-only features local."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        if is_local(request):
            await self.app(scope, receive, send)
            return

        path = request.url.path
        if path in LOCAL_ONLY or path.startswith(LOCAL_ONLY_PREFIXES):
            response = JSONResponse(
                {"detail": "Only available on the PC running PUPPYTRINITY."}, status_code=403
            )
        elif path in ("/login", "/logout"):
            await self.app(scope, receive, send)
            return
        else:
            token = request.cookies.get("af_session", "")
            expires = _sessions.get(token) if token else None
            if expires is not None and expires > time.time():
                await self.app(scope, receive, send)
                return
            if token:
                _sessions.pop(token, None)
            if path.startswith("/api/") or path.startswith("/img"):
                response = JSONResponse({"detail": "Log in first."}, status_code=401)
            else:
                response = RedirectResponse("/login", status_code=303)
        await response(scope, receive, send)


app.add_middleware(LanGuardMiddleware)app.add_middleware(LanGuardMiddleware)


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name=robots content="noindex,nofollow"><meta name=referrer content="no-referrer">
<title>PUPPYTRINITY login</title><style>
*{box-sizing:border-box}html{background:#110d1c}body{background:#110d1c;color:#f2edfb;
font:16px "Segoe UI",system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;padding:16px;border-top:3px solid #7d55e0}
form{background:#1c1630;border:1px solid #2a2142;border-radius:14px;padding:24px;width:min(380px,100%)}
.t{font-size:22px;font-weight:800;letter-spacing:.5px}.s{color:#a59cbf;font-size:13px;margin-top:3px}
input,button{width:100%;min-height:48px;box-sizing:border-box;padding:12px;margin-top:14px;border-radius:10px;border:1px solid #2a2142;
background:#241c3a;color:inherit;font:inherit;outline:none}input:focus{border-color:#9c6cf2}
button{background:#4a3187;border:1px solid #9c6cf2;color:#fff;font-weight:700;cursor:pointer}.e{color:#ff6f8e;font-size:13px;margin-top:8px}
</style></head><body><form method=post action="/login"><div class=t>PUPPYTRINITY</div><div class=s>Private access · same Wi-Fi</div><div class=e>{err}</div>
<input type=password name=password placeholder="Phone access password" autocomplete="current-password" required autofocus>
<button type=submit>Log in</button></form></body></html>"""


@app.get("/login")
async def login_page():
    return HTMLResponse(LOGIN_PAGE.replace("{err}", ""), headers={"Cache-Control": "no-store"})


@app.post("/login")
async def login(request: Request, password: str = Form("")):
    ip = request.client.host if request.client else "?"
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < 600]
    if len(recent) >= 5:
        return HTMLResponse(LOGIN_PAGE.replace("{err}", "Too many attempts. Wait 10 minutes."),
                             status_code=429, headers={"Cache-Control": "no-store"})
    real = config.load().get("lan_password", "")
    if real and hmac.compare_digest(password.encode(), real.encode()):
        _fails.pop(ip, None)
        token = secrets.token_urlsafe(32)
        _sessions[token] = now + SESSION_TTL
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie("af_session", token, max_age=SESSION_TTL, httponly=True,
                        samesite="strict", path="/")
        resp.headers["Cache-Control"] = "no-store"
        return resp
    _fails[ip] = recent + [now]
    return HTMLResponse(LOGIN_PAGE.replace("{err}", "Wrong password."),
                         status_code=401, headers={"Cache-Control": "no-store"})


@app.get("/logout")
@app.post("/logout")
async def logout(request: Request):
    token = request.cookies.get("af_session", "")
    if token:
        _sessions.pop(token, None)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("af_session", path="/", httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return response


def lan_addresses(port: int) -> list[str]:
    """Return all usable private IPv4 addresses, preferring the default-route interface."""
    candidates: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            candidates.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        candidates.extend(info[4][0] for info in
                          socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM))
    except OSError:
        pass
    ips: list[str] = []
    for raw in candidates:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if (address.version != 4 or not address.is_private or address.is_loopback or
                address.is_link_local or address.is_reserved or address.is_unspecified):
            continue
        value = str(address)
        if value not in ips:
            ips.append(value)
    return [f"http://{ip}:{int(port)}" for ip in ips]


@app.get("/")
async def index():
    # The UI is a single, small HTML document (~130 KB). Return it as one
    # buffered response instead of FileResponse async file streaming. This
    # avoids a browser waiting forever if a packaged Windows file-stream path
    # stalls after Uvicorn has already sent HTTP 200.
    try:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(500, "PUPPYTRINITY UI file is missing or unreadable.") from exc
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ search

class InterpretIn(BaseModel):
    text: str
    nsfw: bool = False


@app.post("/api/interpret")
async def api_interpret(body: InterpretIn):
    try:
        safety.check_query(body.text, body.nsfw)
    except safety.Blocked as e:
        raise HTTPException(400, str(e)) from None
    s = config.load()
    return await tags.interpret(client, body.text, s.get("anthropic_api_key", ""), nsfw=body.nsfw)


@app.get("/api/autocomplete")
async def api_autocomplete(q: str, nsfw: bool = False):
    q = q.strip().lower().replace(" ", "_")
    if len(q) < 2:
        return []
    out = await tags.suggest(client, q, 8)

    def ok(name):           # never suggest what the search would refuse
        try:
            safety.check_query(name.replace("_", " "), nsfw)
            return True
        except safety.Blocked:
            return False
    return [t for t in out if ok(t["name"])]


class SearchIn(BaseModel):
    tags: list[str]
    nsfw: bool = False
    no_ai: bool = False
    dedupe: bool = True
    mode: str = "match"         # match (default; "best" still accepted) / quality / trending / newest / foryou
    order: str | None = None    # old name, still accepted: "popular" = best, "new" = newest
    hide_low: bool = True       # hide lowres / sketches / comics / tiny images (best & trending)
    media: str = "all"          # all / images / video (GIFs & videos)
    exclude: list[str | None] = []   # tags to leave out ("frieren without hat")
    sources: list[str] | None = None


MAX_TAGS = 12
_custom_seen: str | None = None


def _apply_custom_boards(settings: dict) -> list[str]:
    """(Re)build the user's custom boards when the setting changed. Returns problems, if any."""
    global _custom_seen
    raw = settings.get("custom_boards") or ""
    if raw == _custom_seen:
        return []
    _custom_seen = raw
    try:
        specs = json.loads(raw) if raw.strip() else []
        if not isinstance(specs, list):
            raise ValueError("expected a list")
    except ValueError:
        sources_more.register_custom([])
        return ["Custom boards: the list isn't valid JSON, so none were added."]
    return sources_more.register_custom([x for x in specs if isinstance(x, dict)][:12])


async def run_search(body: SearchIn) -> dict:
    query = [t.strip().lower().replace(" ", "_") for t in body.tags if t.strip()]
    exclude = [t.strip().lower().replace(" ", "_").lstrip("-") for t in body.exclude if t and t.strip()]
    if not query:
        raise HTTPException(400, "Type something to search for.")
    if len(set(query)) > MAX_TAGS or len(set(exclude)) > MAX_TAGS:
        raise HTTPException(400, f"Too many tags: use at most {MAX_TAGS} (and {MAX_TAGS} to leave out).")
    try:
        safety.check_query(" ".join(query), body.nsfw)
    except safety.Blocked as e:
        raise HTTPException(400, str(e)) from None
    if body.no_ai and set(query) & safety.AI_TAGS:
        raise HTTPException(400, "You searched for AI-generated images while 'No AI' is on. Turn one of them off.")
    settings = config.load()
    _apply_custom_boards(settings)
    enabled = body.sources or [k for k, on in settings["sources"].items() if on] + sources_more.custom_keys()
    info = await tags.lookup(client, query)
    counts = {t: info[t]["count"] if t in info else 0 for t in query}
    mode = ranking.normalize_mode({"popular": "match", "new": "newest"}.get(body.order or "", body.mode))
    opts = dict(dedupe=body.dedupe, mode=mode, hide_low=body.hide_low, media=body.media, exclude=exclude)
    opts["explicit_sources"] = bool(body.sources)
    sess = await search.new_session(client, query, info, body.nsfw, body.no_ai, settings, enabled, **opts)
    if len(query) > 1:
        # when exact matches run out early, the feed continues with close matches: the core
        # (character/artist/series, else the rarest tag) required, the rest ranked by how many match
        core = [t for t in query if t in info and info[t]["category"] in ("character", "artist", "copyright")]
        if not core or len(core) == len(query):
            core = [min(query, key=lambda t: counts.get(t, 0))]

        async def make_close():
            return await search.new_session(client, query, info, body.nsfw, body.no_ai, settings, enabled,
                                            relaxed_core=core, **opts)
        sess.fallback_factory = make_close
    res = await search.next_batch(client, sess)
    for _ in range(2):   # local filtering can empty a page; look a little further, not forever
        if res["results"] or res["done"]:
            break
        res = await search.next_batch(client, sess)
    return res


@app.post("/api/search")
async def api_search(body: SearchIn):
    return await run_search(body)


@app.get("/api/search/{sid}/more")
async def api_more(sid: str):
    sess = search.get(sid)
    if not sess:
        raise HTTPException(404, "Search expired, search again.")
    return await search.next_batch(client, sess)


# -------------------------------------------------------------------- lens

@app.post("/api/lens")
async def api_lens(file: UploadFile | None = File(None), url: str = Form(""), nsfw: bool = Form(False)):
    if file is not None:
        data = await file.read()
    elif url:
        if not url.startswith(("https://", "http://")):
            raise HTTPException(400, "Only web links (http/https).")
        try:   # any public web address; never this PC or your home network, even via redirects
            r = await images.safe_get(client, url, allow=images.is_public, stream=True, timeout=30)
            try:
                r.raise_for_status()
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > 40 * 1024 * 1024:
                        raise HTTPException(400, "Image is too large (max 40 MB).")
                data = bytes(buf)
            finally:
                await r.aclose()
        except images.Blocked:
            raise HTTPException(400, "That address can't be used (only public web links).") from None
        except httpx.HTTPError as e:
            raise HTTPException(400, f"Couldn't download that URL ({type(e).__name__}).") from None
    else:
        raise HTTPException(400, "Drop an image, paste one, or give a URL.")
    if len(data) > 40 * 1024 * 1024:
        raise HTTPException(400, "Image is too large (max 40 MB).")
    try:
        return await lens.search(client, data, config.load(), nsfw)
    except OSError:
        raise HTTPException(400, "That file isn't an image I can read.") from None


# ------------------------------------------------------------- image proxy

@app.get("/img")
async def img(u: str, w: int = 0):
    """Thumbnails/files via the app, so sites that check Referer/User-Agent still load.
    w=N returns a JPEG shrunk to N px wide (for sites whose small previews are poor)."""
    if not images.allowed_host(u):
        raise HTTPException(400, "host not allowed")
    if w:
        try:   # grid thumbnails: shared disk-cached pipeline (also used for near-duplicate checks)
            data, ctype = await images.thumb(client, u, max(64, min(w, 1200)))
        except Exception:  # noqa: BLE001 - fall back to the original image
            return await img(u, 0)
        return Response(data, media_type=ctype, headers={"Cache-Control": "max-age=604800"})
    hit = images.cache_get(u)
    if hit:
        return Response(hit[0], media_type=hit[1], headers={"Cache-Control": "max-age=86400"})
    try:
        r = await images.safe_get(client, u, stream=True, timeout=60)
    except images.Blocked:
        raise HTTPException(400, "host not allowed") from None
    if r.status_code >= 400:
        await r.aclose()
        raise HTTPException(r.status_code, "image unavailable")
    ctype = r.headers.get("content-type", "application/octet-stream")
    size = int(r.headers.get("content-length") or 0)
    if size and size < 3_000_000 and ctype.startswith("image/"):
        data = await r.aread()
        await r.aclose()
        images.cache_put(u, data, ctype)
        return Response(data, media_type=ctype, headers={"Cache-Control": "max-age=86400"})
    return StreamingResponse(r.aiter_bytes(), media_type=ctype, headers={"Cache-Control": "max-age=86400"})


# ---------------------------------------------------------- save to disk

def _safe_name(text: str, limit: int = 60) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" ._")
    return text[:limit] or "untitled"


def file_name(post: dict, url: str) -> str:
    ext = Path(urlparse(url).path).suffix.lower() or ".jpg"
    parts = [", ".join(post.get("artists") or [])[:40], ", ".join((post.get("characters") or [])[:2])[:40],
             f"{post.get('source', '')}_{post.get('id', '')}"]
    return _safe_name(" - ".join(p for p in parts if p), 150) + ext


async def download_to(url: str, path: Path) -> None:
    try:
        r = await images.safe_get(client, url, stream=True, timeout=180)
    except images.Blocked:
        raise HTTPException(400, "host not allowed") from None
    try:
        if r.status_code >= 400:
            raise HTTPException(r.status_code, "download failed")
        tmp = path.with_suffix(path.suffix + ".part")
        with tmp.open("wb") as f:
            async for chunk in r.aiter_bytes():
                f.write(chunk)
        tmp.replace(path)
    finally:
        await r.aclose()


class SaveIn(BaseModel):
    url: str
    source: str = ""
    id: str = ""
    artists: list[str] = []
    characters: list[str] = []


@app.post("/api/save")
async def api_save(body: SaveIn):
    if not images.allowed_host(body.url):
        raise HTTPException(400, "host not allowed")
    path = config.SAVE_DIR / file_name(body.model_dump(), body.url)
    await download_to(body.url, path)
    prefs.record("save", body.model_dump())
    return {"path": str(path)}


_jobs: dict[str, dict] = {}


class BulkIn(BaseModel):
    posts: list[dict]
    folder: str = ""


@app.post("/api/download_all")
async def api_download_all(body: BulkIn):
    """Download many results into saved/<folder>/ in the background, with an index CSV."""
    posts = [p for p in body.posts if images.allowed_host(p.get("file_url") or p.get("sample_url") or "")]
    if not posts:
        raise HTTPException(400, "Nothing to download.")
    folder = config.SAVE_DIR / _safe_name(body.folder or time.strftime("search %Y-%m-%d %H%M"))
    folder.mkdir(parents=True, exist_ok=True)
    job = {"id": uuid.uuid4().hex[:10], "total": len(posts), "done": 0, "failed": 0, "skipped": 0,
           "folder": str(folder), "finished": False}
    _jobs[job["id"]] = job

    async def run():
        sem = asyncio.Semaphore(4)
        rows = []

        async def one(p):
            url = p.get("file_url") or p.get("sample_url")
            path = folder / file_name(p, url)
            async with sem:
                try:
                    if path.exists():
                        job["skipped"] += 1
                    else:
                        await download_to(url, path)
                    job["done"] += 1
                    rows.append([path.name, p.get("post_url", ""), p.get("original_source", ""),
                                 " ".join(p.get("artists") or []), " ".join(p.get("characters") or []),
                                 " ".join(p.get("tags") or [])])
                except Exception:  # noqa: BLE001
                    job["failed"] += 1

        await asyncio.gather(*[one(p) for p in posts])
        index = folder / "_index.csv"
        new = not index.exists()
        with index.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["file", "post", "original", "artists", "characters", "tags"])
            w.writerows(rows)
        job["finished"] = True

    asyncio.create_task(run())
    return job


@app.get("/api/jobs/{jid}")
async def api_job(jid: str):
    if jid not in _jobs:
        raise HTTPException(404, "unknown job")
    return _jobs[jid]


@app.post("/api/open_saved")
async def open_saved(path: str = ""):
    folder = Path(path) if path and Path(path).resolve().is_relative_to(config.SAVE_DIR.resolve()) else config.SAVE_DIR
    if sys.platform.startswith("win"):
        os.startfile(str(folder))  # noqa: S606 - opens Explorer on our own folder
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(folder)])
    else:
        subprocess.Popen(["xdg-open", str(folder)])
    return {"path": str(folder)}


# -------------------------------------------------------------- favourites

def _fav_out(f: dict) -> dict:
    if f.get("local_thumb"):
        f = {**f, "thumb": f"/fav_thumb/{f['local_thumb']}"}
    return f


@app.get("/api/favorites")
async def api_favorites():
    return [_fav_out(f) for f in storage.favorites()]


class FavIn(BaseModel):
    post: dict
    board: str = ""


@app.post("/api/favorites")
async def api_add_favorite(body: FavIn):
    p = dict(body.post)
    thumb = None
    shown = sources.served(f"{p.get('source')}:{p.get('id')}")
    if shown is not None:                       # what the app itself showed is authoritative, not the request
        p["rating"], p["tags"] = shown[0], sorted(shown[1])
        own = sources.served_urls(f"{p.get('source')}:{p.get('id')}")
        for k in ("preview_url", "grid_url", "sample_url", "file_url"):
            if p.get(k) and p[k] not in own:
                p[k] = ""
    src = p.get("grid_url") or p.get("preview_url") or p.get("sample_url")
    if src and images.allowed_host(src):
        try:   # keep a local copy: some sites' image links expire
            data, ctype = await images.thumb(client, src)
            thumb = data if ctype == "image/jpeg" else images.resize_jpeg(data, 480)
        except Exception:  # noqa: BLE001 - keep the favourite even without a thumbnail
            thumb = None
    return _fav_out(storage.add_favorite(p, thumb, body.board))


class BoardIn(BaseModel):
    key: str | None = None      # move one favourite to `board`
    old: str | None = None      # or rename board `old` to `board` ("" = delete the board)
    board: str = ""


@app.post("/api/favorites/board")
async def api_fav_board(body: BoardIn):
    if body.key:
        storage.set_board(body.key, body.board)
    elif body.old is not None:
        storage.rename_board(body.old, body.board)
    return {"ok": True}


@app.delete("/api/favorites")
async def api_remove_favorite(key: str):
    storage.remove_favorite(key)
    return {"ok": True}


@app.get("/fav_thumb/{name}")
async def fav_thumb(name: str):
    path = (storage.THUMB_DIR / name).resolve()
    if not path.is_relative_to(storage.THUMB_DIR.resolve()) or not path.exists():
        raise HTTPException(404, "missing")
    return FileResponse(path, headers={"Cache-Control": "max-age=86400"})


# ----------------------------------------------------------------- follows

def result_key(p: dict) -> str:
    return p.get("md5") or f"{p.get('source')}:{p.get('id')}"


def _follow_out(f: dict) -> dict:
    return {k: f[k] for k in ("id", "label", "tags", "exclude", "nsfw", "no_ai", "new", "new_keys", "checked") if k in f}


@app.get("/api/follows")
async def api_follows():
    return [_follow_out(f) for f in storage.follows()]


class FollowIn(BaseModel):
    tags: list[str]
    exclude: list[str] = []
    nsfw: bool = False
    no_ai: bool = False
    label: str = ""


async def check_follow(f: dict) -> dict:
    try:
        res = await run_search(SearchIn(tags=f["tags"], exclude=f.get("exclude") or [], nsfw=f["nsfw"],
                                        no_ai=f["no_ai"], dedupe=False, mode="newest", hide_low=False))
        keys = [result_key(p) for p in res["results"] if not p.get("close")] if not res.get("relaxed") else []
    except HTTPException:
        keys = []
    return storage.update_follow(f["id"], keys) or f


@app.post("/api/follows")
async def api_add_follow(body: FollowIn):
    f = storage.add_follow([t.lower() for t in body.tags], body.nsfw, body.no_ai, body.label,
                           [t.lower() for t in body.exclude])
    return _follow_out(await check_follow(f))


@app.delete("/api/follows/{fid}")
async def api_remove_follow(fid: str):
    storage.remove_follow(fid)
    return {"ok": True}


@app.post("/api/follows/check")
async def api_check_follows():
    out = []
    for f in storage.follows():      # one at a time: be gentle with the sites
        out.append(_follow_out(await check_follow(f)))
    return out


@app.post("/api/follows/{fid}/seen")
async def api_follow_seen(fid: str):
    storage.mark_follow_seen(fid)
    return {"ok": True}


# ------------------------------------------------------- strict AI detection

@app.get("/api/ai/status")
async def api_ai_status():
    return {"installed": aidetect.installed(), "ready": aidetect.ready(), **aidetect.state}


@app.post("/api/ai/install")
async def api_ai_install():
    if not aidetect.state["installing"]:
        threading.Thread(target=aidetect.install, daemon=True).start()
    return {"started": True}


_ai_scores: dict[str, float | None] = {}


class ScoreIn(BaseModel):
    items: list[dict]     # [{key, url}]


@app.post("/api/ai/score")
async def api_ai_score(body: ScoreIn):
    if not aidetect.installed():
        raise HTTPException(400, "Strict AI detection isn't installed (Settings).")
    items = [i for i in body.items[:60] if images.allowed_host(i.get("url", ""))]
    todo = [i for i in items if i["url"] not in _ai_scores]

    async def get(i):
        try:
            return (await images.fetch(client, i["url"]))[0]
        except Exception:  # noqa: BLE001
            return b""
    datas = await asyncio.gather(*[get(i) for i in todo])
    if todo:
        scores = await asyncio.to_thread(aidetect.score, list(datas))
        for i, s in zip(todo, scores):
            _ai_scores[i["url"]] = s
    return {i["key"]: _ai_scores.get(i["url"]) for i in items}


# ---------------------------------------------------------------- settings

@app.get("/api/settings")
async def get_settings(request: Request):
    s = config.public(config.load())
    s["source_names"] = {k: v.name for k, v in sources.ALL.items()}
    s["source_info"] = {k: {"group": v.group, "sfw_only": v.sfw_only or v.keyword, "nsfw_only": v.nsfw_only,
                            "beta": v.beta, "video": v.has_video, "needs": list(search.NEEDS_KEY.get(k, ()))}
                        for k, v in sources.ALL.items()}
    for c in sources_more.custom_keys():
        s["source_names"][c] = sources.ALL[c].name
        s["source_info"][c] = {"group": "Custom boards", "sfw_only": False, "nsfw_only": False, "beta": True,
                               "video": False, "needs": []}
    for k, v in sources.ALL.items():
        s["source_info"][k]["docs"] = v.docs
        s["source_info"][k]["general"] = v.general
    s["save_dir"] = str(config.SAVE_DIR)
    s["profile_dir"] = "" if not is_local(request) else str(config.PROFILE_DIR)
    s["vault_state"] = config.VAULT.state()
    s["profile_state"] = config.PROFILE_STATUS["state"]
    s["profile_warning"] = config.PROFILE_STATUS.get("reason", "")
    s["remote"] = not is_local(request)
    port = request.url.port or 7870
    s["lan_active"] = bool(os.environ.get("PUPPYTRINITY_LAN_ACTIVE"))
    s["lan_urls"] = lan_addresses(port) if s["lan_active"] else []
    s["lan_firewall_status"] = os.environ.get("PUPPYTRINITY_LAN_FIREWALL_STATUS", "unknown")
    s["lan_firewall_command"] = (f'netsh advfirewall firewall add rule name=PUPPYTRINITY-Phone-Access-{port} '
                                  f'dir=in action=allow protocol=TCP localport={port} '
                                  f'profile=private remoteip=localsubnet')
    return s


@app.post("/api/settings")
async def set_settings(body: dict):
    clean = {k: v for k, v in body.items() if k == "sources" or isinstance(v, str)}
    for k in list(clean):   # an empty secret field means "keep the saved one"
        if credentials.is_secret(k) and clean[k] == "":
            clean.pop(k)
    for k in body.get("clear") or []:      # explicit removal of a saved credential
        if isinstance(k, str) and credentials.is_credential(k):
            clean[k] = ""
    saved_settings = config.load()
    candidate_password = clean.get("lan_password") or saved_settings.get("lan_password", "")
    if clean.get("lan_password") and len(clean["lan_password"]) < 10:
        raise HTTPException(400, "Use a phone access password of at least 10 characters.")
    if clean.get("lan_enabled") == "1" and len(candidate_password) < 10:
        raise HTTPException(400, "Set a phone access password of at least 10 characters before enabling phone access.")
    problems = []
    if "custom_boards" in clean:
        try:
            specs = json.loads(clean["custom_boards"]) if clean["custom_boards"].strip() else []
            problems = sources_more.register_custom(specs if isinstance(specs, list) else [])
        except ValueError:
            raise HTTPException(400, "Custom boards must be a JSON list like "
                                '[{"key": "mysite", "name": "My site", "family": "moebooru", "url": "https://example.org"}]') from None
        if problems:
            raise HTTPException(400, "; ".join(problems))
    try:
        return config.public(config.save(clean))
    except vault.VaultLocked as e:
        raise HTTPException(423, str(e)) from None


@app.exception_handler(Exception)
async def errors(request, exc):
    return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)


class OpenIn(BaseModel):
    url: str


@app.post("/api/open")
async def api_open(body: OpenIn):
    """Open a link in the system browser (the app window itself stays on the app)."""
    if not body.url.startswith(("https://", "http://")):
        raise HTTPException(400, "only web links")
    import webbrowser
    webbrowser.open(body.url)
    return {"ok": True}


# ------------------------------------------------------------------- pixiv

@app.post("/api/pixiv/start")
async def pixiv_start():
    """Open Pixiv's login page in the user's browser (PKCE flow)."""
    import webbrowser
    url = pixiv.start_login()
    webbrowser.open(url)
    return {"url": url}


class PixivIn(BaseModel):
    text: str


@app.post("/api/pixiv/finish")
async def pixiv_finish(body: PixivIn):
    try:
        res = await pixiv.finish_login(client, body.text)
    except pixiv.PixivError as e:
        raise HTTPException(400, str(e)) from None
    config.save({"pixiv_refresh_token": res["refresh_token"], "pixiv_user": res["user"]})
    return {"user": res["user"]}


@app.post("/api/pixiv/token")
async def pixiv_token(body: PixivIn):
    """Alternative: paste a refresh token obtained elsewhere (e.g. gppt)."""
    token = body.text.strip()
    try:
        await pixiv.access_token(client, token)
    except (pixiv.PixivError, httpx.HTTPError, ValueError):
        raise HTTPException(400, "Pixiv didn't accept that refresh token.") from None
    config.save({"pixiv_refresh_token": token, "pixiv_user": "(token)"})
    return {"user": "(token)"}


@app.post("/api/pixiv/disconnect")
async def pixiv_disconnect():
    config.save({"pixiv_refresh_token": "", "pixiv_user": ""})
    return {"ok": True}


# ------------------------------------------------------------ site health

HEALTH_QUERY = {"zerochan": ["Hatsune Miku"], "pixiv": ["初音ミク"]}


@app.get("/api/health")
async def api_health():
    """Run a tiny search on every site and report what works (and why not)."""
    settings = config.load()

    async def check(key, cls):
        src = cls(settings)
        src.fresh = True                       # a health check must really ask the site
        need = search.NEEDS_KEY.get(key)
        if need and not all(settings.get(k) for k in need):
            return {"key": key, "name": cls.name, "status": "needs_key",
                    "detail": "Connect your account" if key == "pixiv" else "Add a free API key"}
        tags = getattr(cls, "health_tags", None) or HEALTH_QUERY.get(key, ["hatsune_miku"])
        if cls.keyword:
            tags = [sources.keyword(t) for t in tags]
        rating = src.rating_tag(cls.nsfw_only)
        t0 = time.time()
        try:
            posts = await asyncio.wait_for(src.fetch(client, tags + ([rating] if rating else []), 1,
                                                     cls.nsfw_only), 25)
        except asyncio.TimeoutError:
            return {"key": key, "name": cls.name, "status": "error", "detail": "No answer within 25 s"}
        except sources.SourceError as e:
            msg = str(e)
            status = ("blocked" if "Cloudflare" in msg else "rate_limited" if "rate" in msg
                      else "needs_key" if "key" in msg else "error")
            return {"key": key, "name": cls.name, "status": status, "detail": msg.split(": ", 1)[-1]}
        except Exception as e:  # noqa: BLE001
            config.log_exception(f"testing {cls.name}")
            return {"key": key, "name": cls.name, "status": "error",
                    "detail": f"{type(e).__name__}: {config.scrub(str(e))[:90]} (details in errors.log)"}
        net.ok(key)                            # works again: lift any pause
        return {"key": key, "name": cls.name + (" (beta)" if cls.beta else ""), "status": "ok" if posts else "empty",
                "detail": f"{len(posts)} results in {time.time() - t0:.1f} s"}

    return await asyncio.gather(*[check(k, c) for k, c in sources.ALL.items()])


# ---------------------------------------------------------- more like this
# Generic or bookkeeping tags say nothing about what the picture looks like.
_SIMILAR_SKIP = re.compile(
    r"^(\d+(girl|boy|other)s?|solo|multiple_.*|highres|absurdres|lowres|incredibly_absurdres|commentary.*|"
    r".*_commentary|translat.*|.*_request|bad_.*|md5_mismatch|official_art|tagme|artist_name|signature|"
    r"twitter_username|watermark|web_address|dated|copyright_name|character_name|simple_background|"
    r"white_background|looking_at_viewer|.*_text|.*_username|virtual_youtuber|original|ai-generated|"
    r"rating:.*|animated|video|sound|.*_redraw|third-party_.*|non-web_source|paid_reward.*|patreon_.*)$")


class SimilarIn(BaseModel):
    post: dict
    current: list[str] = []     # the search it came from: its character is the one you care about
    nsfw: bool = False
    no_ai: bool = False


@app.post("/api/similar")
async def api_similar(body: SimilarIn):
    """Tags for "More like this": the main character (or series), plus the two most distinctive
    content tags. Distinctive = fewest posts, but common enough to still find plenty of images."""
    return {"tags": await _similar_tags(body.post, body.current)}


async def _similar_tags(p: dict, current: list[str]) -> list[dict]:
    chars, series = list(p.get("characters") or []), list(p.get("copyrights") or [])
    named = set(chars) | set(series) | set(p.get("artists") or [])
    general = [t for t in (p.get("tags") or []) if t not in named and not _SIMILAR_SKIP.match(t)]
    info = await tags.lookup(client, general[:80]) if general else {}
    # sites without tag categories (Yande.re, Konachan...): learn them from Danbooru's tag list
    if not chars:
        chars = sorted((i["name"] for i in info.values() if i["category"] == "character"),
                       key=lambda n: -info[n]["count"] if n in info else 0)
    if not series:
        series = [i["name"] for i in info.values() if i["category"] == "copyright"]
    cur = set(current)
    chars = sorted(chars, key=lambda c: c not in cur)        # stable: searched-for character first
    series = sorted(series, key=lambda c: c not in cur)
    gen = [i for i in info.values() if i["category"] == "general"]
    picks = sorted((i for i in gen if 3000 <= i["count"] <= 400_000), key=lambda i: i["count"])
    if len(picks) < 2:   # few tags: accept rarer ones
        picks += sorted((i for i in gen if 500 <= i["count"] < 3000), key=lambda i: -i["count"])
    out = []
    if chars:
        out.append({"name": chars[0], "category": "character"})
    elif series:
        out.append({"name": series[0], "category": "copyright"})
    for i in picks[:2]:
        out.append({"name": i["name"], "category": "general", "count": i["count"]})
    if not out and p.get("artists"):
        out.append({"name": p["artists"][0], "category": "artist"})
    return out


# ------------------------------------------------------- visual "similar look"

@app.get("/api/visual/status")
async def api_visual_status():
    return {"installed": visual.installed(), "ready": visual.ready(), **visual.state}


@app.post("/api/visual/install")
async def api_visual_install():
    if not visual.state["installing"]:
        threading.Thread(target=visual.install, daemon=True).start()
    return {"ok": True}


VISUAL_POOL = 160     # candidates compared per "Similar look"


@app.post("/api/visual/similar")
async def api_visual_similar(body: SimilarIn):
    """Pictures that look like this one: candidates come from a search for its character
    (or series/artist), then the image model ranks them by how alike they look."""
    if not visual.installed():
        raise HTTPException(400, "Install 'Similar look' in Settings first.")
    p = body.post
    seed_url = p.get("grid_url") or p.get("preview_url") or ""
    if not images.allowed_host(seed_url):
        raise HTTPException(400, "Can't read this picture.")
    picks = await _similar_tags(p, body.current)
    if not picks:
        raise HTTPException(400, "This picture has too few tags to find candidates.")
    query = [picks[0]["name"]]                     # wide pool: the character/series only
    try:
        safety.check_query(" ".join(query), body.nsfw)
    except safety.Blocked as e:
        raise HTTPException(400, str(e)) from None
    settings = config.load()
    enabled = [k for k, on in settings["sources"].items() if on]
    info = await tags.lookup(client, query)
    sess = await search.new_session(client, query, info, body.nsfw, body.no_ai, settings, enabled,
                                    dedupe=False, mode="best", hide_low=True)
    pool: list[dict] = []
    for _ in range(4):
        r = await search.next_batch(client, sess)
        pool += [x for x in r["results"] if not x.get("is_video")]
        if len(pool) >= VISUAL_POOL or r["done"]:
            break
    seed_key = f"{p.get('source')}:{p.get('id')}"
    pool = [x for x in pool if f"{x['source']}:{x['id']}" != seed_key][:VISUAL_POOL]
    sem = asyncio.Semaphore(12)

    async def get(url):
        if not url or not images.allowed_host(url):
            return None
        async with sem:
            try:
                return url, (await images.thumb(client, url))[0]
            except Exception:  # noqa: BLE001 - unavailable image: skip
                return None
    got = [g for g in await asyncio.gather(*[get(u) for u in
                                              [seed_url] + [x.get("grid_url") or x.get("preview_url") for x in pool]]) if g]
    vecs = await asyncio.to_thread(visual.embed, got)
    seed = vecs.get(seed_url)
    if seed is None:
        raise HTTPException(400, "Couldn't read this picture.")
    scored = []
    for x in pool:
        v = vecs.get(x.get("grid_url") or x.get("preview_url"))
        if v is not None:
            scored.append((visual.similarity(seed, v), x, v))
    scored.sort(key=lambda t: -t[0])
    out, kept = [], []
    for sim, x, v in scored:
        if sim > 0.96:              # the same picture again (another copy or size)
            continue
        if any(visual.similarity(v, k) > 0.96 for k in kept):
            continue
        kept.append(v)
        out.append({**x, "visual": round(sim, 3)})
        if len(out) >= 60:
            break
    return {"results": out, "query": query, "compared": len(scored)}


# ------------------------------------------------------------- taste / refine

class FeedbackIn(BaseModel):
    kind: str                   # like ("show more like this") / dislike ("show fewer") / open (looked at it a while)
    post: dict
    dwell: float | None = None  # seconds spent looking (open): very short views are ignored


@app.post("/api/feedback")
async def api_feedback(body: FeedbackIn):
    if body.kind not in ("open", "dislike", "like"):
        raise HTTPException(400, "unknown feedback")
    if str(config.load().get("personalize", "1")) == "1":
        prefs.record(body.kind, body.post, body.dwell)
    return {"ok": True}


class PrefsResetIn(BaseModel):
    character: str | None = None      # only this character's learned taste; None = everything


@app.post("/api/prefs/reset")
async def api_prefs_reset(body: PrefsResetIn | None = None):
    prefs.reset(body.character if body else None)
    return {"ok": True}


@app.get("/api/semantic/status")
async def api_semantic_status():
    return {"installed": semantic.installed(), "ready": semantic._sess is not None, **semantic.state}


@app.post("/api/semantic/install")
async def api_semantic_install():
    if not semantic.state["installing"]:
        threading.Thread(target=semantic.install, daemon=True).start()
    return {"ok": True}


@app.get("/api/presets")
async def api_presets():
    """Character presets (e.g. Mimi) for the quick-start buttons."""
    return {"presets": characters.public(), "default": config.load().get("default_character") or ""}


@app.get("/api/ranking/modes")
async def api_ranking_modes():
    return {"modes": ranking.MODE_INFO, "default": "match"}


_SUGGESTIVE = re.compile(r"breast|nipple|cleavage|panties|panty|underwear|lingerie|bra\b|nude|naked|sex|"
                         r"ass\b|butt|crotch|groin|cameltoe|navel|midriff|swimsuit|bikini|lewd|ecchi|"
                         r"bondage|spread|topless|bottomless|see-through|wet_clothes|pantyhose|thighs?\b")


# What someone looks like isn't a refinement; what they're doing, where, and in what is.
_APPEARANCE = re.compile(
    r"^(.*_hair|.*_eyes|.*bangs|sidelocks|ahoge|.*braid.*|ponytail|twintails|hair_.*|.*_ears|.*earrings|"
    r".*_mouth|.*_sleeves|eyelashes|.*eyebrows.*|.*_skin|lips|teeth|fang|.*_pupils|mole.*|freckles|parted_.*|"
    r"blush|multiple_girls|multiple_boys|1girl|1boy|holding|standing|looking_.*|upper_body|cowboy_shot|"
    r"full_body|portrait|.*_focus|jewelry|necklace|bow|ribbon|hairband|hairclip|hair_ornament|choker|"
    r"collarbone|bare_shoulders|closed_eyes|teeth|tongue.*|:d|:o|;d|simple_background|gradient_background|"
    r"long_sleeves|short_sleeves|white_shirt|shirt|skirt|thighhighs|gloves|boots|socks|pants|shorts|"
    r"necktie|detached_.*|capelet|.*_capelet|belt|jacket|coat|hood|scarf)$")
_THEMES = set("""smile sitting lying sleeping eating drinking reading crying laughing running flying dancing singing
fighting hug kiss holding_hands scenery outdoors indoors night day sunset sky starry_sky rain snow cloud cloudy_sky
blue_sky beach ocean water forest tree flower cherry_blossoms field grass city building cafe food cake cat dog bird
dragon sword weapon staff magic book umbrella guitar microphone headphones instrument holding_instrument school_uniform
maid kimono armor dress white_dress wedding_dress christmas halloween new_year summer winter autumn chibi cosplay
couple yuri crossover close-up night_sky moon fireworks festival shrine library classroom bedroom bed window train
car rooftop bench mountain river lake snowing sunlight light_rays wind petals butterfly bubble tea cup coffee
ice_cream umbrella_holding sketch painting music concert stage idol gaming video_game phone selfie""".split())


@app.get("/api/related")
async def api_related(tag_list: str = Query("", alias="tags"), nsfw: bool = False, exclude: str = ""):
    """Refine chips: tags that often go with this search (Pinterest-style), plus a series'
    main characters when the search is a series."""
    query = [t for t in tag_list.split(",") if t][:4]
    if not query:
        return {"tags": [], "characters": []}
    skip = set(query) | set(t for t in exclude.split(",") if t)
    info = await tags.lookup(client, query)
    # useful refinements split the results into groups: tags on ~3-45% of them. Tags on nearly
    # all (pointy_ears for Frieren) are just what the character looks like.
    rel = [t for t in await tags.related(client, query, "general", 80)
           if 0.02 <= t.get("freq", 0) <= 0.45 and not _APPEARANCE.match(t["name"])]
    rel.sort(key=lambda t: (t["name"] not in _THEMES, -t["freq"]))     # scenes/activities first
    chars = []
    if any((info.get(t) or {}).get("category") == "copyright" for t in query) and \
            not any((info.get(t) or {}).get("category") == "character" for t in query):
        chars = await tags.related(client, query, "character", 10)
    boring = re.compile(r"^(\d+(girl|boy)s?|solo|highres|absurdres|commentary.*|.*_commentary|translat.*|"
                        r"looking_at_viewer|simple_background|white_background|tagme|original)$")

    def ok(t):
        if t["name"] in skip or boring.match(t["name"]):
            return False
        if not nsfw and _SUGGESTIVE.search(t["name"]):
            return False              # SFW mode: don't suggest adult-leaning refinements
        try:
            safety.check_query(t["name"].replace("_", " "), nsfw)
        except safety.Blocked:
            return False
        return True
    return {"tags": [t for t in rel if ok(t)][:12], "characters": [t for t in chars if ok(t)][:8]}


_routes()
