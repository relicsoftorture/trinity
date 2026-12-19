"""Generate: Reuse / Vary restore the original settings; local redraw is not instruction editing.
The browser logic (genPlan) is run with node against the real page source."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from puppytrinity.generate import hosted, library
from puppytrinity.generate.base import Request, Result
from test_generate import api_stub, profile, png, wait    # noqa: F401  (fixtures)

HTML = (Path(__file__).resolve().parents[1] / "puppytrinity" / "static" / "index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


# ------------------------------------------------------------- backend: what is stored and accepted

def test_metadata_keeps_the_users_negative_separately_from_model_defaults(api_stub, monkeypatch):
    seen = {}

    async def fake_run(self, req, job, ctx):
        seen["req"] = req
        return [Result(Image.new("RGB", (16, 16)), req.seed, {"model": "qwen-image-plus"})]
    monkeypatch.setattr(hosted.DashScope, "run", fake_run)
    from puppytrinity import config
    config.save({"dashscope_api_key": "sk-test-abcdef123456"})
    r = api_stub.post("/api/generate/run", json={"provider": "dashscope", "prompt": "a cat", "negative": "blurry, text",
                                                 "width": 1328, "height": 1328, "seed": 77, "adult": False})
    m = wait(api_stub, r.json()["job"])["results"][0]
    assert m["user_negative"] == "blurry, text" and m["provider"] == "dashscope" and m["model"] == "qwen-image-plus"
    assert m["seed"] == 77 and m["size"] == [1328, 1328] and m["mode"] == "txt2img"


def test_hosted_model_can_be_pinned_per_request_and_is_validated(api_stub, monkeypatch):
    got = {}

    async def fake_run(self, req, job, ctx):
        got["model"] = self.model_for(req, ctx["settings"])
        return [Result(Image.new("RGB", (16, 16)), 1, {"model": got["model"]})]
    monkeypatch.setattr(hosted.DashScope, "run", fake_run)
    from puppytrinity import config
    config.save({"dashscope_api_key": "sk-test-abcdef123456", "dashscope_model": "current-model"})
    base = {"provider": "dashscope", "prompt": "a cat"}
    wait(api_stub, api_stub.post("/api/generate/run", json=base).json()["job"])
    assert got["model"] == "current-model"
    wait(api_stub, api_stub.post("/api/generate/run", json={**base, "model": "qwen-image-2.0"}).json()["job"])
    assert got["model"] == "qwen-image-2.0"                       # the model the picture was first made with
    for bad in ("../x", "a b", "x" * 80, "http://evil", ";rm"):
        assert api_stub.post("/api/generate/run", json={**base, "model": bad}).status_code == 422


def test_local_model_mismatch_is_reported_not_silent(api_stub):
    r = api_stub.post("/api/generate/run", json={"prompt": "1girl", "model": "some-older-model", "width": 256, "height": 256})
    assert r.status_code == 200 and any("some-older-model" in w for w in r.json()["warnings"])


def test_local_model_cannot_do_instruction_edit(api_stub):
    up = api_stub.post("/api/generate/refs", files={"file": ("a.png", png(), "image/png")}).json()["id"]
    r = api_stub.post("/api/generate/run", json={"prompt": "make her hair blue", "mode": "edit", "init": {"kind": "ref", "id": up}})
    assert r.status_code == 400 and "can't follow edit instructions" in r.json()["detail"]
    s = api_stub.get("/api/generate/status").json()
    loc = next(p for p in s["providers"] if p["key"] == "local")
    ds = next(p for p in s["providers"] if p["key"] == "dashscope")
    assert "edit" not in loc["supports"] and "img2img" in loc["supports"] and "edit" in ds["supports"]


# ------------------------------------------------------------- browser logic: genPlan under node

def plan(m, ctx, opts=None):
    src = re.search(r"function genPlan\(.*?\n}\n", HTML, re.S).group(0)
    js = src + f"\nconsole.log(JSON.stringify(genPlan({json.dumps(m)}, {json.dumps(ctx)}, {json.dumps(opts or {})})));"
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


LOCAL = {"key": "local", "label": "Local", "supports": ["txt2img", "img2img", "refs"], "sizes": [[1024, 1024], [832, 1216]]}
QWEN = {"key": "dashscope", "label": "Qwen", "supports": ["txt2img", "edit", "refs"], "sizes": [[1328, 1328], [1664, 928]]}
CTX = {"providers": [LOCAL, QWEN], "currentProvider": "local", "refs": ["r" + "a" * 16, "r" + "b" * 16, "r" + "c" * 16],
       "presets": ["mimi"]}
ORIGINAL = {"id": "g1", "prompt": "1girl, red dress", "negative": "lowres, bad anatomy, blurry, text", "user_negative": "blurry, text",
            "provider": "local", "model": "animagine-xl-4.0@abc", "mode": "img2img", "seed": 1234, "steps": 33, "cfg": 6.5,
            "size": [832, 1216], "strength": 0.35, "preset": "mimi", "adult": False, "init": "r" + "a" * 16,
            "refs": [{"id": "r" + "b" * 16, "origin": "search"}, {"id": "r" + "c" * 16, "origin": "upload"}], "ref_scale": 0.8}


@pytest.mark.skipif(NODE is None, reason="node not installed")
class TestPlan:
    def test_reuse_restores_every_setting(self):
        p = plan(ORIGINAL, CTX)
        assert (p["provider"], p["mode"], p["prompt"], p["negative"]) == ("local", "img2img", "1girl, red dress", "blurry, text")
        assert (p["size"], p["steps"], p["cfg"], p["seed"], p["strength"]) == ("832x1216", 33, 6.5, 1234, 0.35)
        assert p["preset"] == "mimi" and p["refs"] == ["r" + "b" * 16, "r" + "c" * 16] and p["init"] == "r" + "a" * 16
        assert p["refScale"] == 0.8 and p["model"] == "animagine-xl-4.0@abc" and p["warnings"] == []

    def test_vary_is_identical_except_for_a_new_seed(self):
        v = plan(ORIGINAL, CTX, {"vary": True})
        r = plan(ORIGINAL, CTX)
        assert v["seed"] == -1 and v["parent"] == "g1" and v["n"] == 1
        for k in ("provider", "mode", "prompt", "negative", "size", "steps", "cfg", "strength", "preset", "refs", "init", "refScale", "model"):
            assert v[k] == r[k], k

    def test_negative_is_the_users_not_the_combined_one(self):
        assert plan(ORIGINAL, CTX)["negative"] == "blurry, text"             # not "lowres, bad anatomy, ..." (those are re-added)

    def test_old_pictures_without_user_negative_warn(self):
        old = {k: v for k, v in ORIGINAL.items() if k != "user_negative"}
        p = plan(old, CTX)
        assert p["negative"] == "" and any("negative" in w for w in p["warnings"])

    def test_switching_providers_between_sessions(self):
        hosted_pic = {**ORIGINAL, "provider": "dashscope", "model": "qwen-image-plus", "mode": "txt2img", "size": [1664, 928],
                      "init": None, "refs": [], "strength": None}
        p = plan(hosted_pic, {**CTX, "currentProvider": "local"})
        assert p["provider"] == "dashscope" and p["size"] == "1664x928" and p["model"] == "qwen-image-plus" and p["mode"] == "txt2img"
        # the provider has since been removed: falls back loudly, never silently
        gone = plan(hosted_pic, {**CTX, "providers": [LOCAL]})
        assert gone["provider"] == "local" and any("isn't available" in w for w in gone["warnings"]) and gone["size"] is None
        # size the new provider doesn't offer is not forced
        odd = plan({**ORIGINAL, "size": [999, 999]}, CTX)
        assert odd["size"] is None and any("999x999" in w for w in odd["warnings"])

    def test_deleted_references_and_start_picture_are_reported(self):
        ctx = {**CTX, "refs": ["r" + "b" * 16]}
        p = plan(ORIGINAL, ctx)
        assert p["refs"] == ["r" + "b" * 16] and p["init"] is None
        assert any("reference" in w for w in p["warnings"]) and any("start picture" in w for w in p["warnings"])

    def test_adult_mode_is_never_restored_silently(self):
        p = plan({**ORIGINAL, "adult": True}, CTX)
        assert any("adult mode" in w for w in p["warnings"])
        assert "adult" not in p                                              # the page unticks the box; the person re-confirms

    def test_old_local_edit_is_shown_as_the_redraw_it_was(self):
        p = plan({**ORIGINAL, "mode": "edit"}, CTX)
        assert p["mode"] == "img2img" and any("redraw" in w for w in p["warnings"])

    def test_use_as_start_picks_edit_only_where_it_is_real(self):
        ctx = {**CTX, "selfRef": "r" + "c" * 16}
        local_p = plan(ORIGINAL, ctx, {"asStart": True})
        assert local_p["mode"] == "img2img" and local_p["init"] == "r" + "c" * 16 and local_p["parent"] == "g1"
        qwen_p = plan({**ORIGINAL, "provider": "dashscope", "mode": "txt2img", "size": [1328, 1328], "init": None}, ctx, {"asStart": True})
        assert qwen_p["mode"] == "edit"

    def test_unsupported_mode_falls_back_to_a_new_picture_with_a_warning(self):
        p = plan({**ORIGINAL, "provider": "dashscope", "mode": "img2img", "size": [1328, 1328]}, CTX)
        assert p["mode"] == "txt2img" and any("can't do" in w for w in p["warnings"])


def test_page_wires_vary_and_reuse_through_the_plan():
    assert "await genReuse(m,a===\"vary\")" in HTML and "genPlan(m," in HTML
    assert "Redraw from a picture" in HTML and "Edit by instruction (hosted)" in HTML
    body = re.search(r"function genBody\(consent\)\{.*?\n\}", HTML, re.S).group(0)
    assert "ref_scale" in body and "parent" in body and "model:" in body
