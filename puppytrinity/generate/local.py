"""Local SDXL generation with Animagine XL 4.0 through diffusers.

Memory plan by video memory: >=15 GB everything on the GPU; 7-15 GB (an 8 GB RTX 3060 Ti) fp16 with
model CPU-offload + VAE tiling; 3.5-7 GB sequential offload (slow); otherwise CPU (very slow).
Optional IP-Adapter lets reference pictures guide the look.

Verified here: the diffusers code path (text-to-image, image-to-image, seeds, cancel, progress,
saving) on CPU with a tiny random SDXL model. NOT verified here: the real 7 GB checkpoint, GPU
offloading on an 8 GB card, speed, and the IP-Adapter weights: this environment has no GPU.
"""
from __future__ import annotations

import asyncio
import importlib.util
import threading
from pathlib import Path

from PIL import Image

from .. import config
from . import hardware, models, prompts
from .base import Cancelled, GenerationError, Job, Provider, Request, Result

SIZES = [(1024, 1024), (1152, 896), (1216, 832), (1344, 768), (1536, 640),
         (896, 1152), (832, 1216), (768, 1344), (640, 1536)]
MAX_PIXELS = 1_250_000
DEPS = ("torch", "diffusers", "transformers", "accelerate", "safetensors")


def deps_missing() -> list[str]:
    return [m for m in DEPS if importlib.util.find_spec(m) is None]


def models_dir(settings: dict | None = None) -> Path:
    s = ((settings or config.load()).get("generate_models_dir") or "").strip()
    return Path(s) if s else config.DATA_DIR / "models"


def clamp(req: Request) -> None:
    req.width, req.height = int(req.width) // 8 * 8, int(req.height) // 8 * 8
    if not (256 <= req.width <= 1536 and 256 <= req.height <= 1536) or req.width * req.height > MAX_PIXELS:
        raise GenerationError("Pick a size from the list (about one megapixel at most): this model is trained for it.")
    req.steps = max(1, min(60, int(req.steps)))
    req.cfg = max(1.0, min(15.0, float(req.cfg)))
    req.n = max(1, min(4, int(req.n)))
    req.strength = max(0.05, min(1.0, float(req.strength)))


