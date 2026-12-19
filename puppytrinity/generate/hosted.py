"""Hosted image generation: Alibaba Cloud Model Studio (DashScope), Qwen-Image family.

STATUS: written from Alibaba's published request shape (multimodal-generation endpoint, Bearer key,
`input.messages[].content[]` with `text`/`image` parts, results as temporary image URLs). The
machine this was written on could not reach Alibaba's servers, so NONE of this was run against the
real service. The model ids and region are settings because Alibaba renames and re-prices models:
copy the exact id from your Model Studio console. Errors from the service are shown as received.

Rules kept here:
* The API key comes from the encrypted vault (settings.dashscope_api_key) and is never logged or returned.
* Reference pictures are sent only when the request carries explicit consent (checked by the engine).
* Moderation: a rejection by the provider is reported and never retried with reworded text.
* Results are downloaded to the local library immediately; the temporary URL is never relied on.
"""
from __future__ import annotations

import base64
import io
from urllib.parse import urlparse

import httpx
from PIL import Image

from .. import config, images
from . import prompts
from .base import GenerationError, Job, Provider, Request, Result

REGIONS = {
    "intl": "https://dashscope-intl.aliyuncs.com",       # Singapore
    "cn": "https://dashscope.aliyuncs.com",              # Beijing
    "us": "https://dashscope-us.aliyuncs.com",           # Virginia
}
PATH = "/api/v1/services/aigc/multimodal-generation/generation"
# Sizes as "W*H" in Alibaba's format; the nearest to the requested ratio is used.
SIZES = [(1328, 1328), (1664, 928), (928, 1664), (1472, 1104), (1104, 1472)]
RESULT_SUFFIXES = (".aliyuncs.com", ".alibabacloud.com")
MAX_RESULT = 40 * 1024 * 1024

ERRORS = {
    "InvalidApiKey": "Alibaba rejected the API key. Check the key and that the region matches the key's region.",
    "DataInspectionFailed": "The provider's content check rejected this prompt or picture. Trinity doesn't try to get "
                            "around a provider's moderation: change the request.",
    "IPInfringementSuspect": "The provider's content check flagged possible infringement. Trinity doesn't work around it.",
    "Throttling.RateQuota": "Rate limit reached. Wait a minute and try again.",
    "Throttling.AllocationQuota": "The account's free quota or balance is used up.",
    "AccessDenied": "This account can't use that model (not enabled or not available in this region).",
    "ModelNotFound": "The provider doesn't know that model id. Check the model name in Settings.",
    "InvalidParameter": "The provider didn't accept one of the settings (often size or model).",
}


def nearest_size(w: int, h: int) -> tuple[int, int]:
    r = w / max(h, 1)
    return min(SIZES, key=lambda s: abs(s[0] / s[1] - r))


