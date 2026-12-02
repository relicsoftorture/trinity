"""GIF maker: seamless loops, frame rate, words -> effects, and the safety rules on inputs."""
import io

import pytest

from puppytrinity import safety, sources

# ------------------------------------------------------------------ GIF maker: engine

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")
from puppytrinity.animate import engine, plan as gifplan  # noqa: E402


def _scene_inputs(w=320, h=200):
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = np.linspace(30, 200, w, dtype=np.uint8)[None, :, None]
    cv2.circle(img, (w // 2, h // 2), h // 4, (250, 180, 200), -1)
    mask = np.zeros((h, w), np.float32)
    cv2.circle(mask, (w // 2, h // 2), h // 4, 1.0, -1)
    region = np.zeros((h, w), np.float32)
    cv2.rectangle(region, (w // 2 - 20, h // 4), (w // 2 + 20, h // 2), 1.0, -1)
    return img, mask, region


@pytest.mark.parametrize("effects", [
    {"parallax": {"on": True}, "breathing": {"on": True}},
    {"sway": {"on": True}, "ripple": {"on": True}},
    {"zoom": {"on": True}, "pan": {"on": True}, "glow": {"on": True}, "flicker": {"on": True}},
    {k: {"on": True} for k in engine.PARTICLES},
    {"tint": {"on": True, "mode": "night"}, "snow": {"on": True, "speed": 2.0}, "petals": {"on": True, "size": 2}},
])
def test_every_effect_loops_seamlessly(effects):
    img, mask, region = _scene_inputs()
    p = engine.default_params()
    for k, v in effects.items():
        p["effects"][k].update(v)
    p = engine.clean_params(p)
    sc = engine.build_scene(img, mask, region, 320, p)
    f0 = engine.render_frame(sc, p, 0.0).astype(int)
    f_end = engine.render_frame(sc, p, 1 - 1e-9).astype(int)
    f_mid = engine.render_frame(sc, p, 0.5).astype(int)
    assert np.abs(f0 - f_end).mean() < 0.05                 # the last frame flows into the first
    assert np.abs(f0 - f_mid).mean() > 0.05                 # and something actually moves


def test_params_are_clamped():
    p = engine.clean_params({"duration": 99, "effects": {"snow": {"on": True, "amount": 50, "speed": -3, "size": 9},
                                                         "nope": {"on": True}, "tint": {"mode": "evil"}}})
    s = p["effects"]["snow"]
    assert p["duration"] == 10 and s["amount"] == 3 and s["speed"] == 0.25 and s["size"] == 2.5
    assert "nope" not in p["effects"] and p["effects"]["tint"]["mode"] == "night"


def test_gif_is_true_50fps_and_loops(tmp_path):
    pytest.importorskip("imageio_ffmpeg")
    from PIL import Image, ImageSequence
    img, mask, region = _scene_inputs()
    p = engine.clean_params({"duration": 1.5, "effects": {"breathing": {"on": True}, "snow": {"on": True}}})
    sc = engine.build_scene(img, mask, region, 240, p)
    info = engine.encode(sc, p, tmp_path / "a.gif", "gif", 60)            # 60 isn't possible in a GIF: 50
    im = Image.open(tmp_path / "a.gif")
    frames = list(ImageSequence.Iterator(im))
    assert info["fps"] == 50 and len(frames) == 75 and frames[1].info["duration"] == 20
    assert im.info.get("loop") == 0
    mp4 = engine.encode(sc, p, tmp_path / "a.mp4", "mp4", 60)
    assert mp4["frames"] == 90 and (tmp_path / "a.mp4").stat().st_size > 1000


# ------------------------------------------------------------------ GIF maker: words -> effects

def test_description_and_feedback():
    p, notes = gifplan.apply_text(engine.default_params(), "snow falling at night, her hair blowing in the wind", True)
    e = p["effects"]
    assert e["snow"]["on"] and e["tint"]["on"] and e["tint"]["mode"] == "night" and e["sway"]["on"]
    assert e["parallax"]["on"] and e["breathing"]["on"]                    # default motion stays on
    p, notes = gifplan.apply_text(p, "hair moves more")
    assert p["effects"]["sway"]["amount"] == 1.5
    p, notes = gifplan.apply_text(p, "slower")
    assert p["duration"] == pytest.approx(5.6)
    p, notes = gifplan.apply_text(p, "no zoom, less snow")
    assert p["effects"]["snow"]["on"] and p["effects"]["snow"]["amount"] == pytest.approx(0.6)
    p, notes = gifplan.apply_text(p, "add sakura petals but remove the snow")
    assert p["effects"]["petals"]["on"] and not p["effects"]["snow"]["on"]
    p, notes = gifplan.apply_text(p, "make the petals bigger and faster")
    assert p["effects"]["petals"]["size"] > 1 and p["effects"]["petals"]["speed"] > 1     # "faster": still petals
    p, notes = gifplan.apply_text(p, "less obvious")
    assert p["effects"]["parallax"]["amount"] < 1
    p, notes = gifplan.apply_text(p, "fireflies and candle light")
    assert p["effects"]["fireflies"]["on"] and p["effects"]["flicker"]["on"]
    p, notes = gifplan.apply_text(p, "fireflies please")
    assert not notes or all("flicker" not in n.lower() for n in notes)


# ------------------------------------------------------------------ GIF maker: safety

@pytest.fixture
def no_models(monkeypatch):
    from puppytrinity import animate
    from puppytrinity.animate import models
    monkeypatch.setattr(models, "character_mask", lambda rgb: np.zeros(rgb.shape[:2], np.float32))
    return animate, models


def _png():
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (64, 48), (90, 120, 200)).save(b, "PNG")
    return b.getvalue()


def test_gif_from_feed_uses_board_tags(no_models):
    animate, _ = no_models
    job = animate.open_image(_png(), False, ("g", frozenset({"1girl", "smile"})), {"kind": "post"})
    assert job.info()["width"] == 64
    with pytest.raises(safety.Blocked, match="NSFW"):
        animate.open_image(_png(), False, ("e", frozenset({"1girl"})), {})          # explicit in SFW mode
    for nsfw in (False, True):
        with pytest.raises(safety.Blocked, match="minors"):
            animate.open_image(_png(), nsfw, ("g", frozenset({"loli"})), {})
    with pytest.raises(safety.Blocked, match="real people"):
        animate.open_image(_png(), True, ("e", frozenset({"photo_(medium)"})), {})


def test_uploads_are_checked_by_the_tagger(no_models, monkeypatch):
    animate, models = no_models
    monkeypatch.setattr(animate, "tagger_installed", lambda: False)
    with pytest.raises(animate.NeedsTagger):
        animate.open_image(_png(), False, None, {})
    monkeypatch.setattr(animate, "tagger_installed", lambda: True)
    monkeypatch.setattr(models, "tag_image", lambda rgb: ({"realistic", "1girl"}, "q"))
    with pytest.raises(safety.Blocked, match="real people"):
        animate.open_image(_png(), True, None, {})
    monkeypatch.setattr(models, "tag_image", lambda rgb: ({"child", "1girl"}, "q"))
    with pytest.raises(safety.Blocked, match="minors"):
        animate.open_image(_png(), True, None, {})
    monkeypatch.setattr(models, "tag_image", lambda rgb: ({"1girl", "scenery"}, "g"))
    assert animate.open_image(_png(), False, None, {}).id


def test_shown_posts_are_remembered_for_the_gif_maker():
    p = sources.Post(source="danbooru", id="77", post_url="", preview_url="", sample_url="", file_url="", md5="m",
                     rating="s", tags={"1girl"}, width=10, height=10)
    p.to_json()
    assert sources.served("danbooru:77") == ("s", frozenset({"1girl"}))


def test_gif_api_needs_tagger_for_uploads(no_models, monkeypatch):
    from fastapi.testclient import TestClient
    from puppytrinity import server
    animate, _ = no_models
    monkeypatch.setattr(animate, "installed", lambda: True)
    monkeypatch.setattr(animate, "tagger_installed", lambda: False)
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        r = tc.post("/api/gif/open", files={"file": ("a.png", _png(), "image/png")}, data={"nsfw": "false"})
        assert r.status_code == 409 and r.json()["detail"] == "needs-tagger"
        r = tc.post("/api/gif/open", data={"url": "http://127.0.0.1:7871/api/settings"})
        assert r.status_code == 400                                  # never fetches from this PC
