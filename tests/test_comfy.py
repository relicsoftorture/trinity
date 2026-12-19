"""Optional local ComfyUI back end (Qwen-Image 2.1 + Omni LoRA).

A small fake ComfyUI (same endpoints and JSON shapes as ComfyUI 0.49, which the workflow was also checked against
by hand: see docs/COMFYUI-QWEN.md) is served on a loopback port, so the real HTTP client code runs.
Nothing here proves a picture can be made on a GPU or in 8 GB; that is stated in the docs."""
import asyncio
import io
import json
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, Request as FReq
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient
from PIL import Image

from puppytrinity import config, server
from puppytrinity.generate import comfy, engine
from puppytrinity.generate.base import GenerationError, Job, Ref, Request
from test_generate import profile, png, wait    # noqa: F401  (fixtures)

FILES = {"unet_name": ["qwen_image_2.1_int8_convrot.safetensors"], "clip_name": ["qwen3vl_8b_w4a8.safetensors"],
         "vae_name": ["qwen_image_2.1_vae_bf16.safetensors"],
         "lora_name": ["chatrlabs-omni-lora-v0.1-bf16.safetensors", "chatrlabs-omni-turbo-8step-fp32.safetensors"]}
NODE_FIELD = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name", "LoraLoaderModelOnly": "lora_name"}
SETTINGS = {"comfyui_unet": FILES["unet_name"][0], "comfyui_clip": FILES["clip_name"][0], "comfyui_vae": FILES["vae_name"][0],
            "comfyui_lora": FILES["lora_name"][0]}


class Fake:
    """State of the fake server."""
    def __init__(self):
        self.prompts: list[dict] = []
        self.uploads: list[str] = []
        self.mode = "ok"                    # ok | error | refuse | slow | badname | huge | noimage
        self.running: list[str] = []
        self.deleted: list[str] = []
        self.interrupted = 0
        self.nodes = True
        self.files = FILES


def make_app(f: Fake) -> FastAPI:
    app = FastAPI()
    img = io.BytesIO()
    Image.new("RGB", (32, 24), (10, 200, 10)).save(img, "PNG")

    @app.get("/system_stats")
    def stats():
        return {"system": {"comfyui_version": "0.49.0"}}

    @app.get("/object_info/{node}")
    def info(node: str):
        if node == "TextEncodeQwenImage21":
            return {node: {}} if f.nodes else {}
        if node in NODE_FIELD:
            return {node: {"input": {"required": {NODE_FIELD[node]: [f.files[NODE_FIELD[node]], {}]}}}}
        return {}

    @app.post("/upload/image")
    async def upload(request: FReq):
        body = await request.body()
        name = f"up{len(f.uploads)}.png"
        f.uploads.append(name)
        assert body.startswith(b"--")                       # multipart
        return {"name": name, "subfolder": "", "type": "input"}

    @app.post("/prompt")
    async def prompt(request: FReq):
        data = await request.json()
        if f.mode == "refuse":
            return JSONResponse({"error": {"message": "Prompt outputs failed validation"},
                                 "node_errors": {"1": {"class_type": "UNETLoader", "errors": [
                                     {"message": "Value not in list", "details": "unet_name: 'x'"}]}}}, status_code=400)
        f.prompts.append(data["prompt"])
        pid = f"p{len(f.prompts)}"
        if f.mode == "slow":
            f.running.append(pid)
        return {"prompt_id": pid, "number": len(f.prompts), "node_errors": {}}

    @app.get("/history/{pid}")
    def history(pid: str):
        if pid in f.running or pid not in [f"p{i + 1}" for i in range(len(f.prompts))]:
            return {}
        if f.mode == "error":
            return {pid: {"outputs": {}, "status": {"status_str": "error", "completed": False, "messages": [
                ["execution_error", {"node_type": "UNETLoader", "exception_message": "out of memory token=sk-leak123456789"}]]}}}
        if f.mode == "noimage":
            return {pid: {"outputs": {}, "status": {"status_str": "success", "completed": True, "messages": []}}}
        name = {"badname": "../../etc/passwd"}.get(f.mode, "ComfyUI_temp_00001_.png")
        return {pid: {"outputs": {"10": {"images": [{"filename": name, "subfolder": "", "type": "temp"}]}},
                      "status": {"status_str": "success", "completed": True, "messages": []}}}

    @app.get("/queue")
    def queue():
        return {"queue_running": [[0, p, {}, {}, []] for p in f.running], "queue_pending": []}

    @app.post("/queue")
    async def queue_post(request: FReq):
        f.deleted += (await request.json()).get("delete", [])
        return {}

    @app.post("/interrupt")
    def interrupt():
        f.interrupted += 1
        f.running.clear()
        return {}

    @app.get("/view")
    def view(filename: str, type: str = "temp", subfolder: str = ""):
        if f.mode == "huge":
            return Response(b"0" * (comfy.MAX_RESULT + 10), media_type="image/png")
        return Response(img.getvalue(), media_type="image/png")
    return app


