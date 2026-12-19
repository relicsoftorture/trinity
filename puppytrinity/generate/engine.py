"""Runs generation jobs: queue, progress, cancel, and saving results to the library."""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict

from .. import config
from . import library
from .base import Cancelled, GenerationError, Job, Provider, Request
from .comfy import ComfyQwen
from .hosted import DashScope
from .local import LocalAnimagine

PROVIDERS: dict[str, Provider] = {p.key: p for p in (LocalAnimagine(), DashScope(), ComfyQwen())}
JOBS: "OrderedDict[str, Job]" = OrderedDict()
MAX_JOBS = 40
_local_lock: asyncio.Lock | None = None


def get(jid: str) -> Job | None:
    return JOBS.get(jid)


def _meta(req: Request, res, job: Job, model: str, warnings: list[str]) -> dict:
    """What gets stored next to each picture. No keys, no image bytes, only ids."""
    return {"prompt": req.user_prompt, "final_prompt": req.prompt, "negative": req.negative,
            "user_negative": req.user_negative, "provider": req.provider,
            "model": model, "mode": req.mode, "seed": res.seed, "steps": req.steps, "cfg": req.cfg,
            "size": [req.width, req.height], "strength": req.strength if req.init else None, "preset": req.preset,
            "adult": req.adult, "init": req.init.id if req.init else None,
            "refs": [{"id": r.id, "origin": r.origin} for r in req.refs], "ref_scale": req.ref_scale if req.refs else None,
            "parent": req.parent, "warnings": warnings, "job": job.id}


def summary(req: Request) -> dict:
    return {"provider": req.provider, "mode": req.mode, "prompt": req.user_prompt, "size": [req.width, req.height],
            "n": req.n, "seed": req.seed, "refs": [r.id for r in req.refs], "init": req.init.id if req.init else None}


async def _run(job: Job, provider: Provider, req: Request, ctx: dict) -> None:
    global _local_lock
    lock = None
    if provider.local:
        _local_lock = _local_lock or asyncio.Lock()
        lock = _local_lock
    try:
        if lock:
            await lock.acquire()
        try:
            job.check()
            job.state = "running"
            job.update(0.0, "Starting…")
            results = await provider.run(req, job, ctx)
            job.check()
            for r in results:
                model = r.extra.get("model") or ctx.get("model_label", provider.label)
                job.results.append(library.save(r.image, _meta(req, r, job, model, list(job.warnings))))
            job.state, job.progress, job.message = "done", 1.0, "Done."
        finally:
            if lock:
                lock.release()
    except (Cancelled, asyncio.CancelledError):
        job.state, job.message = "cancelled", "Cancelled."
    except GenerationError as e:
        job.state, job.error = "error", str(e)
    except Exception as e:  # noqa: BLE001
        job.state, job.error = "error", f"Unexpected error ({type(e).__name__}): {config.scrub(str(e))[:200]}"
    finally:
        job.finished = time.time()


def start(provider: Provider, req: Request, ctx: dict) -> Job:
    job = Job(provider.key, summary(req))
    JOBS[job.id] = job
    while len(JOBS) > MAX_JOBS:
        old = next(iter(JOBS))
        if JOBS[old].state in ("queued", "running"):
            break
        JOBS.pop(old)
    job.task = asyncio.get_running_loop().create_task(_run(job, provider, req, ctx))
    return job


def cancel(jid: str) -> bool:
    job = JOBS.get(jid)
    if not job or job.state not in ("queued", "running"):
        return False
    job.cancel()
    if not job.provider == "local" and job.task is not None:
        job.task.cancel()                      # a hosted request can simply be dropped
    return True