def png_data_uri(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def result_host_ok(url: str) -> bool:
    p = urlparse(url)
    h = (p.hostname or "").lower()
    return p.scheme == "https" and any(h.endswith(s) for s in RESULT_SUFFIXES)


def friendly(status: int, body: dict | None) -> str:
    code = (body or {}).get("code") or ""
    msg = (body or {}).get("message") or ""
    for k, v in ERRORS.items():
        if code == k or code.startswith(k):
            return v + (f" ({msg[:160]})" if msg and k not in ("DataInspectionFailed",) else "")
    if status in (401, 403):
        return "Alibaba rejected the API key or this account can't use the model."
    if status == 429:
        return "Rate limit reached. Wait a minute and try again."
    if status >= 500:
        return "Alibaba's service had an error. Try again shortly."
    return f"The provider returned an error ({code or status}): {msg[:200]}".strip()


class DashScope(Provider):
    key = "dashscope"
    label = "Alibaba Model Studio (Qwen-Image)"
    local = False
    allow_adult = False
    supports = frozenset({"txt2img", "edit", "refs"})
    sizes = SIZES
    note = ("Hosted: your prompt (and any reference pictures you choose to send) go to Alibaba Cloud. Its moderation "
            "applies. Needs an API key and a model id from your Model Studio account. Unverified against the live API.")

    def endpoint(self, settings: dict) -> str:
        return REGIONS.get(settings.get("dashscope_region") or "intl", REGIONS["intl"]) + PATH

    def status(self, settings: dict) -> dict:
        if not settings.get("dashscope_api_key"):
            return {"ready": False, "needs": "key", "message": "Add your Alibaba Model Studio API key in Settings."}
        return {"ready": True, "message": "Key saved. Not verified against the live service."}

    def build_prompt(self, user_prompt: str, preset: str | None) -> str:
        return prompts.build_natural(user_prompt, preset)

    def model_for(self, req: Request, settings: dict) -> str:
        if req.model:                                   # Reuse/Vary: the model the picture was made with
            return req.model
        if req.mode in ("edit", "img2img") or req.refs:
            return (settings.get("dashscope_edit_model") or "qwen-image-edit").strip()
        return (settings.get("dashscope_model") or "qwen-image-plus").strip()

    def payload(self, req: Request, settings: dict) -> dict:
        content: list[dict] = []
        if req.init is not None:
            content.append({"image": png_data_uri(req.init.image)})
        for r in req.refs:
            content.append({"image": png_data_uri(r.image)})
        content.append({"text": req.prompt})
        params: dict = {"n": 1}
        if req.negative:
            params["negative_prompt"] = req.negative
        if req.seed >= 0:
            params["seed"] = int(req.seed)
        if not content[:-1]:                                  # plain text-to-image takes a size
            w, h = nearest_size(req.width, req.height)
            params["size"] = f"{w}*{h}"
        return {"model": self.model_for(req, settings), "input": {"messages": [{"role": "user", "content": content}]},
                "parameters": params}

    async def run(self, req: Request, job: Job, ctx: dict) -> list[Result]:
        settings, client = ctx["settings"], ctx["client"]
        key = settings.get("dashscope_api_key") or ""
        if not key:
            raise GenerationError("Add your Alibaba Model Studio API key in Settings first.")
        url = self.endpoint(settings)
        out: list[Result] = []
        for i in range(max(1, min(req.n, 4))):
            job.check()
            job.update(i / req.n, f"Asking the provider ({i + 1} of {req.n})…")
            body = self.payload(req, settings)
            if "seed" in body["parameters"]:
                body["parameters"]["seed"] = int(body["parameters"]["seed"]) + i
            try:
                r = await client.post(url, json=body, timeout=httpx.Timeout(30, read=180),
                                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                               "User-Agent": config.USER_AGENT})
            except httpx.TimeoutException:
                raise GenerationError("The provider took too long to answer. Try again.") from None
            except httpx.HTTPError as e:
                raise GenerationError(f"Couldn't reach the provider ({type(e).__name__}).") from None
            try:
                data = r.json()
            except ValueError:
                data = {}
            if r.status_code != 200 or (isinstance(data, dict) and data.get("code")):
                raise GenerationError(friendly(r.status_code, data if isinstance(data, dict) else {}))
            urls = _result_urls(data)
            if not urls:
                raise GenerationError("The provider answered without a picture.")
            for u in urls:
                job.update((i + 0.8) / req.n, "Downloading the result…")
                out.append(Result(await _download(client, u), req.seed + i if req.seed >= 0 else None,
                                  {"model": body["model"]}))
        return out


def _result_urls(data: dict) -> list[str]:
    urls = []
    try:
        for ch in data["output"]["choices"]:
            for part in ch["message"]["content"]:
                if isinstance(part, dict) and part.get("image"):
                    urls.append(part["image"])
    except (KeyError, TypeError):
        pass
    return urls


async def _download(client: httpx.AsyncClient, url: str) -> Image.Image:
    """Fetch the temporary result now, only from Alibaba's own https hosts, only public addresses."""
    if not result_host_ok(url):
        raise GenerationError("The provider returned a picture address Trinity doesn't trust; it wasn't downloaded.")
    try:
        r = await images.safe_get(client, url, allow=lambda u: result_host_ok(u) and images.is_public(u),
                                  stream=True, timeout=60)
        try:
            if r.status_code != 200:
                raise GenerationError(f"Couldn't download the result (HTTP {r.status_code}).")
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > MAX_RESULT:
                    raise GenerationError("The result picture is too large.")
        finally:
            await r.aclose()
    except images.Blocked:
        raise GenerationError("The result address isn't allowed.") from None
    except httpx.HTTPError as e:
        raise GenerationError(f"Couldn't download the result ({type(e).__name__}).") from None
    try:
        im = Image.open(io.BytesIO(bytes(buf)))
        im.load()
        return im.convert("RGB")
    except Exception:  # noqa: BLE001
        raise GenerationError("The downloaded result isn't a picture.") from None
