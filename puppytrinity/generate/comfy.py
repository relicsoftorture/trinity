"""Optional local back end: Qwen-Image 2.1 (+ the "Uncensored Omni" LoRA) through a ComfyUI you run yourself.

WHAT THIS IS
  Trinity does not bundle, download or start ComfyUI or these models. You install ComfyUI and the model files
  (docs/COMFYUI-QWEN.md lists exact files, sizes and where they go); Trinity builds a workflow, queues it on your
  ComfyUI at http://127.0.0.1:<port> and saves the picture in your library like any other provider.

WHAT WAS VERIFIED (and what was not) is written down in docs/COMFYUI-QWEN.md. In short: the workflow produced here is
accepted by a real ComfyUI's /prompt validator (tests/test_comfy.py runs against a fake server shaped like it; the
real-ComfyUI check is described in the docs), and the LoRA's tensor names and shapes match the base model's layers.
Nothing here has produced a picture on a GPU, and it has NOT been shown to run in 8 GB of video memory.

Safety kept: only loopback ComfyUI addresses are accepted (this can't be turned into a fetcher for your network),
pictures stay on this PC, and the same prompt checks as every provider apply (no sexual content involving minors,
no real people, adult mode needs your explicit confirmation, Mimi (Typh) is never adult-generated).
"""
from __future__ import annotations

import asyncio
import io
import ipaddress
import secrets
import time
from urllib.parse import urlparse

import httpx
from PIL import Image

from .. import config
from . import prompts
from .base import GenerationError, Job, Provider, Request, Result

DEFAULT_URL = "http://127.0.0.1:8188"
SIZES = [(1024, 1024), (832, 1216), (1216, 832), (768, 1344), (1344, 768)]    # about 1 megapixel, multiples of 16
MAX_RESULT = 40 * 1024 * 1024
MAX_IMAGES = 3                         # start/reference pictures per request (what the model's own tooling was exercised with)
POLL = 0.5
TIMEOUT = 40 * 60                      # a slow card with offloading can take many minutes per picture

# What each recipe uses (from the LoRA's model card; the numbers are the author's, not measured here).
RECIPES = {"standard": {"steps": 35, "cfg": 5.0, "negative_default": " "},
           "turbo": {"steps": 8, "cfg": 1.0, "negative_default": " "}}

# Files from Hugging Face, for the docs and the settings hints (sizes from the repositories' file lists).
FILES = {
    "diffusion model (int8)": ("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_int8_convrot.safetensors", 7.26),
    "diffusion model (bf16)": ("Comfy-Org/Qwen-Image-2.1", "diffusion_models/qwen_image_2.1_bf16.safetensors", 14.23),
    "text encoder (w4a8)": ("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_w4a8.safetensors", 6.31),
    "text encoder (int8)": ("Comfy-Org/Qwen-Image-2.1", "text_encoders/qwen3vl_8b_int8_convrot.safetensors", 9.35),
    "vae": ("Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors", 0.68),
    "Omni LoRA": ("chatrlabs/Qwen-Image-2.1-Uncensored-Omni-LoRA-v0.1", "chatrlabs-omni-lora-v0.1-bf16.safetensors", 0.67),
    "8-step Turbo LoRA": ("chatrlabs/Qwen-Image-2.1-Uncensored-Omni-LoRA-v0.1", "chatrlabs-omni-turbo-8step-fp32.safetensors", 0.67),
}


def loopback(url: str) -> str:
    """The ComfyUI address, if it is this PC (127.x, ::1 or localhost) over http(s); else ''."""
    url = (url or "").strip() or DEFAULT_URL
    try:
        u = urlparse(url)
        host = (u.hostname or "").lower()
        if u.scheme not in ("http", "https") or u.username or u.password or u.path not in ("", "/"):
            return ""
        if host != "localhost":
            ip = ipaddress.ip_address(host)
            if not ip.is_loopback:
                return ""
        u.port                                                          # raises on an invalid port
    except ValueError:
        return ""
    return f"{u.scheme}://{u.netloc}"


def _client(timeout: float = 10.0) -> httpx.AsyncClient:
    # no proxy settings: this only ever talks to the loopback address
    return httpx.AsyncClient(trust_env=False, timeout=timeout, follow_redirects=False,
                             headers={"User-Agent": config.USER_AGENT})


_status_cache: dict = {}


