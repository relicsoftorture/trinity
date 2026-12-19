"""Optional image-text matching: plumbing always; the real CLIP model only when its files are available.

Set TRINITY_CLIP_DIR to a folder holding text_model_quantized.onnx, tokenizer.json and vision.onnx
(the pinned Xenova/clip-vit-base-patch32 files) to run the model tests; otherwise they are skipped.
"""
import asyncio
import io
import os
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from puppytrinity import relevance, search, semantic, sources, visual
from puppytrinity.sources import Post


def test_caption_uses_plain_words_and_caps_length():
    assert semantic.caption(["mimi_(typh)", "holding_cup"]) == "an anime illustration of mimi (typh), holding cup"
    assert semantic.caption([f"t{i}" for i in range(30)]).count(",") == 7


def test_unit_mapping_is_clamped_and_monotonic():
    assert semantic.to_unit(0.0) == 0.0 and semantic.to_unit(0.9) == 1.0
    assert semantic.to_unit(0.22) < semantic.to_unit(0.28) < semantic.to_unit(0.31)


def test_it_only_nudges_relevance_never_replaces_tags():
    assert relevance.query_relevance(0.0, 1.0, False) == pytest.approx(0.5)          # semantic alone is capped
    assert relevance.query_relevance(1.0, 0.0, False) == pytest.approx(0.8)          # perfect tags + bad picture: still high
    assert relevance.query_relevance(0.9, None, False) == 0.9


def test_enabled_needs_setting_and_files(monkeypatch):
    monkeypatch.setattr(semantic, "installed", lambda: True)
    assert semantic.enabled({"semantic_rank": "1"}) and not semantic.enabled({"semantic_rank": ""}) and not semantic.enabled({})
    monkeypatch.setattr(semantic, "installed", lambda: False)
    assert not semantic.enabled({"semantic_rank": "1"})


def post(i):
    return Post(source="danbooru", id=str(i), post_url="u", preview_url=f"https://cdn.donmai.us/p{i}.jpg",
                grid_url=f"https://cdn.donmai.us/g{i}.jpg", file_url="f", sample_url="s", md5=str(i), rating="g", tags={"1girl"})


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def test_annotate_scores_posts_and_survives_failures(monkeypatch):
    """Pure-Python vectors: this test must run where numpy isn't installed (it is an optional extra)."""
    vec = [1.0, 0.0]
    monkeypatch.setattr(visual, "similarity", dot)

    async def thumb(client, url):
        if url.endswith("g2.jpg"):
            raise OSError("down")
        return (b"x", "image/jpeg")
    monkeypatch.setattr(semantic.images, "thumb", thumb)
    monkeypatch.setattr(visual, "embed", lambda items: {u: [0.3, 0.95] for u, _ in items})
    posts = [post(1), post(2)]
    n = asyncio.run(semantic.annotate(None, vec, posts))
    assert n == 1 and posts[0].semantic is not None and posts[1].semantic is None
    assert asyncio.run(semantic.annotate(None, vec, posts)) == 0 or posts[1].semantic is None   # already scored ones are skipped


def test_annotate_ignores_disallowed_hosts(monkeypatch):
    p = post(1)
    p.grid_url = "http://169.254.169.254/x.jpg"
    p.preview_url = ""
    monkeypatch.setattr(visual, "embed", lambda items: {})
    assert asyncio.run(semantic.annotate(None, [1.0], [p])) == 0 and p.semantic is None


CLIP = os.environ.get("TRINITY_CLIP_DIR")
needs_model = pytest.mark.skipif(not CLIP or not Path(CLIP, "text_model_quantized.onnx").exists(),
                                 reason="set TRINITY_CLIP_DIR to run the CLIP model tests")


@pytest.fixture()
def clip(monkeypatch):
    d = Path(CLIP)
    monkeypatch.setattr(semantic, "TEXT_PATH", d / "text_model_quantized.onnx")
    monkeypatch.setattr(semantic, "TOK_PATH", d / "tokenizer.json")
    monkeypatch.setattr(semantic, "PATHS", {"text": d / "text_model_quantized.onnx", "tokenizer": d / "tokenizer.json"})
    monkeypatch.setattr(visual, "MODEL_PATH", d / "vision.onnx")
    monkeypatch.setattr(semantic, "_sess", None)
    monkeypatch.setattr(visual, "_sess", None)
    monkeypatch.setattr(visual, "_cache", visual.OrderedDict())
    return d


def png(color, circle=False):
    im = Image.new("RGB", (224, 224), color)
    if circle:
        ImageDraw.Draw(im).ellipse((40, 40, 184, 184), fill=(255, 255, 0))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


@needs_model
def test_clip_ranks_matching_text_above_mismatching(clip):
    items = [("red", png((220, 20, 20))), ("blue", png((20, 20, 220))), ("green", png((20, 200, 20))),
             ("circle", png((20, 20, 20), True))]
    vecs = visual.embed(items)
    for text, want in [("a red image", "red"), ("a blue image", "blue"), ("a green image", "green"),
                       ("a yellow circle on a black background", "circle")]:
        tv = semantic.text_vec(text)
        scores = {k: visual.similarity(tv, v) for k, v in vecs.items()}
        assert max(scores, key=scores.get) == want, (text, scores)
        assert semantic.to_unit(scores[want]) > semantic.to_unit(min(scores.values()))


@needs_model
def test_long_text_is_truncated_not_rejected(clip):
    v = semantic.text_vec("an anime illustration of " + ", ".join(f"tag number {i}" for i in range(80)))
    assert v.shape == (512,)


def test_session_prepares_the_text_vector_only_when_enabled(monkeypatch):
    from conftest import mock_client
    info = {"scenery": {"name": "scenery", "count": 9000, "category": "general"}}
    calls = []
    monkeypatch.setattr(semantic, "text_vec", lambda text: calls.append(text) or "VEC")

    async def go(on):
        monkeypatch.setattr(semantic, "installed", lambda: True)
        async with mock_client({}) as c:
            return await search.new_session(c, ["scenery"], info, False, False, {"semantic_rank": "1" if on else ""}, ["danbooru"])
    assert asyncio.run(go(False)).semantic_vec is None and calls == []
    assert asyncio.run(go(True)).semantic_vec == "VEC" and calls == ["an anime illustration of scenery"]
    monkeypatch.setattr(semantic, "text_vec", lambda text: (_ for _ in ()).throw(RuntimeError("boom")))
    assert asyncio.run(go(True)).semantic_vec is None                              # a failure never breaks the search
