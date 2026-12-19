"""Image generation endpoints (/api/generate/...). Local-only: they use this PC's GPU and disk."""
from __future__ import annotations

import io

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image
from pydantic import BaseModel, Field

from . import characters, config, images, safety, sources
from .generate import engine, guard, hardware, library, local, models, setup
from .generate.base import Ref, Request

router = APIRouter()
MAX_UPLOAD = library.MAX_REF_BYTES


def _client():
    from . import server
    return server.client


def _load_ref(rid: str, weight: float = 1.0) -> Ref:
    p, m = library.ref_path(rid), library.ref_meta(rid)
    if not p or not m:
        raise HTTPException(404, "A reference picture is missing: add it again.")
    try:
        im = Image.open(p)
        im.load()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "A reference picture can't be read.") from None
    return Ref(rid, im, m.get("origin", "upload"), weight)


def _search_ok(meta: dict | None) -> bool:
    """A search-result reference counts as safe for adult mode only if its stored tags pass the usual filters."""
    info = (meta or {}).get("info") or {}
    tags = set(info.get("tags") or [])
    return bool(tags) and safety.allowed(tags, info.get("rating") or "e", True)


# ---------------------------------------------------------------- status / setup

@router.get("/api/generate/status")
async def status():
    s = config.load()
    root = local.models_dir(s)
    provs = []
    for p in engine.PROVIDERS.values():
        st = p.status(s)
        provs.append({"key": p.key, "label": p.label, "local": p.local, "allow_adult": p.allow_adult,
                      "supports": sorted(p.supports), "sizes": [list(x) for x in p.sizes], "note": p.note, **st})
    hw = hardware.detect(root)
    return {"providers": provs, "hardware": hw,
            "advice": hardware.advise(hw, models.ANIMAGINE.size / 1024 ** 3),
            "models": [{**m.public(), **models.status(root, m)} for m in models.MODELS.values()],
            "models_dir": str(root), "deps_missing": local.deps_missing(),
            "install": setup.state, "presets": characters.public(),
            "defaults": {"steps": 28, "cfg": 5.0, "size": [1024, 1024]},
            "dashscope": {"region": s.get("dashscope_region"), "model": s.get("dashscope_model"),
                          "edit_model": s.get("dashscope_edit_model"), "has_key": bool(s.get("dashscope_api_key"))}}


@router.get("/api/generate/plan")
async def plan(with_references: bool = False):
    keys = [models.ANIMAGINE.key] + ([models.IP_ADAPTER.key] if with_references else [])
    return setup.plan(keys, config.load())


class InstallIn(BaseModel):
    confirm: bool = False
    with_references: bool = False


@router.post("/api/generate/install")
async def install(body: InstallIn):
    if not body.confirm:
        raise HTTPException(400, "Confirm the download first: it is several gigabytes.")
    keys = [models.ANIMAGINE.key] + ([models.IP_ADAPTER.key] if body.with_references else [])
    p = setup.plan(keys, config.load())
    if p["hardware"].get("disk_free_gb") and p["hardware"]["disk_free_gb"] < p["needs_disk_gb"]:
        raise HTTPException(400, f"Not enough free disk space: about {p['needs_disk_gb']} GB needed, "
                                 f"{p['hardware']['disk_free_gb']} GB free on the model drive.")
    if not setup.start(keys, config.load()):
        raise HTTPException(409, "An install is already running.")
    return {"ok": True}


@router.post("/api/generate/install/cancel")
async def install_cancel():
    setup.cancel()
    return {"ok": True}


@router.post("/api/generate/verify")
async def verify(with_references: bool = False):
    import asyncio
    root = local.models_dir(config.load())
    out = {}
    for k in [models.ANIMAGINE.key] + ([models.IP_ADAPTER.key] if with_references else []):
        bad = await asyncio.to_thread(models.verify, root, models.MODELS[k])
        out[k] = {"ok": not bad, "bad_files": bad}
    return out


@router.post("/api/generate/unload")
async def unload():
    engine.PROVIDERS["local"].unload()
    return {"ok": True}


# ---------------------------------------------------------------- generating

class ImageRef(BaseModel):
    kind: str = "ref"            # ref (a stored reference) | generated (a library picture)
    id: str