class LocalAnimagine(Provider):
    key = "local"
    label = "This PC: Animagine XL 4.0"
    local = True
    allow_adult = True
    tunable = True
    max_refs = 4
    supports = frozenset({"txt2img", "img2img", "refs"})       # img2img = redraw guided by the prompt; NO instruction editing
    sizes = SIZES
    note = ("Runs on your GPU. 'Edit' here means prompt-guided image-to-image (it re-draws the picture toward your "
            "description), not instruction editing: use a hosted editing model for that.")

    def __init__(self):
        self._lock = threading.Lock()
        self._components: dict | None = None
        self._pipe = None
        self._mode = ""
        self._adapter = False
        self._loaded_from = ""
        self._plan = ""

    # ---- status
    def clamp(self, req: Request) -> None:
        clamp(req)

    def model_label(self, settings: dict) -> str | None:
        m = self.model_dir(settings)
        if not m:
            return None
        return f"animagine-xl-4.0@{models.ANIMAGINE.revision[:8]}" if not settings.get("generate_local_model_dir") else m.name

    def model_dir(self, settings: dict) -> Path | None:
        custom = (settings.get("generate_local_model_dir") or "").strip()
        if custom:
            return Path(custom)
        root = models_dir(settings)
        return models.folder(root, models.ANIMAGINE) if models.installed(root, models.ANIMAGINE) else None

    def status(self, settings: dict) -> dict:
        miss = deps_missing()
        if miss:
            return {"ready": False, "needs": "deps", "message": "The image-generation libraries aren't installed yet."}
        if self.model_dir(settings) is None:
            return {"ready": False, "needs": "model", "message": "The Animagine XL 4.0 model isn't downloaded yet."}
        return {"ready": True, "message": "Ready."}

    def build_prompt(self, user_prompt: str, preset: str | None) -> str:
        return prompts.build_tags(user_prompt, preset)

    def build_negative(self, user_negative: str) -> str:
        return prompts.negative(user_negative)

    # ---- loading (blocking; runs in a worker thread)
    def _load(self, settings: dict, job: Job):
        import torch
        from diffusers import EulerAncestralDiscreteScheduler, StableDiffusionXLPipeline
        src = self.model_dir(settings)
        if src is None:
            raise GenerationError("The model isn't downloaded yet (Generate > Set up this PC).")
        if self._components is not None and self._loaded_from == str(src):
            return
        job.update(message="Loading the model…")
        hw = hardware.detect()
        vram = (hw.get("gpu") or {}).get("vram_gb") if torch.cuda.is_available() else None
        self._plan = hardware.device_plan(vram)
        dtype = torch.float16 if self._plan != "cpu" else torch.float32
        pipe = StableDiffusionXLPipeline.from_pretrained(str(src), torch_dtype=dtype, use_safetensors=_has_safetensors(src))
        pipe.scheduler = EulerAncestralDiscreteScheduler.from_config(pipe.scheduler.config)
        self._components = dict(pipe.components)
        self._pipe, self._mode, self._adapter, self._loaded_from = None, "", False, str(src)
        del pipe

    def _activate(self, mode: str):
        """The pipeline class for txt2img or img2img, built over the same loaded parts, with the memory plan applied."""
        import torch
        from diffusers import StableDiffusionXLImg2ImgPipeline, StableDiffusionXLPipeline
        if self._pipe is not None and self._mode == mode:
            return self._pipe
        if self._pipe is not None:
            try:
                self._pipe.remove_all_hooks()
            except Exception:  # noqa: BLE001
                pass
        cls = StableDiffusionXLImg2ImgPipeline if mode == "img2img" else StableDiffusionXLPipeline
        pipe = cls(**self._components)
        if self._plan == "full":
            pipe.to("cuda")
        elif self._plan == "model_offload":
            pipe.enable_model_cpu_offload()
            pipe.vae.enable_tiling()
        elif self._plan == "sequential_offload":
            pipe.enable_sequential_cpu_offload()
            pipe.vae.enable_tiling()
        elif torch.cuda.is_available():
            pipe.to("cuda")
        self._pipe, self._mode = pipe, mode
        return pipe

    def _set_adapter(self, settings: dict, refs: list, scale: float) -> None:
        """Load (or remove) the IP-Adapter so reference pictures can guide the picture."""
        pipe = self._pipe
        if not refs:
            if self._adapter:
                pipe.unload_ip_adapter()
                self._components = dict(pipe.components)
                self._adapter = False
            return
        root = models_dir(settings)
        if not models.installed(root, models.IP_ADAPTER):
            raise GenerationError("Reference pictures need the optional IP-Adapter pack (Generate > Set up this PC).")
        if not self._adapter:
            pipe.load_ip_adapter(str(models.folder(root, models.IP_ADAPTER)), subfolder="sdxl_models",
                                 weight_name="ip-adapter-plus_sdxl_vit-h.safetensors",
                                 image_encoder_folder="models/image_encoder")
            self._components = dict(pipe.components)
            self._adapter = True
        pipe.set_ip_adapter_scale(scale)

    # ---- generating
    def _run_blocking(self, req: Request, job: Job, settings: dict) -> list[Result]:
        import torch
        with self._lock:
            self._load(settings, job)
            mode = "img2img" if req.mode in ("img2img", "edit") and req.init else "txt2img"
            pipe = self._activate(mode)
            self._set_adapter(settings, req.refs, req.ref_scale)
            warns = []
            tok = getattr(pipe, "tokenizer", None)
            if tok is not None and len(tok(req.prompt).input_ids) > tok.model_max_length:
                warns.append(f"The prompt is longer than the model's {tok.model_max_length}-token window; the end "
                             "(usually the quality tags) is ignored. Shorten it for full effect.")
            job.warnings.extend(warns)
            seed0 = req.seed if req.seed >= 0 else int(torch.randint(0, 2 ** 31 - 1, (1,)).item())
            steps_total = req.steps if mode == "txt2img" else max(1, int(req.steps * req.strength))
            out: list[Result] = []
            for i in range(req.n):
                job.check()
                seed = seed0 + i

                def tick(p, step, t, kw, _i=i):
                    if job.cancelled:
                        p._interrupt = True
                    job.update((_i + (step + 1) / max(steps_total, 1)) / req.n, f"Picture {_i + 1} of {req.n}…")
                    return kw
                args = dict(prompt=req.prompt, negative_prompt=req.negative or None, num_inference_steps=req.steps,
                            guidance_scale=req.cfg, generator=torch.Generator("cpu").manual_seed(seed),
                            callback_on_step_end=tick)
                if mode == "img2img":
                    args.update(image=req.init.image.convert("RGB").resize((req.width, req.height), Image.LANCZOS),
                                strength=req.strength)
                else:
                    args.update(width=req.width, height=req.height)
                if req.refs:
                    args["ip_adapter_image"] = [[r.image.convert("RGB") for r in req.refs]]
                with torch.inference_mode():
                    res = pipe(**args)
                job.check()
                out.append(Result(res.images[0], seed))
            return out

    async def run(self, req: Request, job: Job, ctx: dict) -> list[Result]:
        clamp(req)
        miss = deps_missing()
        if miss:
            raise GenerationError("The image-generation libraries aren't installed (Generate > Set up this PC).")
        job.update(message="Starting…")
        try:
            return await asyncio.to_thread(self._run_blocking, req, job, ctx["settings"])
        except Cancelled:
            raise
        except GenerationError:
            raise
        except MemoryError:
            raise GenerationError("Ran out of memory. Pick a smaller size or close other programs.") from None
        except Exception as e:  # noqa: BLE001
            name = type(e).__name__
            if "OutOfMemory" in name or "out of memory" in str(e).lower():
                self.unload()
                raise GenerationError("The graphics card ran out of memory. Try a smaller size, fewer pictures at once, "
                                      "or close other programs using the GPU.") from None
            raise GenerationError(f"Generation failed ({name}): {str(e)[:300]}") from None

    def unload(self) -> None:
        with self._lock:
            self._components = self._pipe = None
            self._mode, self._adapter, self._loaded_from = "", False, ""
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass


def _has_safetensors(d: Path) -> bool:
    return any(Path(d).rglob("*.safetensors"))
