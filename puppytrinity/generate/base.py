"""Shared types: the request, a running job, and what a provider must implement."""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field

from PIL import Image


class GenerationError(Exception):
    """A failure with a message that is safe and useful to show."""


class Cancelled(Exception):
    pass


@dataclass
class Ref:
    id: str
    image: Image.Image
    origin: str                      # upload | link | search | generated
    weight: float = 1.0


@dataclass
class Request:
    provider: str
    mode: str                        # txt2img | img2img | edit
    prompt: str                      # already built for the provider (tags or natural language)
    negative: str = ""
    width: int = 1024
    height: int = 1024
    steps: int = 28
    cfg: float = 5.0
    seed: int = -1
    n: int = 1
    strength: float = 0.6            # img2img: how far to move from the starting picture
    init: Ref | None = None          # picture to vary / edit
    refs: list[Ref] = field(default_factory=list)
    ref_scale: float = 0.6           # local IP-Adapter strength
    adult: bool = False
    preset: str | None = None
    user_prompt: str = ""            # what the person typed (kept in the metadata)
    user_negative: str = ""          # the negative prompt the person typed (the stored `negative` also holds model defaults)
    model: str = ""                  # hosted providers: model id to use instead of the one in Settings (Reuse/Vary)
    parent: str | None = None        # generated picture this one came from


@dataclass
class Result:
    image: Image.Image
    seed: int | None = None
    extra: dict = field(default_factory=dict)


class Job:
    def __init__(self, provider: str, summary: dict):
        self.id = "j" + secrets.token_hex(6)
        self.provider = provider
        self.summary = summary                       # safe-to-show request description
        self.state = "queued"                        # queued running done error cancelled
        self.progress = 0.0
        self.message = "Waiting…"
        self.error = ""
        self.warnings: list[str] = []
        self.results: list[dict] = []                # saved library entries
        self.created = time.time()
        self.finished = 0.0
        self._cancel = threading.Event()
        self.task = None                             # asyncio task, set by the engine

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        """Ask the job to stop. Local models stop at the next step; hosted requests are dropped by the
        engine cancelling the task (it holds the loop)."""
        self._cancel.set()

    def check(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def update(self, progress: float | None = None, message: str | None = None) -> None:
        if progress is not None:
            self.progress = max(0.0, min(1.0, progress))
        if message is not None:
            self.message = message

    def info(self) -> dict:
        return {"id": self.id, "provider": self.provider, "state": self.state, "progress": round(self.progress, 3),
                "message": self.message, "error": self.error, "warnings": self.warnings, "results": self.results,
                "request": self.summary, "created": self.created, "finished": self.finished}


class Provider:
    key = ""
    label = ""
    local = False                                    # the built-in Animagine pipeline in this process
    on_pc = None                                     # runs on this PC (pictures never leave it); default: same as `local`
    tunable = False                                  # steps / CFG are the person's to set
    max_refs = 2                                     # reference pictures (plus the start picture, where counted)
    allow_adult = False
    supports = frozenset({"txt2img"})                # txt2img, img2img, edit, refs
    sizes: list[tuple[int, int]] = [(1024, 1024)]
    note = ""

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if cls.on_pc is None:
            cls.on_pc = cls.local

    def status(self, settings: dict) -> dict:        # noqa: ARG002
        return {"ready": False, "message": ""}

    def defaults(self, settings: dict) -> dict:      # noqa: ARG002
        return {"steps": 28, "cfg": 5.0}

    def clamp(self, req: Request) -> None:           # hosted providers: a couple of pictures per request
        req.n = max(1, min(req.n, 2))

    def model_label(self, settings: dict) -> str | None:   # noqa: ARG002
        return None

    def build_prompt(self, user_prompt: str, preset: str | None) -> str:
        return user_prompt

    def build_negative(self, user_negative: str) -> str:
        return user_negative

    async def run(self, req: Request, job: Job, ctx: dict) -> list[Result]:   # pragma: no cover - interface
        raise NotImplementedError