class GenerateIn(BaseModel):
    provider: str = "local"
    mode: str = "txt2img"        # txt2img | img2img | edit
    prompt: str = Field("", max_length=guard.MAX_PROMPT)
    negative: str = Field("", max_length=guard.MAX_PROMPT)
    preset: str | None = None
    use_preset_refs: bool = False
    width: int = 1024
    height: int = 1024
    steps: int = 28
    cfg: float = 5.0
    seed: int = -1
    n: int = 1
    strength: float = 0.6
    init: ImageRef | None = None
    refs: list[str] = []
    ref_scale: float = 0.6
    adult: bool = False
    adult_confirmed: bool = False
    send_images_remote: bool = False
    parent: str | None = None
    model: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$")   # hosted: model id to reuse


@router.post("/api/generate/run")
async def run(body: GenerateIn):
    prov = engine.PROVIDERS.get(body.provider)
    if prov is None:
        raise HTTPException(400, "Unknown provider.")
    settings = config.load()
    st = prov.status(settings)
    if not st.get("ready"):
        raise HTTPException(409, {"needs": st.get("needs", ""), "message": st.get("message", "Not ready.")})
    mode = body.mode if body.mode in ("txt2img", "img2img", "edit") else "txt2img"
    if mode not in prov.supports:
        hint = (" The local model redraws a whole picture from your prompt ('From a picture'); it can't follow "
                "edit instructions. Use a hosted editing model for that." if mode == "edit" and prov.local else "")
        raise HTTPException(400, f"{prov.label} doesn't do '{mode}'.{hint}")
    if body.preset and not characters.get(body.preset):
        raise HTTPException(400, "Unknown character preset.")

    init = None
    if body.init:
        if body.init.kind == "generated":
            meta = library.ref_from_generated(body.init.id)
            if not meta:
                raise HTTPException(404, "That generated picture no longer exists.")
            init = _load_ref(meta["id"])
        else:
            init = _load_ref(body.init.id)
    if mode in ("img2img", "edit") and init is None:
        raise HTTPException(400, "Choose the picture to change.")
    ids = list(dict.fromkeys(body.refs))
    if body.use_preset_refs and body.preset:
        ids += [i for i in library.preset_refs_all().get(body.preset, []) if i not in ids]
    if ids and "refs" not in prov.supports:
        raise HTTPException(400, f"{prov.label} doesn't take reference pictures.")
    limit = 4 if prov.local else 2
    if len(ids) > limit:
        raise HTTPException(400, f"Use at most {limit} reference pictures with {prov.label}.")
    refs = [_load_ref(i, body.ref_scale) for i in ids]

    # reference/edit pictures leave this PC only with an explicit yes
    outgoing = [r.id for r in ([init] if init else []) + refs]
    if outgoing and not prov.local and not body.send_images_remote:
        return JSONResponse({"needs_consent": True, "images": outgoing,
                             "message": f"{prov.label} is an online service. Sending these {len(outgoing)} picture(s) "
                                        "uploads them to that provider. Confirm to continue."}, status_code=409)

    adult = bool(body.adult)
    try:
        chk = guard.check(body.prompt, body.negative, adult=adult, adult_confirmed=body.adult_confirmed,
                          provider_allows_adult=prov.allow_adult, preset=body.preset,
                          ref_origins=[r.origin for r in ([init] if init else []) + refs],
                          ref_search_ok=[_search_ok(library.ref_meta(r.id)) for r in ([init] if init else []) + refs])
    except guard.Refused as e:
        raise HTTPException(400, str(e)) from None

    req = Request(provider=prov.key, mode=mode, prompt=prov.build_prompt(body.prompt, body.preset),
                  negative=guard.negative_for(prov.build_negative(body.negative), chk.adult),
                  width=body.width, height=body.height, steps=body.steps, cfg=body.cfg, seed=body.seed, n=body.n,
                  strength=body.strength, init=init, refs=refs, ref_scale=body.ref_scale, adult=chk.adult,
                  preset=body.preset, user_prompt=body.prompt, user_negative=body.negative,
                  model="" if prov.local else (body.model or ""), parent=body.parent or (body.init.id if body.init and body.init.kind == "generated" else None))
    if prov.local:
        try:
            local.clamp(req)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, str(e)) from None
    else:
        req.n = max(1, min(req.n, 2))
    m = prov.model_dir(settings) if prov.local else None
    label = (f"animagine-xl-4.0@{models.ANIMAGINE.revision[:8]}" if m and not settings.get("generate_local_model_dir")
             else (m.name if m else prov.label))
    job = engine.start(prov, req, {"settings": settings, "client": _client(), "model_label": label})
    if prov.local and body.model and body.model != label:
        job.warnings.append(f"This picture was first made with {body.model}; this PC now uses {label}, so the result may differ.")
    return {"job": job.id, **job.info()}


