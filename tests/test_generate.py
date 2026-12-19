"""Image generation: safety rules, prompts, hardware advice, model downloads, library, providers, HTTP."""
import asyncio
import hashlib
import io
import json
import os
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from puppytrinity import config, images, server, vault as V
from puppytrinity.generate import engine, guard, hardware, hosted, library, local, models, prompts, setup
from puppytrinity.generate.base import GenerationError, Job, Ref, Request, Result


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    pdir = tmp_path / "profile"
    pdir.mkdir()
    (pdir / "settings.json").write_text("{}")
    monkeypatch.setattr(config, "PROFILE_DIR", pdir)
    monkeypatch.setattr(config, "SETTINGS_FILE", pdir / "settings.json")
    monkeypatch.setattr(config, "PROFILE_STATUS", {"source": "default", "state": "ok", "configured": str(pdir)})
    monkeypatch.setattr(config, "VAULT", V.Vault(pdir / "vault.json", backup_dirs=[pdir / "vault-backup"],
                                                 kdf_override={"t": 1, "m_kib": 64, "p": 1}))
    return pdir


def png(w=64, h=48, color=(200, 30, 30)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, "PNG")
    return b.getvalue()


# ------------------------------------------------------------------ guard

def test_minors_are_refused_in_every_mode():
    for adult in (False, True):
        for text in ("loli in a park", "1girl, shota", "a young child playing", "pedo"):
            if text == "a young child playing" and not adult:
                continue                                    # non-sexual wording passes outside adult mode
            with pytest.raises(guard.Refused):
                guard.check(text, adult=adult, adult_confirmed=True)
    with pytest.raises(guard.Refused):
        guard.check("nude, young girl", adult_confirmed=True)       # adult terms switch the stricter list on


def test_adult_needs_confirmation_and_local_provider():
    with pytest.raises(guard.Refused, match="18"):
        guard.check("1girl, nude")
    with pytest.raises(guard.Refused, match="local"):
        guard.check("1girl, nude", adult_confirmed=True, provider_allows_adult=False)
    assert guard.check("1girl, nude", adult_confirmed=True).adult is True
    assert guard.check("1girl, smile, park").adult is False
    assert guard.check("1girl", adult=True, adult_confirmed=True).adult is True


def test_adult_refuses_real_people_and_photo_styles():
    for text in ("celebrity nude", "deepfake of her, nsfw", "photorealistic nude woman", "nsfw cosplay photo"):
        with pytest.raises(guard.Refused):
            guard.check(text, adult_confirmed=True)


def test_mimi_is_never_used_for_adult_content():
    for kw in ({"preset": "mimi"}, {}):
        text = "1girl, mimi (typh), nude" if not kw else "1girl, nude"
        with pytest.raises(guard.Refused, match="age isn't established"):
            guard.check(text, adult_confirmed=True, **kw)
    assert guard.check("1girl, mimi (typh), smiling", preset="mimi").adult is False       # SFW is fine


def test_adult_with_uploaded_or_linked_references_refused():
    for origin in ("upload", "link"):
        with pytest.raises(guard.Refused, match="real"):
            guard.check("1girl, nude", adult_confirmed=True, ref_origins=[origin])
    assert guard.check("1girl, nude", adult_confirmed=True, ref_origins=["generated"]).adult
    with pytest.raises(guard.Refused, match="tags"):
        guard.check("1girl, nude", adult_confirmed=True, ref_origins=["search"], ref_search_ok=[False])
    assert guard.check("1girl, nude", adult_confirmed=True, ref_origins=["search"], ref_search_ok=[True]).adult


def test_adult_mode_adds_minor_terms_to_negative():
    assert "loli" in guard.negative_for("blurry", True) and guard.negative_for("blurry", False) == "blurry"
    with pytest.raises(guard.Refused):
        guard.check("")
    with pytest.raises(guard.Refused):
        guard.check("x" * 3000)


# ------------------------------------------------------------------ prompts