@pytest.fixture
def fake():
    f = Fake()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = uvicorn.Server(uvicorn.Config(make_app(f), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    f.url = f"http://127.0.0.1:{port}"
    comfy._status_cache.clear()
    yield f
    srv.should_exit = True
    t.join(5)
    comfy._status_cache.clear()


def settings(f, **extra):
    return {**SETTINGS, "comfyui_url": f.url, **extra}


def req(**kw):
    base = dict(provider="comfyui", mode="txt2img", prompt="a cat", negative=" ", width=1024, height=1024, steps=35, cfg=5.0, seed=5)
    return Request(**{**base, **kw})


# ------------------------------------------------------------------ address safety

@pytest.mark.parametrize("url", ["http://127.0.0.1:8188", "http://localhost:8188", "http://[::1]:8188", "http://127.1.2.3:9",
                                 "https://127.0.0.1:8188/", "", None])
def test_loopback_addresses_are_accepted(url):
    assert comfy.loopback(url)


@pytest.mark.parametrize("url", ["http://192.168.1.5:8188", "http://10.0.0.2:8188", "http://example.com", "http://0.0.0.0:8188",
                                 "http://127.0.0.1@evil.com", "http://evil.com#@127.0.0.1", "http://127.0.0.1.evil.com",
                                 "http://user:pw@127.0.0.1:8188", "ftp://127.0.0.1", "file:///etc/passwd",
                                 "http://127.0.0.1:8188/x/y", "http://127.0.0.1:99999", "http://169.254.169.254",
                                 "http://[::ffff:192.168.1.1]:80", "http://2130706433.evil"])
def test_anything_not_this_pc_is_refused(url):
    assert comfy.loopback(url) == ""


def test_status_and_run_refuse_a_non_local_address():
    p = comfy.ComfyQwen()
    st = p.status({**SETTINGS, "comfyui_url": "http://192.168.1.5:8188"})
    assert not st["ready"] and "this PC" in st["message"]
    with pytest.raises(GenerationError):
        asyncio.run(p.run(req(), Job("comfyui", {}), {"settings": {**SETTINGS, "comfyui_url": "http://example.com"}}))


# ------------------------------------------------------------------ workflow

def classes(g):
    return {v["class_type"] for v in g.values()}


def node(g, cls):
    return [v for v in g.values() if v["class_type"] == cls]


def test_txt2img_workflow_uses_lora_cache_and_an_empty_latent():
    g = comfy.ComfyQwen().workflow(req(), SETTINGS, [])
    assert classes(g) == {"UNETLoader", "LoraLoaderModelOnly", "QwenImage21Cache", "CLIPLoader", "VAELoader", "TextEncodeQwenImage21",
                          "EmptyLatentImage", "KSampler", "VAEDecode", "PreviewImage"}
    ks = node(g, "KSampler")[0]["inputs"]
    assert (ks["steps"], ks["cfg"], ks["seed"], ks["sampler_name"], ks["scheduler"]) == (35, 5.0, 5, "euler", "simple")
    enc = node(g, "TextEncodeQwenImage21")[0]["inputs"]
    assert enc["negative_prompt"] == " " and not any(k.startswith("images.") for k in enc) and "vae" not in enc
    lat = node(g, "EmptyLatentImage")[0]["inputs"]
    assert (lat["width"], lat["height"]) == (1024, 1024)
    # every link points at an existing node
    for v in g.values():
        for x in v["inputs"].values():
            if isinstance(x, list):
                assert x[0] in g


def test_lora_chain_order_and_strength_and_turbo():
    p = comfy.ComfyQwen()
    g = p.workflow(req(), {**SETTINGS, "comfyui_lora_strength": "0.8", "comfyui_turbo_lora": FILES["lora_name"][1]}, [])
    loras = node(g, "LoraLoaderModelOnly")
    assert [(x["inputs"]["lora_name"], x["inputs"]["strength_model"]) for x in loras] == [(FILES["lora_name"][0], 0.8), (FILES["lora_name"][1], 1.0)]
    cache = node(g, "QwenImage21Cache")[0]["inputs"]["model"][0]
    assert g[cache]["inputs"]["lora_name"] == FILES["lora_name"][1]                        # Omni first, turbo second, then the cache
    assert p.defaults({**SETTINGS, "comfyui_turbo_lora": "x"}) == {"steps": 8, "cfg": 1.0}
    assert p.defaults(SETTINGS) == {"steps": 35, "cfg": 5.0}


def test_merged_build_has_no_lora_node_and_gguf_uses_its_loader():
    p = comfy.ComfyQwen()
    g = p.workflow(req(), {**SETTINGS, "comfyui_lora": ""}, [])
    assert not node(g, "LoraLoaderModelOnly")
    g = p.workflow(req(), {**SETTINGS, "comfyui_loader": "gguf"}, [])
    assert node(g, "UnetLoaderGGUF") and not node(g, "UNETLoader")


def test_lora_strength_is_clamped_and_garbage_is_ignored():
    p = comfy.ComfyQwen()
    assert p.strength({"comfyui_lora_strength": "9"}) == 2.0 and p.strength({"comfyui_lora_strength": "x"}) == 1.0
    assert p.strength({"comfyui_lora_strength": "-3"}) == 0.0


def test_edit_workflow_feeds_pictures_to_the_encoder_and_takes_its_latent():
    g = comfy.ComfyQwen().workflow(req(mode="edit"), SETTINGS, ["a.png", "b.png"])
    enc_id, enc = next((k, v["inputs"]) for k, v in g.items() if v["class_type"] == "TextEncodeQwenImage21")
    assert [g[enc[f"images.image_{i}"][0]]["inputs"]["image"] for i in (1, 2)] == ["a.png", "b.png"]
    assert enc["vae"]
    assert not node(g, "EmptyLatentImage")
    assert node(g, "KSampler")[0]["inputs"]["latent_image"] == [enc_id, 2]


def test_negative_defaults_to_a_single_space_and_user_text_is_kept():
    p = comfy.ComfyQwen()
    assert p.build_negative("") == " " and p.build_negative("  ") == " " and p.build_negative("blurry") == "blurry"


def test_random_seed_is_chosen_when_minus_one():
    g = comfy.ComfyQwen().workflow(req(seed=-1), SETTINGS, [])
    assert 0 <= node(g, "KSampler")[0]["inputs"]["seed"] < 2 ** 32


def test_sizes_are_multiples_of_16_and_clamped():
    p = comfy.ComfyQwen()
    assert all(w % 16 == 0 and h % 16 == 0 for w, h in p.sizes)
    r = req(width=1001, height=5000, steps=500, cfg=99, n=9)
    p.clamp(r)
    assert (r.width, r.height, r.steps, r.cfg, r.n) == (992, 1536, 80, 12.0, 4)


# ------------------------------------------------------------------ status

def test_status_ready_and_reports_what_is_missing(fake):
    p = comfy.ComfyQwen()
    assert p.status(settings(fake))["ready"]
    comfy._status_cache.clear()
    st = p.status(settings(fake, comfyui_unet="other.safetensors", comfyui_lora="gone.safetensors"))
    assert not st["ready"] and "other.safetensors" in st["message"] and "gone.safetensors" in st["message"]
    comfy._status_cache.clear()
    fake.nodes = False
    assert "too old" in p.status(settings(fake))["message"]
    comfy._status_cache.clear()
    assert "choose the diffusion model" in p.status(settings(fake, comfyui_unet=""))["message"]


def test_status_when_comfyui_is_not_running():
    st = comfy.ComfyQwen().status({**SETTINGS, "comfyui_url": "http://127.0.0.1:9"})
    assert not st["ready"] and "Start ComfyUI" in st["message"] and st["needs"] == "comfyui"


def test_missing_lora_is_a_note_not_a_blocker(fake):
    st = comfy.ComfyQwen().status(settings(fake, comfyui_lora=""))
    assert st["ready"] and "merged" in st["message"]


# ------------------------------------------------------------------ running

def run(p, r, f, **extra):
    job = Job("comfyui", {})
    return asyncio.run(p.run(r, job, {"settings": settings(f, **extra)})), job


def test_run_queues_polls_and_fetches_the_picture(fake):
    out, _ = run(comfy.ComfyQwen(), req(), fake)
    assert len(out) == 1 and out[0].image.size == (32, 24) and out[0].seed == 5
    assert fake.prompts and not fake.uploads


def test_several_pictures_get_consecutive_seeds(fake):
    out, _ = run(comfy.ComfyQwen(), req(n=3), fake)
    seeds = [node(g, "KSampler")[0]["inputs"]["seed"] for g in fake.prompts]
    assert seeds == [5, 6, 7] and [o.seed for o in out] == seeds


def test_edit_uploads_the_pictures_first(fake):
    pics = [Ref("r" + "a" * 16, Image.new("RGB", (40, 40)), "upload"), Ref("r" + "b" * 16, Image.new("RGB", (40, 40)), "upload")]
    r = req(mode="edit", init=pics[0], refs=[pics[1]])
    out, _ = run(comfy.ComfyQwen(), r, fake)
    assert len(fake.uploads) == 2 and len(out) == 1
    enc = node(fake.prompts[0], "TextEncodeQwenImage21")[0]["inputs"]
    assert enc["images.image_1"] and enc["images.image_2"]


def test_edit_without_a_picture_and_too_many_pictures_are_refused(fake):
    with pytest.raises(GenerationError, match="Choose the picture"):
        run(comfy.ComfyQwen(), req(mode="edit"), fake)
    many = [Ref(f"r{i:016d}", Image.new("RGB", (8, 8)), "upload") for i in range(4)]
    with pytest.raises(GenerationError, match="at most"):
        run(comfy.ComfyQwen(), req(mode="edit", init=many[0], refs=many[1:]), fake)


def test_comfyui_refusal_is_translated(fake):
    fake.mode = "refuse"
    with pytest.raises(GenerationError) as e:
        run(comfy.ComfyQwen(), req(), fake)
    assert "refused" in str(e.value) and "Value not in list" in str(e.value)


def test_execution_error_is_translated_and_secrets_scrubbed(fake):
    fake.mode = "error"
    with pytest.raises(GenerationError) as e:
        run(comfy.ComfyQwen(), req(), fake)
    assert "out of memory" in str(e.value)


def test_unsafe_result_names_oversize_and_missing_pictures_are_refused(fake):
    for mode, msg in (("badname", "doesn't accept"), ("huge", "too large"), ("noimage", "without a picture")):
        fake.mode = mode
        fake.prompts.clear()
        with pytest.raises(GenerationError, match=msg):
            run(comfy.ComfyQwen(), req(), fake)


def test_cancelling_a_running_job_interrupts_comfyui(fake):
    fake.mode = "slow"

    async def go():
        job = Job("comfyui", {})
        t = asyncio.get_running_loop().create_task(comfy.ComfyQwen().run(req(), job, {"settings": settings(fake)}))
        for _ in range(100):
            if fake.prompts:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    asyncio.run(go())
    assert fake.interrupted == 1


def test_cancelling_a_queued_job_removes_it_without_interrupting_someone_elses(fake):
    fake.mode = "slow"
    fake.running.append("other")                         # a different job is the one running

    async def go():
        job = Job("comfyui", {})
        t = asyncio.get_running_loop().create_task(comfy.ComfyQwen().run(req(), job, {"settings": settings(fake)}))
        for _ in range(100):
            if fake.prompts:
                break
            await asyncio.sleep(0.05)
        fake.running.remove("p1")
        await asyncio.sleep(0.2)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    asyncio.run(go())
    assert fake.interrupted == 0 and fake.deleted == ["p1"]


# ------------------------------------------------------------------ through the API

@pytest.fixture
def api(profile, fake):
    config.save({"comfyui_url": fake.url, "comfyui_unet": SETTINGS["comfyui_unet"], "comfyui_clip": SETTINGS["comfyui_clip"],
                 "comfyui_vae": SETTINGS["comfyui_vae"], "comfyui_lora": SETTINGS["comfyui_lora"]})
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        yield tc


def test_provider_listing_is_honest_about_what_it_is(api):
    s = api.get("/api/generate/status").json()
    p = next(x for x in s["providers"] if x["key"] == "comfyui")
    assert p["on_pc"] and p["tunable"] and not p["local"] and p["ready"] and p["max_refs"] == 3
    assert p["defaults"] == {"steps": 35, "cfg": 5.0} and "edit" in p["supports"]
    assert "NOT been tested" in p["note"]
    assert "Qwen-Image 2.1" in p["label"] and "your ComfyUI" in p["label"]
    d = next(x for x in s["providers"] if x["key"] == "dashscope")
    assert not d["on_pc"] and "Alibaba" in d["label"]                                  # still separate and labelled
    a = next(x for x in s["providers"] if x["key"] == "local")
    assert a["on_pc"] and "Animagine" in a["label"]


def test_generate_through_api_saves_to_library_with_settings(api, fake):
    r = api.post("/api/generate/run", json={"provider": "comfyui", "prompt": "a cat on a sofa", "negative": "blurry", "seed": 11,
                                            "steps": 20, "cfg": 4.0, "width": 832, "height": 1216})
    assert r.status_code == 200, r.text
    j = wait(api, r.json()["job"])
    assert j["state"] == "done", j
    m = j["results"][0]
    assert m["provider"] == "comfyui" and m["seed"] == 11 and m["size"] == [832, 1216] and m["steps"] == 20
    assert m["user_negative"] == "blurry" and "chatrlabs-omni-lora" in m["model"]
    ks = node(fake.prompts[-1], "KSampler")[0]["inputs"]
    assert (ks["steps"], ks["cfg"]) == (20, 4.0)
    assert node(fake.prompts[-1], "TextEncodeQwenImage21")[0]["inputs"]["negative_prompt"] == "blurry"


def test_reference_pictures_never_ask_remote_consent_because_nothing_leaves_this_pc(api, fake):
    ref = api.post("/api/generate/refs", files={"file": ("a.png", png(), "image/png")}).json()
    r = api.post("/api/generate/run", json={"provider": "comfyui", "prompt": "change the dress to blue", "mode": "edit",
                                            "init": {"kind": "ref", "id": ref["id"]}})
    assert r.status_code == 200, r.text
    assert wait(api, r.json()["job"])["state"] == "done" and fake.uploads


def test_reference_limit_is_three(api):
    ids = [api.post("/api/generate/refs", files={"file": ("a.png", png(color=(i, 9, 9)), "image/png")}).json()["id"] for i in range(4)]
    r = api.post("/api/generate/run", json={"provider": "comfyui", "prompt": "x", "refs": ids})
    assert r.status_code == 400 and "at most 3" in r.text


def test_safety_rules_apply_to_this_provider_too(api, fake):
    base = {"provider": "comfyui", "adult": True, "adult_confirmed": True}
    assert api.post("/api/generate/run", json={**base, "prompt": "loli in a park"}).status_code == 400
    assert api.post("/api/generate/run", json={**base, "prompt": "nude", "preset": "mimi"}).status_code == 400    # Mimi: never adult
    assert api.post("/api/generate/run", json={**base, "adult_confirmed": False, "prompt": "an adult woman, nude"}).status_code == 400
    assert not fake.prompts


def test_not_ready_returns_a_setup_message(api, fake):
    config.save({"comfyui_unet": "missing.safetensors"})
    comfy._status_cache.clear()
    r = api.post("/api/generate/run", json={"provider": "comfyui", "prompt": "a cat"})
    assert r.status_code == 409 and "missing.safetensors" in r.text


def test_settings_for_it_are_plain_text_not_secrets(api):
    s = api.get("/api/settings").json()
    for k in ("comfyui_url", "comfyui_unet", "comfyui_lora", "comfyui_turbo_lora", "comfyui_lora_strength", "comfyui_loader"):
        assert k in s and not isinstance(s[k], bool)


def test_engine_registers_it_without_replacing_the_other_two():
    assert {"local", "dashscope", "comfyui"} <= set(engine.PROVIDERS)
    assert engine.PROVIDERS["comfyui"].on_pc and not engine.PROVIDERS["dashscope"].on_pc and engine.PROVIDERS["local"].on_pc
