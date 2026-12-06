"""Mimify: optional, fully local ComfyUI inpainting bridge.

The user supplies an API-format ComfyUI workflow exported from ComfyUI. No hosted
image API, account, API key, or paid service is used.
"""
from __future__ import annotations

import asyncio
import io
import json
import re
import uuid
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from PIL import Image

from . import config

router = APIRouter()
MAX_BYTES = 20 * 1024 * 1024
DEFAULT_URL = "http://127.0.0.1:8188"
_CFG = config.DATA_DIR / "mimify.json"
_OUT = config.SAVE_DIR / "mimify"
_TIMEOUT = httpx.Timeout(30.0, read=900.0)


def _settings() -> dict:
    try:
        data = json.loads(_CFG.read_text("utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"url": DEFAULT_URL, "workflow": None, "nodes": {
        "image": "", "mask": "", "positive": "", "negative": "", "save": ""
    }}


def _save(data: dict) -> None:
    _CFG.parent.mkdir(parents=True, exist_ok=True)
    tmp = _CFG.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    tmp.replace(_CFG)


def _base_url(value: str) -> str:
    value = (value or DEFAULT_URL).strip().rstrip("/")
    p = urlparse(value)
    # This bridge intentionally talks only to a local ComfyUI process.
    if p.scheme != "http" or p.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(400, "ComfyUI must be running locally at http://127.0.0.1:8188 (not on the internet or LAN).")
    return value


def _node(graph: dict, node_id: str, expected: str) -> dict:
    node = graph.get(str(node_id))
    if not isinstance(node, dict) or node.get("class_type") != expected:
        raise HTTPException(400, f"Workflow node {node_id!r} must be a {expected} node.")
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        raise HTTPException(400, f"Workflow node {node_id!r} has no inputs.")
    return inputs


@router.get("/api/mimify/status")
async def mimify_status():
    cfg = _settings()
    url = _base_url(cfg.get("url", DEFAULT_URL))
    out = {"configured": bool(cfg.get("workflow") and all(cfg.get("nodes", {}).get(k) for k in ("image", "mask", "positive"))),
           "url": url, "connected": False, "comfyui": "Not detected"}
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(url + "/system_stats")
            r.raise_for_status()
            stats = r.json()
            out.update(connected=True, comfyui="Connected", system=stats.get("system", {}))
    except (httpx.HTTPError, ValueError):
        pass
    return out


@router.post("/api/mimify/workflow")
async def mimify_workflow(workflow: UploadFile = File(...), url: str = Form(DEFAULT_URL),
                          nodes: str = Form("{}")):
    """Save an API-format workflow exported from ComfyUI plus the node-ID mapping."""
    raw = await workflow.read()
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(400, "Workflow JSON is too large (max 2 MB).")
    try:
        graph = json.loads(raw)
        mapping = json.loads(nodes)
    except ValueError:
        raise HTTPException(400, "Workflow and node mapping must be valid JSON.") from None
    if not isinstance(graph, dict) or not graph or not isinstance(mapping, dict):
        raise HTTPException(400, "Use a ComfyUI API-format workflow (a JSON object) and a node mapping.")
    for key in ("image", "mask", "positive"):
        if not str(mapping.get(key, "")).strip():
            raise HTTPException(400, f"Node mapping is missing {key!r}.")
    # Validate node IDs and node classes before persisting.
    _node(graph, str(mapping["image"]), "LoadImage")
    _node(graph, str(mapping["mask"]), "LoadImage")
    _node(graph, str(mapping["positive"]), "CLIPTextEncode")
    if mapping.get("negative"):
        _node(graph, str(mapping["negative"]), "CLIPTextEncode")
    _base_url(url)
    _save({"url": url.rstrip("/"), "workflow": graph, "nodes": {k: str(v) for k, v in mapping.items()}})
    return {"ok": True, "configured": True}


async def _upload(c: httpx.AsyncClient, base: str, data: bytes, name: str) -> str:
    files = {"image": (name, data, "image/png")}
    r = await c.post(base + "/upload/image", files=files, data={"overwrite": "true"})
    r.raise_for_status()
    result = r.json()
    if not result.get("name"):
        raise HTTPException(502, "ComfyUI did not return an uploaded filename.")
    return str(result["name"])