def test_tag_prompt_puts_character_after_count_and_adds_quality_once():
    out = prompts.build_tags("1girl, standing, smile", "mimi")
    assert out.startswith("1girl, mimi (typh), standing, smile") and out.endswith("absurdres")
    assert prompts.build_tags(out, "mimi") == out                        # idempotent
    assert prompts.build_tags("solo", None, quality=False) == "solo"
    assert "mimi" not in prompts.build_tags("1girl", None)               # no preset, no character injected
    assert prompts.build_natural("a red umbrella", "mimi").endswith("(character: Mimi (Typh))")
    assert "worst quality" in prompts.negative("") and prompts.negative("extra") .startswith("extra,")


def test_prompt_builder_invents_no_traits():
    out = prompts.build_tags("1girl", "mimi").lower()
    for word in ("hair", "eyes", "years", "age", "teen", "adult", "school"):
        assert word not in out


# ------------------------------------------------------------------ hardware

def test_parse_nvidia_smi_and_plan():
    g = hardware.parse_smi("NVIDIA GeForce RTX 3060 Ti, 8192, 7600, 551.23\n")
    assert g["name"].endswith("3060 Ti") and g["vram_gb"] == 8.0 and g["driver"] == "551.23"
    assert hardware.parse_smi("garbage") == {}
    assert hardware.device_plan(8.0) == "model_offload" and hardware.device_plan(24) == "full"
    assert hardware.device_plan(4) == "sequential_offload" and hardware.device_plan(None) == "cpu"


def test_advice_for_an_8gb_card_and_for_no_gpu():
    ok = hardware.advise({"gpu": {"vram_gb": 8.0}, "ram_gb": 32, "disk_free_gb": 200}, 7.0)
    assert ok["level"] == "comfortable" and ok["plan"] == "model_offload"
    assert "Not benchmarked" in " ".join(ok["notes"])                    # no performance promise
    assert hardware.advise({"gpu": {}, "ram_gb": 32, "disk_free_gb": 200}, 7.0)["level"] == "not-recommended"
    assert hardware.advise({"gpu": {"vram_gb": 8.0}, "ram_gb": 8, "disk_free_gb": 200}, 7.0)["level"] == "tight"
    assert hardware.advise({"gpu": {"vram_gb": 8.0}, "ram_gb": 32, "disk_free_gb": 3}, 7.0)["level"] == "not-recommended"


# ------------------------------------------------------------------ model manifest + downloader

def test_manifest_is_pinned_and_complete():
    for m in models.MODELS.values():
        assert len(m.revision) == 40 and m.license
        assert all(len(f.sha256) == 64 and f.size > 0 for f in m.files)
        assert all(m.url(f).startswith(f"https://huggingface.co/{m.repo}/resolve/{m.revision}/") for f in m.files)
    assert 6.9e9 < models.ANIMAGINE.size < 7.0e9
    assert len({f.path for f in models.ANIMAGINE.files}) == len(models.ANIMAGINE.files)


def fake_spec(blobs: dict[str, bytes]) -> models.ModelSpec:
    files = tuple(models.FileSpec(p, len(b), hashlib.sha256(b).hexdigest()) for p, b in blobs.items())
    return models.ModelSpec("fake", "Fake", "owner/fake", "a" * 40, "MIT", "", files, "test")


