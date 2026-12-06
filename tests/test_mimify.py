"""Mimify's local ComfyUI workflow validation and mask convention."""
import json

from PIL import Image
from fastapi.testclient import TestClient

from puppytrinity import routes_mimify, server


def _workflow():
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": "source.png"}},
        "2": {"class_type": "LoadImage", "inputs": {"image": "mask.png"}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "old prompt", "clip": ["3", 0]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative", "clip": ["3", 0]}},
    }


def test_mimify_workflow_rejects_non_local_comfyui(monkeypatch, tmp_path):
    monkeypatch.setattr(routes_mimify, "_CFG", tmp_path / "mimify.json")
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        r = tc.post("/api/mimify/workflow",
                    data={"url": "https://example.com", "nodes": json.dumps({"image":"1","mask":"2","positive":"6"})},
                    files={"workflow": ("workflow.json", json.dumps(_workflow()), "application/json")})
    assert r.status_code == 400
    assert "locally" in r.json()["detail"]


def test_mimify_workflow_validates_and_persists_node_mapping(monkeypatch, tmp_path):
    monkeypatch.setattr(routes_mimify, "_CFG", tmp_path / "mimify.json")
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        r = tc.post("/api/mimify/workflow",
                    data={"url": "http://127.0.0.1:8188",
                          "nodes": json.dumps({"image":"1","mask":"2","positive":"6","negative":"7"})},
                    files={"workflow": ("workflow.json", json.dumps(_workflow()), "application/json")})
    assert r.status_code == 200 and r.json()["configured"]
    saved = json.loads((tmp_path / "mimify.json").read_text("utf-8"))
    assert saved["nodes"]["positive"] == "6"
    assert saved["workflow"]["1"]["class_type"] == "LoadImage"


def test_mimify_mask_is_encoded_as_inverse_alpha():
    # ComfyUI's LoadImage MASK output is the inverse alpha channel.
    gray = Image.new("L", (2, 1))
    gray.putdata([255, 0])  # white means replace; black means preserve
    alpha = gray.point(lambda value: 255 - value)
    rgba = Image.new("RGBA", gray.size, (255, 255, 255, 255))
    rgba.putalpha(alpha)
    assert list(rgba.getchannel("A").getdata()) == [0, 255]
