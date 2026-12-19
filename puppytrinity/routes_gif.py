"""GIF maker endpoints (/api/gif/...)."""
from __future__ import annotations

import asyncio
import re
import threading
import time

import httpx
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from . import animate, config, images, safety, sources, storage

router = APIRouter()
MAX_BYTES = 40 * 1024 * 1024


def _client() -> httpx.AsyncClient:
    from . import server
    return server.client


def _job(jid: str) -> "animate.Job":
    job = animate.get(jid)
    if not job:
        raise HTTPException(404, "That GIF session has expired: open the picture again.")
    return job


@router.get("/api/gif/status")
async def gif_status():
    return {"installed": animate.libs_ok() and animate.installed(), "tagger": animate.tagger_installed(),
            **animate.state}


class InstallIn(BaseModel):
    tagger: bool = False


@router.post("/api/gif/install")
async def gif_install(body: InstallIn):
    if not animate.state["installing"]:
        threading.Thread(target=animate.install, args=(body.tagger,), daemon=True).start()
    return {"ok": True}


async def _download(url: str, allow) -> bytes:
    try:
        r = await images.safe_get(_client(), url, allow=allow, stream=True, timeout=40)
        try:
            r.raise_for_status()
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > MAX_BYTES:
                    raise HTTPException(400, "Image is too large (max 40 MB).")
            return bytes(buf)
        finally:
            await r.aclose()
    except images.Blocked:
        raise HTTPException(400, "That address can't be used.") from None
    except httpx.HTTPError as e:
        raise HTTPException(400, f"Couldn't download the picture ({type(e).__name__}).") from None


def resolve_board(key: str, url: str):
    """(rating, tags) a picture may be trusted with, or None. A search-result/favourite key lends its tags only to
    that post's OWN picture URLs: any other URL, even on an approved image host, gets no trust and the request is
    refused as a mismatch, so a safe-looking post can't vouch for someone else's image."""
    board = sources.served_for_url(key, url)
    if board is not None:
        return board
    if sources.served(key) is not None:
        raise HTTPException(400, "That picture doesn't belong to that post.")
    fav = next((f for f in storage.favorites() if f.get("key") == key), None)   # a favourite from an earlier session
    if fav:
        own = {fav.get(k) for k in ("preview_url", "grid_url", "sample_url", "file_url")} - {None, ""}
        if url in own:
            return (fav.get("rating") or "q", frozenset(fav.get("tags") or []))
        raise HTTPException(400, "That picture doesn't belong to that favourite.")
    return None                       # unknown key: treated like any pasted link (no borrowed trust)


@router.post("/api/gif/open")
async def gif_open(file: UploadFile | None = File(None), url: str = Form(""), key: str = Form(""),
                   nsfw: bool = Form(False)):
    """Start a GIF from a feed/favourite picture (key + url), a pasted link, or a file."""
    if not animate.installed():
        raise HTTPException(409, "needs-install")
    board = None
    source = {"kind": "upload"}
    if key and file is None:
        board = resolve_board(key, url)
        source = {"kind": "post", "key": key, "url": url}
    if file is not None:
        data = await file.read()
        if len(data) > MAX_BYTES:
            raise HTTPException(400, "Image is too large (max 40 MB).")
        board = None
    elif url:
        if not url.startswith(("https://", "http://")):
            raise HTTPException(400, "Only web links (http/https).")
        # board pictures come from the image sites; any other link must be a public address
        data = await _download(url, images.allowed_host if board else images.is_public)
        if board is None:
            source = {"kind": "link", "url": url}
    else:
        raise HTTPException(400, "Pick a picture: Animate on a result, drop a file, or paste a link.")
    try:
        job = await asyncio.to_thread(animate.open_image, data, nsfw, board, source)
    except animate.NeedsTagger:
        raise HTTPException(409, "needs-tagger") from None
    except safety.Blocked as e:
        raise HTTPException(400, str(e)) from None
    except OSError:
        raise HTTPException(400, "That file isn't a picture I can read.") from None
    return job.info()