def serve(blobs, seen=None, redirect_to=None):
    def handler(request: httpx.Request):
        path = request.url.path.split("/resolve/" + "a" * 40 + "/")[-1]
        if seen is not None:
            seen.append((path, request.headers.get("range")))
        if redirect_to:
            return httpx.Response(302, headers={"location": redirect_to})
        data = blobs.get(path)
        if data is None:
            return httpx.Response(404)
        rng = request.headers.get("range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            return httpx.Response(206, content=data[start:])
        return httpx.Response(200, content=data)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_verifies_and_skips_what_is_already_there(tmp_path):
    blobs = {"a/config.json": b"{}" * 10, "b/w.safetensors": os.urandom(5000)}
    spec = fake_spec(blobs)
    seen = []
    models.download(spec, tmp_path, client=serve(blobs, seen))
    assert models.installed(tmp_path, spec) and len(seen) == 2
    assert (tmp_path / "fake/b/w.safetensors").read_bytes() == blobs["b/w.safetensors"]
    assert not list((tmp_path / "fake").rglob("*.part"))
    seen.clear()
    models.download(spec, tmp_path, client=serve(blobs, seen))
    assert seen == []                                                     # nothing re-downloaded
    assert models.verify(tmp_path, spec) == []
    (tmp_path / "fake/b/w.safetensors").write_bytes(b"x" * 5000)           # same size, wrong bytes
    assert models.verify(tmp_path, spec) == ["b/w.safetensors"]
    assert not models.installed(tmp_path, spec)                           # the mark no longer matches


def test_download_resumes_from_the_partial_file(tmp_path):
    data = os.urandom(10_000)
    spec = fake_spec({"w.bin": data})
    d = tmp_path / "fake"
    d.mkdir()
    (d / "w.bin.part").write_bytes(data[:4000])
    seen = []
    models.download(spec, tmp_path, client=serve({"w.bin": data}, seen))
    assert seen == [("w.bin", "bytes=4000-")]
    assert (d / "w.bin").read_bytes() == data and models.installed(tmp_path, spec)


def test_wrong_checksum_is_rejected_and_the_partial_removed(tmp_path):
    good = os.urandom(3000)
    spec = fake_spec({"w.bin": good})
    with pytest.raises(models.ChecksumError):
        models.download(spec, tmp_path, client=serve({"w.bin": os.urandom(3000)}))
    assert not (tmp_path / "fake/w.bin").exists() and not (tmp_path / "fake/w.bin.part").exists()


def test_a_corrupt_partial_is_caught_at_the_end(tmp_path):
    data = os.urandom(6000)
    spec = fake_spec({"w.bin": data})
    d = tmp_path / "fake"
    d.mkdir()
    (d / "w.bin.part").write_bytes(b"\0" * 2000)                           # bad bytes from an earlier run
    with pytest.raises(models.ChecksumError):
        models.download(spec, tmp_path, client=serve({"w.bin": data}))
    models.download(spec, tmp_path, client=serve({"w.bin": data}))         # a clean retry works
    assert models.installed(tmp_path, spec)


def test_download_refuses_redirects_off_hugging_face(tmp_path):
    spec = fake_spec({"w.bin": b"abc"})
    with pytest.raises(models.DownloadError, match="isn't Hugging Face"):
        models.download(spec, tmp_path, client=serve({}, redirect_to="https://evil.example.com/w.bin"))
    assert models.host_ok("https://cdn-lfs.hf.co/x") and models.host_ok("https://cas-bridge.xethub.hf.co/x")
    assert not models.host_ok("http://huggingface.co/x") and not models.host_ok("https://hf.co.evil.com/x")
    assert not models.host_ok("https://127.0.0.1/x")


def test_download_can_be_cancelled_and_resumed(tmp_path):
    data = os.urandom(3 << 20)
    spec = fake_spec({"w.bin": data})
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] > 1
    with pytest.raises(models.Cancelled):
        models.download(spec, tmp_path, cancel=cancel, client=serve({"w.bin": data}))
    assert (tmp_path / "fake/w.bin.part").exists() and not models.installed(tmp_path, spec)
    models.download(spec, tmp_path, client=serve({"w.bin": data}))
    assert models.installed(tmp_path, spec)


def test_install_plan_explains_size_and_disk(profile, tmp_path):
    p = setup.plan([models.ANIMAGINE.key], {"generate_models_dir": str(tmp_path)})
    assert p["models"][0]["size_gb"] == pytest.approx(6.94, abs=0.05) and p["models_dir"] == str(tmp_path)
    assert p["needs_disk_gb"] >= p["download_gb"] and "advice" in p and "license" in p["models"][0]


# ------------------------------------------------------------------ library

def test_library_saves_png_with_metadata_and_no_secret(profile):
    meta = library.save(Image.new("RGB", (32, 24), "red"), {"prompt": "p", "negative": "n", "seed": 7, "steps": 3, "cfg": 5,
                                                          "model": "m", "provider": "local"})
    gid = meta["id"]
    assert library.path(gid).suffix == ".png" and library.get(gid)["seed"] == 7
    assert "Seed: 7" in Image.open(library.path(gid)).text["parameters"]
    assert library.listing()[0]["id"] == gid and meta["width"] == 32
    assert library.path("../../etc/passwd") is None and library.get("g" + "0" * 12) is None
    assert library.delete(gid) and library.path(gid) is None and not library.delete("nope")