@router.post("/api/mimify/generate")
async def mimify_generate(image: UploadFile = File(...), mask: UploadFile = File(...),
                          prompt: str = Form("Mimi, a fluffy dog character, faithfully integrated into the selected character's original pose and composition. Preserve the source image's palette, line weight, shading, texture, lighting and overall visual treatment."),
                          negative: str = Form("blurry, low quality, extra limbs, duplicate character, text, watermark")):
    cfg = _settings()
    if not cfg.get("workflow"):
        raise HTTPException(409, "Add a ComfyUI API workflow in Mimify settings first.")
    base = _base_url(cfg.get("url", DEFAULT_URL))
    nodes = cfg.get("nodes", {})
    source, mask_data = await image.read(), await mask.read()
    if not source or not mask_data or len(source) > MAX_BYTES or len(mask_data) > MAX_BYTES:
        raise HTTPException(400, "Choose source and mask images (each max 20 MB).")
    try:
        with Image.open(io.BytesIO(source)) as im:
            im.verify()
        with Image.open(io.BytesIO(mask_data)) as im:
            im.verify()
    except Exception:
        raise HTTPException(400, "Source and mask must be valid image files.") from None
    # ComfyUI LoadImage exposes MASK from the inverse alpha channel, not RGB
    # brightness. Convert white=replace to that convention.
    try:
        with Image.open(io.BytesIO(mask_data)) as raw_mask:
            gray = raw_mask.convert("L")
            alpha = gray.point(lambda value: 255 - value)
            rgba = Image.new("RGBA", gray.size, (255, 255, 255, 255))
            rgba.putalpha(alpha)
            mask_buf = io.BytesIO()
            rgba.save(mask_buf, format="PNG")
            mask_data = mask_buf.getvalue()
    except Exception:
        raise HTTPException(400, "Could not convert the mask image.") from None
    graph = json.loads(json.dumps(cfg["workflow"]))
    try:
        source_name, mask_name = await _upload_pair(base, source, mask_data)
        _node(graph, nodes["image"], "LoadImage")["image"] = source_name
        _node(graph, nodes["mask"], "LoadImage")["image"] = mask_name
        _node(graph, nodes["positive"], "CLIPTextEncode")["text"] = prompt[:1500]
        if nodes.get("negative"):
            _node(graph, nodes["negative"], "CLIPTextEncode")["text"] = negative[:1000]
        async with httpx.AsyncClient(timeout=_TIMEOUT) as c:
            queued = await c.post(base + "/prompt", json={"prompt": graph, "client_id": uuid.uuid4().hex})
            queued.raise_for_status()
            pid = queued.json().get("prompt_id")
            if not pid:
                raise HTTPException(502, "ComfyUI did not return a prompt ID.")
            entry = None
            for _ in range(900):
                await asyncio.sleep(1)
                hist = await c.get(base + "/history/" + str(pid))
                hist.raise_for_status()
                entry = hist.json().get(pid)
                if entry and entry.get("status", {}).get("completed"):
                    break
            else:
                raise HTTPException(504, "Mimify timed out waiting for ComfyUI. Check its queue.")
            if not entry or entry.get("status", {}).get("status_str") != "success":
                raise HTTPException(502, "ComfyUI could not complete this workflow. Check its console for the node error.")
            outputs = entry.get("outputs") or {}
            images = [im for item in outputs.values() for im in item.get("images", [])]
            if not images:
                raise HTTPException(502, "Workflow finished but produced no image. Add a Save Image node.")
            chosen = images[0]
            result = await c.get(base + "/view", params={"filename": chosen["filename"],
                                  "subfolder": chosen.get("subfolder", ""), "type": chosen.get("type", "output")})
            result.raise_for_status()
    except HTTPException:
        raise
    except httpx.ConnectError:
        raise HTTPException(503, "Can't reach ComfyUI. Start it locally, then try again.") from None
    except httpx.TimeoutException:
        raise HTTPException(504, "ComfyUI took too long to respond.") from None
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"ComfyUI returned HTTP {e.response.status_code}. Check its console and workflow.") from None
    _OUT.mkdir(parents=True, exist_ok=True)
    name = f"mimify_{uuid.uuid4().hex[:10]}.png"
    path = _OUT / name
    path.write_bytes(result.content)
    return {"ok": True, "name": name, "url": f"/api/mimify/file/{name}"}


async def _upload_pair(base: str, source: bytes, mask: bytes) -> tuple[str, str]:
    async with httpx.AsyncClient(timeout=60.0) as c:
        return (await _upload(c, base, source, "mimify_source.png"),
                await _upload(c, base, mask, "mimify_mask.png"))


@router.get("/api/mimify/file/{name}")
async def mimify_file(name: str):
    if not re.fullmatch(r"mimify_[a-f0-9]{10}\.png", name):
        raise HTTPException(404, "Not found")
    path = (_OUT / name).resolve()
    if not path.is_relative_to(_OUT.resolve()) or not path.is_file():
        raise HTTPException(404, "Not found")
    return Response(path.read_bytes(), media_type="image/png", headers={"Cache-Control": "no-store"})