@router.get("/api/gif/{jid}/image")
async def gif_image(jid: str):
    """The picture for the editor (shrunk), JPEG."""
    import io
    from PIL import Image
    job = _job(jid)
    im = Image.fromarray(job.rgb)
    im.thumbnail((1280, 1280))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return Response(buf.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/api/gif/{jid}/mask")
async def gif_mask(jid: str):
    import io
    import numpy as np
    from PIL import Image
    job = _job(jid)
    m = (np.clip(job.mask if job.mask is not None else np.zeros(job.rgb.shape[:2]), 0, 1) * 255).astype(np.uint8)
    im = Image.fromarray(m)
    im.thumbnail((1280, 1280))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/api/gif/{jid}/region")
async def gif_region(jid: str, file: UploadFile = File(...)):
    job = _job(jid)
    data = await file.read()
    await asyncio.to_thread(animate.set_region, job, data)
    return job.info()


class TextIn(BaseModel):
    text: str
    nsfw: bool = False
    first: bool = False


def _model_ask():
    """The local agent model's JSON helper, if it's installed and running (else None)."""
    try:
        from . import agent
        return agent.brain.ask_json if agent.brain.ready() else None
    except Exception:  # noqa: BLE001
        return None


@router.post("/api/gif/{jid}/text")
async def gif_text(jid: str, body: TextIn):
    """A description ("snow at night, hair blowing") or feedback ("hair moves more", "no zoom")."""
    from .animate import plan
    job = _job(jid)
    text = body.text.strip()[:500]
    if not text:
        raise HTTPException(400, "Say what should move, or what to change.")
    try:
        safety.check_query(text, body.nsfw)
    except safety.Blocked as e:
        raise HTTPException(400, str(e)) from None
    # the plain-word rules are exact about "less", "no", "slower"; the local model only steps in
    # when they find nothing to change (unusual wording)
    used = "rules"
    result = plan.apply_text(job.params, text, body.first)
    ask = _model_ask()
    if not result[1] and ask:
        by_model = await asyncio.to_thread(plan.apply_with_model, job.params, text, ask, body.first)
        if by_model and by_model[1]:
            result, used = by_model, "model"
    job.params, notes = result
    job.snapshot(text, notes)
    e = job.params["effects"]
    needs = [animate_label(k) for k in ("sway", "ripple") if e[k]["on"] and not job.info()["has_region"]]
    return {**job.info(), "notes": notes or ["Nothing to change: try naming an effect, e.g. 'more snow'"],
            "needs_region": needs, "used": used}


def animate_label(k: str) -> str:
    from .animate import engine
    return engine.EFFECTS[k]["label"]


class ParamsIn(BaseModel):
    params: dict


@router.post("/api/gif/{jid}/params")
async def gif_params(jid: str, body: ParamsIn):
    from .animate import engine
    job = _job(jid)
    job.params = engine.clean_params(body.params)
    if not job.versions or job.versions[-1]["text"] != "adjusted":
        job.snapshot("adjusted", ["Adjusted by hand"])
    else:
        job.versions[-1]["params"] = job.params      # one version per round of slider changes
    return job.info()


@router.post("/api/gif/{jid}/undo")
async def gif_undo(jid: str):
    import copy
    job = _job(jid)
    if len(job.versions) > 1:
        job.versions.pop()
        job.params = copy.deepcopy(job.versions[-1]["params"])
    return job.info()


@router.post("/api/gif/{jid}/version/{n}")
async def gif_version(jid: str, n: int):
    import copy
    job = _job(jid)
    v = next((x for x in job.versions if x["n"] == n), None)
    if not v:
        raise HTTPException(404, "No such version.")
    job.params = copy.deepcopy(v["params"])
    job.snapshot(f"back to version {n}", [f"Restored version {n}"])
    return job.info()


_progress: dict[str, tuple[int, int, str]] = {}


@router.get("/api/gif/{jid}/progress")
async def gif_progress(jid: str):
    done, total, what = _progress.get(jid, (0, 0, ""))
    return {"done": done, "total": total, "what": what}


@router.post("/api/gif/{jid}/preview")
async def gif_preview(jid: str):
    """A quick look: 480 px, true 50 fps, as a video (renders in a few seconds)."""
    job = _job(jid)
    job.preview_n += 1
    name = f"preview_{job.preview_n}.mp4"
    def prog(i, n):
        _progress[jid] = (i, n, "preview")
    try:
        info = await asyncio.to_thread(animate.render, job, "mp4", 50, 480, "fast", job.dir / name, prog)
    finally:
        _progress.pop(jid, None)
    # tidy up older previews only now: one may still be playing or being written a moment ago
    for old in job.dir.glob("preview_*.mp4"):
        try:
            if int(old.stem.split("_")[1]) < job.preview_n - 1:
                old.unlink(missing_ok=True)
        except (ValueError, IndexError, OSError):
            pass
    return {**info, "url": f"/api/gif/{jid}/file/{name}"}


class ExportIn(BaseModel):
    format: str = "gif"
    fps: int = 50
    size: int = 720


@router.post("/api/gif/{jid}/export")
async def gif_export(jid: str, body: ExportIn):
    job = _job(jid)
    fmt = body.format if body.format in ("gif", "mp4", "webp") else "gif"
    size = min(1920, max(240, body.size))
    fps = min(60, max(10, body.fps))
    animate.OUT_DIR.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", (job.source.get("key") or "upload").replace(":", "_"))[:60]
    name = f"{stem}_{time.strftime('%Y%m%d-%H%M%S')}.{fmt}"
    path = animate.OUT_DIR / name
    def prog(i, n):
        _progress[jid] = (i, n, "export")
    try:
        info = await asyncio.to_thread(animate.render, job, fmt, fps, size, "high", path, prog)
    finally:
        _progress.pop(jid, None)
    return {**info, "name": name, "path": str(path), "url": f"/api/gif/out/{name}", "format": fmt}


@router.get("/api/gif/{jid}/file/{name}")
async def gif_file(jid: str, name: str):
    job = _job(jid)
    path = (job.dir / name).resolve()
    if not path.is_relative_to(job.dir.resolve()) or not path.exists():
        raise HTTPException(404, "Not found")
    return FileResponse(path, headers={"Cache-Control": "no-store"})


@router.get("/api/gif/out/{name}")
async def gif_out(name: str, download: bool = False):
    base = animate.OUT_DIR.resolve()
    path = (animate.OUT_DIR / name).resolve()
    if not path.is_relative_to(base) or not path.exists():
        raise HTTPException(404, "Not found")
    return FileResponse(path, filename=name if download else None, headers={"Cache-Control": "no-store"})