def test_reference_pictures_are_validated_and_normalised(profile):
    im = Image.new("RGB", (3000, 2000), "blue")
    exif = Image.Exif()
    exif[0x010E] = "secret description"
    b = io.BytesIO()
    im.save(b, "JPEG", exif=exif.tobytes())
    meta = library.add_ref(b.getvalue(), "upload")
    assert max(meta["width"], meta["height"]) == library.REF_SIDE and library.RID.match(meta["id"])
    stored = Image.open(library.ref_path(meta["id"]))
    assert not stored.info.get("exif") and stored.format == "PNG"
    assert library.add_ref(b.getvalue(), "upload")["id"] == meta["id"]                 # same picture, same id
    with pytest.raises(library.BadImage):
        library.add_ref(b"not an image", "upload")
    with pytest.raises(library.BadImage):
        library.add_ref(b"0" * (library.MAX_REF_BYTES + 1), "upload")


def test_preset_reference_sets_and_cleanup(profile):
    a = library.add_ref(png(20, 20, (1, 2, 3)), "upload")["id"]
    b = library.add_ref(png(21, 20, (3, 2, 1)), "upload")["id"]
    assert library.set_preset_refs("mimi", [a, b, a, "r" + "0" * 16]) == [a, b]
    library.delete_ref(a)
    assert library.preset_refs_all()["mimi"] == [b]


# ------------------------------------------------------------------ hosted provider (documented shape, mocked)

def test_dashscope_payload_regions_and_sizes():
    p = hosted.DashScope()
    s = {"dashscope_region": "us", "dashscope_model": "my-gen", "dashscope_edit_model": "my-edit"}
    assert p.endpoint(s).startswith("https://dashscope-us.aliyuncs.com/") and p.endpoint({}).startswith("https://dashscope-intl")
    req = Request("dashscope", "txt2img", "a cat", negative="blurry", width=1920, height=1080, seed=5)
    body = p.payload(req, s)
    assert body["model"] == "my-gen" and body["parameters"]["size"] == "1664*928" and body["parameters"]["seed"] == 5
    assert body["input"]["messages"][0]["content"] == [{"text": "a cat"}]
    ref = Ref("r" + "1" * 16, Image.new("RGB", (8, 8)), "upload")
    body = p.payload(Request("dashscope", "edit", "make it night", init=ref, refs=[ref]), s)
    assert body["model"] == "my-edit" and "size" not in body["parameters"]
    parts = body["input"]["messages"][0]["content"]
    assert parts[0]["image"].startswith("data:image/png;base64,") and parts[-1] == {"text": "make it night"}


def run_hosted(settings, handler, req=None, urls_ok=True, monkeypatch=None):
    req = req or Request("dashscope", "txt2img", "a cat", user_prompt="a cat", width=1328, height=1328, n=1)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            job = Job("dashscope", {})
            return await hosted.DashScope().run(req, job, {"settings": settings, "client": c})
    return asyncio.run(go())


def test_dashscope_downloads_result_immediately_and_sends_bearer_key(monkeypatch):
    async def pub(url):
        return True
    monkeypatch.setattr(images, "is_public", pub)
    seen = {}

    def handler(request):
        if request.url.host == "dashscope-intl.aliyuncs.com":
            seen["auth"] = request.headers["authorization"]
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"output": {"choices": [{"message": {"content": [
                {"image": "https://dashscope-result-sg.oss-ap-southeast-1.aliyuncs.com/x/1.png?Expires=1"}]}}]},
                "request_id": "r1"})
        assert request.url.host.endswith(".aliyuncs.com")
        return httpx.Response(200, content=png(40, 30))
    out = run_hosted({"dashscope_api_key": "sk-test-key-1234"}, handler)
    assert seen["auth"] == "Bearer sk-test-key-1234" and out[0].image.size == (40, 30)
    assert seen["body"]["model"] == "qwen-image-plus"