@router.get("/api/generate/jobs/{jid}")
async def job_info(jid: str):
    job = engine.get(jid)
    if not job:
        raise HTTPException(404, "Unknown job.")
    return job.info()


@router.post("/api/generate/jobs/{jid}/cancel")
async def job_cancel(jid: str):
    return {"ok": engine.cancel(jid)}


# ---------------------------------------------------------------- library

@router.get("/api/generate/library")
async def lib(limit: int = 60, offset: int = 0):
    return {"items": library.listing(max(1, min(limit, 200)), max(0, offset))}


@router.get("/api/generate/library/{gid}/image")
async def lib_image(gid: str):
    p = library.path(gid)
    if not p:
        raise HTTPException(404, "Not found.")
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/api/generate/library/{gid}")
async def lib_meta(gid: str):
    m = library.get(gid)
    if not m:
        raise HTTPException(404, "Not found.")
    return m


@router.delete("/api/generate/library/{gid}")
async def lib_delete(gid: str):
    return {"ok": library.delete(gid)}


# ---------------------------------------------------------------- reference pictures

@router.get("/api/generate/refs")
async def refs_list():
    return {"items": library.refs(), "presets": library.preset_refs_all()}


@router.get("/api/generate/refs/{rid}/image")
async def ref_image(rid: str):
    p = library.ref_path(rid)
    if not p:
        raise HTTPException(404, "Not found.")
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/api/generate/refs")
async def ref_upload(file: UploadFile = File(...)):
    data = await file.read()
    try:
        return library.add_ref(data, "upload")
    except library.BadImage as e:
        raise HTTPException(400, str(e)) from None


@router.post("/api/generate/refs/from-url")
async def ref_from_url(url: str = Form(...), key: str = Form("")):
    """A picture from a search result (key) or a pasted public link. Search results keep their tags so adult-mode
    checks can use them; pasted links count as 'link' (not trusted for adult generation)."""
    from .routes_gif import _download, resolve_board
    info, origin = {}, "link"
    board = resolve_board(key, url) if key else None      # only this post's own picture may use its tags
    if board is not None:
        origin = "search"
        info = {"tags": sorted(board[1])[:200], "rating": board[0], "key": key}
    if not url.startswith(("https://", "http://")):
        raise HTTPException(400, "Only web links (http/https).")
    nd = next((t for t in (board[1] if board is not None else ()) if t.startswith("license:") and "-nd" in t), "")
    if nd:                                                  # Creative Commons "no derivatives"
        raise HTTPException(400, f"That picture's licence ({nd[8:].upper()}) doesn't allow derivative works, so it "
                                 "can't be used as a starting point or reference.")
    data = await _download(url, images.allowed_host if board is not None else images.is_public)
    try:
        return library.add_ref(data, origin, info)
    except library.BadImage as e:
        raise HTTPException(400, str(e)) from None


class FromLibrary(BaseModel):
    id: str


@router.post("/api/generate/refs/from-library")
async def ref_from_library(body: FromLibrary):
    m = library.ref_from_generated(body.id)
    if not m:
        raise HTTPException(404, "That generated picture no longer exists.")
    return m


@router.delete("/api/generate/refs/{rid}")
async def ref_delete(rid: str):
    return {"ok": library.delete_ref(rid)}


class PresetRefs(BaseModel):
    ids: list[str]


@router.put("/api/generate/presets/{key}/refs")
async def preset_refs(key: str, body: PresetRefs):
    if not characters.get(key):
        raise HTTPException(404, "Unknown character preset.")
    return {"ids": library.set_preset_refs(key, body.ids)}