class ComfyQwen(Provider):
    key = "comfyui"
    label = "Qwen-Image 2.1 + Omni LoRA (your ComfyUI)"
    local = False
    on_pc = True
    tunable = True
    allow_adult = True
    max_refs = MAX_IMAGES
    supports = frozenset({"txt2img", "edit", "refs"})
    sizes = SIZES
    note = ("Runs on this PC through a ComfyUI you install yourself (see docs/COMFYUI-QWEN.md). Needs a lot of memory: "
            "the model files are 14+ GB and an 8 GB card has NOT been tested. 'Edit by instruction' changes a picture "
            "as you describe; it sends nothing off this PC.")

    # ---------------------------------------------------------------- settings
    @staticmethod
    def names(s: dict) -> dict:
        return {"unet": (s.get("comfyui_unet") or "").strip(), "clip": (s.get("comfyui_clip") or "").strip(),
                "vae": (s.get("comfyui_vae") or "").strip(), "lora": (s.get("comfyui_lora") or "").strip(),
                "turbo": (s.get("comfyui_turbo_lora") or "").strip(),
                "gguf": (s.get("comfyui_loader") or "") == "gguf"}

    @staticmethod
    def strength(s: dict) -> float:
        try:
            return max(0.0, min(2.0, float(s.get("comfyui_lora_strength") or 1.0)))
        except (TypeError, ValueError):
            return 1.0

    def recipe(self, s: dict) -> dict:
        return RECIPES["turbo" if self.names(s)["turbo"] else "standard"]

    def defaults(self, settings: dict) -> dict:
        r = self.recipe(settings)
        return {"steps": r["steps"], "cfg": r["cfg"]}

    def model_label(self, settings: dict) -> str | None:
        n = self.names(settings)
        return "+".join(x for x in (n["unet"], n["lora"], n["turbo"]) if x) or "ComfyUI"

    def build_prompt(self, user_prompt: str, preset: str | None) -> str:
        return prompts.build_natural(user_prompt, preset)

    def build_negative(self, user_negative: str) -> str:
        return user_negative.strip() or " "      # the model card: an empty negative silently switches true CFG off

    def clamp(self, req: Request) -> None:
        req.n = max(1, min(req.n, 4))
        req.steps = max(1, min(req.steps, 80))
        req.cfg = max(1.0, min(req.cfg, 12.0))
        req.width = max(512, min(1536, req.width // 16 * 16))
        req.height = max(512, min(1536, req.height // 16 * 16))

    # ---------------------------------------------------------------- is it usable?
    def status(self, settings: dict) -> dict:
        url = loopback(settings.get("comfyui_url") or "")
        if not url:
            return {"ready": False, "needs": "comfyui", "message": "ComfyUI must be on this PC: use an address like http://127.0.0.1:8188."}
        n = self.names(settings)
        stamp = (url, tuple(sorted(n.items())))
        hit = _status_cache.get(stamp)
        if hit and time.time() - hit[0] < 4:
            return hit[1]
        out = self._probe(url, n)
        _status_cache[stamp] = (time.time(), out)
        return out

    def _probe(self, url: str, n: dict) -> dict:
        def get(path: str):
            r = httpx.get(url + path, timeout=2.0, trust_env=False, follow_redirects=False,
                          headers={"User-Agent": config.USER_AGENT})
            r.raise_for_status()
            return r.json()
        try:
            stats = get("/system_stats")
        except (httpx.HTTPError, ValueError):
            return {"ready": False, "needs": "comfyui",
                    "message": f"Can't reach ComfyUI at {url}. Start ComfyUI first, and check the address in Settings."}
        files: dict = {}
        problems = []
        try:
            info = get("/object_info/TextEncodeQwenImage21")
            if "TextEncodeQwenImage21" not in info:
                problems.append("this ComfyUI is too old: it has no Qwen Image 2.1 nodes (update ComfyUI)")
        except (httpx.HTTPError, ValueError):
            problems.append("couldn't read ComfyUI's node list")
        loader = "UnetLoaderGGUF" if n["gguf"] else "UNETLoader"
        for what, node, field, want in (("diffusion model", loader, "unet_name", n["unet"]),
                                        ("text encoder", "CLIPLoader", "clip_name", n["clip"]),
                                        ("VAE", "VAELoader", "vae_name", n["vae"]),
                                        ("LoRA", "LoraLoaderModelOnly", "lora_name", "")):
            try:
                node_info = get(f"/object_info/{node}")
                opts = node_info[node]["input"]["required"][field][0]
                opts = [o for o in opts if isinstance(o, str)] if isinstance(opts, list) else []
            except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                if node == "UnetLoaderGGUF":
                    problems.append("the GGUF loader node (ComfyUI-GGUF) isn't installed")
                opts = []
            files[field] = opts
            if want and want not in opts:
                problems.append(f"{what} file '{want}' isn't in ComfyUI's model folders")
            elif not want and field != "lora_name":
                problems.append(f"choose the {what} file in Settings")
        for tag, name in (("Omni LoRA", n["lora"]), ("Turbo LoRA", n["turbo"])):
            if name and name not in files.get("lora_name", []):
                problems.append(f"{tag} file '{name}' isn't in ComfyUI's loras folder")
        notes = [] if n["lora"] else ["no Omni LoRA chosen (right only if the diffusion model is a merged Omni build)"]
        blocking = problems
        version = (stats.get("system") or {}).get("comfyui_version", "")
        msg = ("Not ready: " + "; ".join(blocking) + "." if blocking
               else "Ready (ComfyUI " + version + ")." + (" Note: " + notes[0] + "." if notes else ""))
        return {"ready": not blocking, "needs": "comfyui" if blocking else "", "message": msg, "comfyui_version": version,
                "files": files, "url": url}

    # ---------------------------------------------------------------- the workflow
    def workflow(self, req: Request, s: dict, uploads: list[str]) -> dict:
        """The ComfyUI 'API format' graph. `uploads` are file names already in ComfyUI's input folder."""
        n = self.names(s)
        g: dict = {}
        counter = iter(range(1, 200))

        def add(cls: str, **inputs) -> str:
            i = str(next(counter))
            g[i] = {"class_type": cls, "inputs": inputs}
            return i

        unet = add("UnetLoaderGGUF", unet_name=n["unet"]) if n["gguf"] else add("UNETLoader", unet_name=n["unet"], weight_dtype="default")
        model = [unet, 0]
        for name, strength in ((n["lora"], self.strength(s)), (n["turbo"], 1.0)):
            if name:
                model = [add("LoraLoaderModelOnly", model=model, lora_name=name, strength_model=strength), 0]
        model = [add("QwenImage21Cache", model=model, device="auto", dtype="default"), 0]
        clip = add("CLIPLoader", clip_name=n["clip"], type="qwen_image", device="default")
        vae = add("VAELoader", vae_name=n["vae"])
        enc_in: dict = {"clip": [clip, 0], "prompt": req.prompt, "negative_prompt": req.negative or " ", "resolution": 1024}
        if uploads:
            enc_in["vae"] = [vae, 0]
            for i, name in enumerate(uploads[:MAX_IMAGES], 1):
                enc_in[f"images.image_{i}"] = [add("LoadImage", image=name), 0]
        enc = add("TextEncodeQwenImage21", **enc_in)
        latent = [enc, 2] if uploads else [add("EmptyLatentImage", width=req.width, height=req.height, batch_size=1), 0]
        seed = req.seed if req.seed >= 0 else secrets.randbelow(2 ** 32)
        ks = add("KSampler", model=model, seed=seed, steps=int(req.steps), cfg=float(req.cfg), sampler_name="euler",
                 scheduler="simple", positive=[enc, 0], negative=[enc, 1], latent_image=latent, denoise=1.0)
        dec = add("VAEDecode", samples=[ks, 0], vae=[vae, 0])
        add("PreviewImage", images=[dec, 0])          # temp folder: nothing piles up in ComfyUI's output folder
        return g

    # ---------------------------------------------------------------- running it
    async def run(self, req: Request, job: Job, ctx: dict) -> list[Result]:
        s = ctx["settings"]
        url = loopback(s.get("comfyui_url") or "")
        if not url:
            raise GenerationError("ComfyUI must be on this PC: use an address like http://127.0.0.1:8188.")
        st = self.status(s)
        if not st.get("ready"):
            raise GenerationError(st.get("message") or "ComfyUI isn't ready.")
        pics = ([req.init] if req.init is not None else []) + list(req.refs)
        if req.mode == "edit" and not pics:
            raise GenerationError("Choose the picture to change.")
        if len(pics) > MAX_IMAGES:
            raise GenerationError(f"Use at most {MAX_IMAGES} pictures with this model.")
        out: list[Result] = []
        async with _client() as c:
            names = [await self._upload(c, url, p.image) for p in pics] if (req.mode == "edit" or req.refs) else []
            for i in range(max(1, min(req.n, 4))):
                job.check()
                one = Request(**{**req.__dict__, "seed": (req.seed + i) if req.seed >= 0 else -1})
                graph = self.workflow(one, s, names)
                seed = graph[next(k for k, v in graph.items() if v["class_type"] == "KSampler")]["inputs"]["seed"]
                job.update(i / req.n, f"Queued in ComfyUI ({i + 1} of {req.n})…")
                pid = await self._queue(c, url, graph)
                try:
                    img = await self._wait(c, url, pid, job, i, req.n)
                except BaseException:
                    await asyncio.shield(self._abort(url, pid))
                    raise
                out.append(Result(img, seed, {"model": self.model_label(s)}))
        return out

    async def _upload(self, c: httpx.AsyncClient, url: str, image: Image.Image) -> str:
        buf = io.BytesIO()
        image.save(buf, "PNG")
        name = f"trinity-{secrets.token_hex(6)}.png"
        try:
            r = await c.post(url + "/upload/image", files={"image": (name, buf.getvalue(), "image/png")},
                             data={"type": "input", "overwrite": "true"})
            r.raise_for_status()
            return r.json().get("name") or name
        except (httpx.HTTPError, ValueError):
            raise GenerationError("Couldn't give the picture to ComfyUI.") from None

    async def _queue(self, c: httpx.AsyncClient, url: str, graph: dict) -> str:
        try:
            r = await c.post(url + "/prompt", json={"prompt": graph, "client_id": "trinity"})
        except httpx.HTTPError as e:
            raise GenerationError(f"Couldn't reach ComfyUI ({type(e).__name__}).") from None
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code != 200 or not data.get("prompt_id"):
            raise GenerationError("ComfyUI refused the request: " + _node_errors(data))
        return data["prompt_id"]

    async def _wait(self, c: httpx.AsyncClient, url: str, pid: str, job: Job, i: int, n: int) -> Image.Image:
        t0 = time.time()
        while True:
            job.check()
            if time.time() - t0 > TIMEOUT:
                raise GenerationError("ComfyUI took longer than 40 minutes; stopped waiting.")
            try:
                r = await c.get(f"{url}/history/{pid}")
                h = r.json().get(pid) if r.status_code == 200 else None
            except (httpx.HTTPError, ValueError):
                raise GenerationError("Lost the connection to ComfyUI.") from None
            if h:
                status = h.get("status") or {}
                if status.get("status_str") == "error":
                    raise GenerationError("ComfyUI stopped with an error: " + _exec_error(status))
                for node in (h.get("outputs") or {}).values():
                    for im in node.get("images") or []:
                        return await self._fetch(c, url, im)
                if status.get("completed"):
                    raise GenerationError("ComfyUI finished without a picture.")
            else:
                try:
                    q = (await c.get(url + "/queue")).json()
                    running = [x[1] for x in q.get("queue_running", []) if len(x) > 1]
                    pending = [x[1] for x in q.get("queue_pending", []) if len(x) > 1]
                    if pid in running:
                        job.update((i + 0.3) / n, f"ComfyUI is generating ({i + 1} of {n}); the first picture also loads the models, which can take minutes…")
                    elif pid in pending:
                        job.update(i / n, f"Waiting in ComfyUI's queue (position {pending.index(pid) + 1})…")
                except (httpx.HTTPError, ValueError, TypeError):
                    pass
            await asyncio.sleep(POLL)

    async def _fetch(self, c: httpx.AsyncClient, url: str, im: dict) -> Image.Image:
        name, sub, kind = im.get("filename"), im.get("subfolder") or "", im.get("type") or "temp"
        if not isinstance(name, str) or not name or "/" in name or "\\" in name or kind not in ("temp", "output"):
            raise GenerationError("ComfyUI returned a picture name Trinity doesn't accept.")
        try:
            r = await c.get(url + "/view", params={"filename": name, "subfolder": sub, "type": kind})
            r.raise_for_status()
            if len(r.content) > MAX_RESULT:
                raise GenerationError("The result picture is too large.")
            img = Image.open(io.BytesIO(r.content))
            img.load()
            return img
        except GenerationError:
            raise
        except Exception:  # noqa: BLE001 - network or decoding trouble
            raise GenerationError("Couldn't read the picture ComfyUI made.") from None

    async def _abort(self, url: str, pid: str) -> None:
        """Best effort: take our job out of the queue, and interrupt it only if it is the one running."""
        try:
            async with _client(5.0) as c:
                q = (await c.get(url + "/queue")).json()
                if pid in [x[1] for x in q.get("queue_running", []) if len(x) > 1]:
                    await c.post(url + "/interrupt")
                else:
                    await c.post(url + "/queue", json={"delete": [pid]})
        except Exception:  # noqa: BLE001
            pass


def _node_errors(data: dict) -> str:
    err = (data.get("error") or {}) if isinstance(data, dict) else {}
    bits = [str(err.get("message") or "")]
    for nid, ne in ((data.get("node_errors") or {}) if isinstance(data, dict) else {}).items():
        for e in (ne.get("errors") or [])[:2]:
            bits.append(f"{ne.get('class_type', 'node')}: {e.get('message', '')} {e.get('details', '')}".strip())
    return config.scrub("; ".join(b for b in bits if b))[:400] or "unknown reason"


def _exec_error(status: dict) -> str:
    for kind, body in status.get("messages") or []:
        if kind == "execution_error" and isinstance(body, dict):
            return config.scrub(f"{body.get('node_type', '')}: {body.get('exception_message', '')}".strip())[:300] or "execution error"
    return "unknown error"