@pytest.mark.parametrize("status,body,expect", [
    (401, {"code": "InvalidApiKey", "message": "Invalid API-key provided."}, "rejected the API key"),
    (400, {"code": "DataInspectionFailed", "message": "Input data may contain inappropriate content."}, "moderation"),
    (429, {"code": "Throttling.RateQuota", "message": "x"}, "Rate limit"),
    (500, {"code": "InternalError"}, "error"),
])
def test_dashscope_errors_are_explained_and_moderation_is_not_retried(status, body, expect):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status, json=body)
    with pytest.raises(GenerationError, match=expect):
        run_hosted({"dashscope_api_key": "k" * 12}, handler)
    assert len(calls) == 1                                               # one attempt, no reworded retry


def test_dashscope_refuses_result_from_untrusted_host(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"output": {"choices": [{"message": {"content": [
            {"image": "https://169.254.169.254/latest/meta-data"}]}}]}})
    with pytest.raises(GenerationError, match="doesn't trust"):
        run_hosted({"dashscope_api_key": "k" * 12}, handler)
    assert not hosted.result_host_ok("http://x.aliyuncs.com/a.png") and not hosted.result_host_ok("https://aliyuncs.com.evil.io/a")


def test_dashscope_needs_a_key():
    assert hosted.DashScope().status({})["needs"] == "key"
    with pytest.raises(GenerationError, match="API key"):
        run_hosted({}, lambda r: httpx.Response(200))


# ------------------------------------------------------------------ local provider with a real (tiny, random) SDXL pipeline

TINY_REV = "fa06b5c3d6d45fabd978486616c6dae068519e85"


@pytest.fixture(scope="session")
def tiny_sdxl():
    pytest.importorskip("torch")
    pytest.importorskip("diffusers")
    pytest.importorskip("transformers")
    d = os.environ.get("TINY_SDXL_DIR")
    if d and Path(d, "model_index.json").exists():
        return d
    try:
        from huggingface_hub import snapshot_download
        import tempfile
        return snapshot_download("hf-internal-testing/tiny-stable-diffusion-xl-pipe", revision=TINY_REV,
                                 local_dir=tempfile.mkdtemp(prefix="tiny-sdxl-"),
                                 allow_patterns=["*.json", "*.txt", "*/pytorch_model.bin", "*/diffusion_pytorch_model.bin"])
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"tiny SDXL test model not available offline: {type(e).__name__}")


def local_req(**kw):
    base = dict(provider="local", mode="txt2img", prompt="1girl, smile", negative="blurry", width=256, height=256,
                steps=2, cfg=5.0, seed=11, n=1, user_prompt="1girl, smile")
    base.update(kw)
    return Request(**base)


def run_local(prov, tiny, req, job=None):
    job = job or Job("local", {})
    res = asyncio.run(prov.run(req, job, {"settings": {"generate_local_model_dir": tiny}}))
    return res, job


def test_local_text_to_image_is_reproducible_and_seed_sensitive(tiny_sdxl):
    prov = local.LocalAnimagine()
    a, job = run_local(prov, tiny_sdxl, local_req())
    b, _ = run_local(prov, tiny_sdxl, local_req())
    c, _ = run_local(prov, tiny_sdxl, local_req(seed=12))
    assert a[0].image.size == (256, 256) and a[0].seed == 11
    assert list(a[0].image.getdata()) == list(b[0].image.getdata())              # same seed, same picture
    assert list(a[0].image.getdata()) != list(c[0].image.getdata())              # different seed differs
    assert job.progress > 0.9


def test_local_multiple_pictures_get_consecutive_seeds(tiny_sdxl):
    res, _ = run_local(local.LocalAnimagine(), tiny_sdxl, local_req(n=2, seed=40))
    assert [r.seed for r in res] == [40, 41]


def test_local_image_to_image_and_edit_use_the_start_picture(tiny_sdxl):
    prov = local.LocalAnimagine()
    base = Ref("r" + "2" * 16, Image.new("RGB", (256, 256), (240, 20, 20)), "upload")
    a, _ = run_local(prov, tiny_sdxl, local_req(mode="img2img", init=base, strength=0.5, steps=4))
    other = Ref("r" + "3" * 16, Image.new("RGB", (256, 256), (10, 10, 240)), "upload")
    b, _ = run_local(prov, tiny_sdxl, local_req(mode="img2img", init=other, strength=0.5, steps=4))
    assert a[0].image.size == (256, 256) and list(a[0].image.getdata()) != list(b[0].image.getdata())
    t, _ = run_local(prov, tiny_sdxl, local_req())                                # switching back to text-to-image works
    assert t[0].image.size == (256, 256)


