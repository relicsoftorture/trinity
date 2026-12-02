"""Agent endpoints (/api/agent/...)."""
from __future__ import annotations

import threading

from fastapi import APIRouter
from pydantic import BaseModel

from .agent import brain, core

router = APIRouter()


@router.get("/api/agent/status")
async def agent_status():
    return {"installed": brain.installed(), "enabled": brain.enabled(), "running": brain.running(),
            "size_mb": brain.MODEL[3] + brain.RUNTIME[3] + 55, **{k: v for k, v in brain.state.items()}}


@router.post("/api/agent/install")
async def agent_install():
    if not brain.state["installing"]:
        threading.Thread(target=brain.install, daemon=True).start()
    return {"ok": True}


class ChatIn(BaseModel):
    message: str
    conv: str | None = None
    nsfw: bool = False
    no_ai: bool = False
    sources: list[str] | None = None


@router.post("/api/agent/chat")
async def agent_chat(body: ChatIn):
    from . import server
    return await core.handle(server.client, body.conv, body.message, body.nsfw, body.no_ai, body.sources)


@router.get("/api/agent/step/{cid}")
async def agent_step(cid: str):
    c = core._convs.get(cid)
    return {"step": c.step if c else ""}