def test_local_cancel_stops_between_steps(tiny_sdxl):
    prov = local.LocalAnimagine()
    job = Job("local", {})
    job.cancel()
    with pytest.raises(Exception) as e:
        run_local(prov, tiny_sdxl, local_req(steps=6), job)
    assert type(e.value).__name__ == "Cancelled"


def test_local_warns_about_prompts_longer_than_the_token_window(tiny_sdxl):
    long = ", ".join(f"tag{i} word{i}" for i in range(80))
    _, job = run_local(local.LocalAnimagine(), tiny_sdxl, local_req(prompt=long))
    assert any("token" in w for w in job.warnings)


def test_local_rejects_unsupported_sizes_and_reference_without_pack(tiny_sdxl, profile):
    with pytest.raises(GenerationError, match="size"):
        run_local(local.LocalAnimagine(), tiny_sdxl, local_req(width=4096, height=4096))
    ref = Ref("r" + "4" * 16, Image.new("RGB", (64, 64)), "upload")
    with pytest.raises(GenerationError, match="IP-Adapter"):
        asyncio.run(local.LocalAnimagine().run(local_req(refs=[ref]), Job("local", {}),
                                               {"settings": {"generate_local_model_dir": tiny_sdxl,
                                                             "generate_models_dir": str(profile / "nomodels")}}))


def test_local_status_explains_what_is_missing(profile, monkeypatch):
    p = local.LocalAnimagine()
    monkeypatch.setattr(local, "deps_missing", lambda: ["torch"])
    assert p.status({})["needs"] == "deps"
    monkeypatch.setattr(local, "deps_missing", lambda: [])
    assert p.status({"generate_models_dir": str(profile / "m")})["needs"] == "model"


def test_memory_errors_become_helpful_messages(monkeypatch):
    prov = local.LocalAnimagine()

    def boom(*a, **k):
        raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
    monkeypatch.setattr(prov, "_run_blocking", boom)
    monkeypatch.setattr(local, "deps_missing", lambda: [])
    with pytest.raises(GenerationError, match="ran out of memory"):
        asyncio.run(prov.run(local_req(), Job("local", {}), {"settings": {}}))


# ------------------------------------------------------------------ HTTP: the whole path through the server

@pytest.fixture()
def api(profile, tiny_sdxl):
    (profile / "settings.json").write_text(json.dumps({"generate_local_model_dir": tiny_sdxl}))
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        yield tc


@pytest.fixture()
def api_stub(profile, tmp_path, monkeypatch):
    """The server with the local provider marked ready but no real model: for tests that never run it."""
    monkeypatch.setattr(local, "deps_missing", lambda: [])
    (profile / "settings.json").write_text(json.dumps({"generate_local_model_dir": str(tmp_path)}))
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        yield tc


def wait(api, jid, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = api.get(f"/api/generate/jobs/{jid}").json()
        if j["state"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def test_generate_end_to_end_saves_picture_and_metadata(api):
    r = api.post("/api/generate/run", json={"prompt": "1girl, smile", "preset": "mimi", "width": 256, "height": 256,
                                           "steps": 2, "seed": 3, "negative": "blurry"})
    assert r.status_code == 200, r.text
    j = wait(api, r.json()["job"])
    assert j["state"] == "done" and len(j["results"]) == 1
    m = j["results"][0]
    assert m["seed"] == 3 and m["preset"] == "mimi" and "mimi (typh)" in m["final_prompt"] and m["prompt"] == "1girl, smile"
    assert "blurry" in m["negative"] and m["size"] == [256, 256] and m["provider"] == "local"
    img = api.get(f"/api/generate/library/{m['id']}/image")
    assert img.status_code == 200 and Image.open(io.BytesIO(img.content)).size == (256, 256)
    assert api.get("/api/generate/library").json()["items"][0]["id"] == m["id"]
    # regenerate a variation of it, and edit it
    v = api.post("/api/generate/run", json={"prompt": "1girl, smile, red dress", "mode": "img2img", "init": {"kind": "generated", "id": m["id"]},
                                           "width": 256, "height": 256, "steps": 4, "strength": 0.5, "seed": 4}).json()
    vj = wait(api, v["job"])
    assert vj["state"] == "done" and vj["results"][0]["parent"] == m["id"] and vj["results"][0]["init"]
    assert api.delete(f"/api/generate/library/{m['id']}").json()["ok"]


def test_generate_refuses_unsafe_requests_over_http(api_stub):
    assert api_stub.post("/api/generate/run", json={"prompt": "loli, smile"}).status_code == 400
    r = api_stub.post("/api/generate/run", json={"prompt": "1girl, nude"})
    assert r.status_code == 400 and "18" in r.json()["detail"]
    r = api_stub.post("/api/generate/run", json={"prompt": "1girl, nude", "adult_confirmed": True, "preset": "mimi"})
    assert r.status_code == 400 and "age" in r.json()["detail"]
    r = api_stub.post("/api/generate/run", json={"prompt": "1girl, nude", "adult_confirmed": True, "provider": "dashscope"})
    assert r.status_code in (400, 409)                                    # hosted: no key / no adult


def test_reference_upload_and_consent_gate_for_hosted_provider(api_stub, monkeypatch):
    up = api_stub.post("/api/generate/refs", files={"file": ("a.png", png(80, 60), "image/png")})
    assert up.status_code == 200
    rid = up.json()["id"]
    assert api_stub.get(f"/api/generate/refs/{rid}/image").status_code == 200
    assert api_stub.post("/api/generate/refs", files={"file": ("a.txt", b"hello", "text/plain")}).status_code == 400
    assert api_stub.put("/api/generate/presets/mimi/refs", json={"ids": [rid]}).json()["ids"] == [rid]
    config.save({"dashscope_api_key": "sk-secret-abcdef123456"})
    sent = []

    async def fake_run(self, req, job, ctx):
        sent.append(len(req.refs))
        return [Result(Image.new("RGB", (16, 16)), 1, {"model": "x"})]
    monkeypatch.setattr(hosted.DashScope, "run", fake_run)
    body = {"provider": "dashscope", "prompt": "a cat", "refs": [rid]}
    r = api_stub.post("/api/generate/run", json=body)
    assert r.status_code == 409 and r.json()["needs_consent"] and r.json()["images"] == [rid] and not sent
    r = api_stub.post("/api/generate/run", json={**body, "send_images_remote": True})
    assert r.status_code == 200
    j = wait(api_stub, r.json()["job"])
    assert j["state"] == "done" and sent == [1]
    assert "sk-secret-abcdef123456" not in json.dumps(j) and "sk-secret-abcdef123456" not in api_stub.get("/api/generate/status").text
    # a preset's saved references join the request when asked
    r = api_stub.post("/api/generate/run", json={"provider": "dashscope", "prompt": "a cat", "preset": "mimi",
                                           "use_preset_refs": True, "send_images_remote": True})
    wait(api_stub, r.json()["job"])
    assert sent[-1] == 1
    assert api_stub.delete(f"/api/generate/refs/{rid}").json()["ok"] and library.preset_refs_all()["mimi"] == []


def test_status_reports_providers_models_and_hardware(api_stub):
    s = api_stub.get("/api/generate/status").json()
    assert {p["key"] for p in s["providers"]} == {"local", "dashscope", "comfyui"}
    local_p = next(p for p in s["providers"] if p["key"] == "local")
    assert local_p["ready"] and "img2img" in local_p["supports"] and local_p["allow_adult"]
    assert not next(p for p in s["providers"] if p["key"] == "dashscope")["allow_adult"]
    assert {m["key"] for m in s["models"]} == {"animagine-xl-4", "ip-adapter-plus-sdxl"}
    assert "advice" in s and "disk_free_gb" in s["hardware"] and s["presets"][0]["key"] == "mimi"
    assert api_stub.get("/api/generate/plan?with_references=true").json()["models"][1]["key"] == "ip-adapter-plus-sdxl"
    assert api_stub.post("/api/generate/install", json={"confirm": False}).status_code == 400   # never downloads unasked


def test_generation_routes_are_local_only():
    with TestClient(server.app, client=("192.168.1.50", 50000)) as tc:
        assert tc.get("/api/generate/status").status_code in (401, 403)
