"""End-to-end Mimify route test using a generated image and a fake local ComfyUI."""
import io
import json

import httpx
from PIL import Image
from fastapi.testclient import TestClient

from puppytrinity import routes_mimify, server


def _png(color, size=(96, 96)):
    image = Image.new("RGB", size, color)
    data = io.BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


class FakeComfyResponse:
    def __init__(self, status=200, payload=None, content=b""):
        self.status_code = status
        self._payload = payload or {}
        self.content = content

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("fake error", request=None, response=None)


class FakeComfyClient:
    """Imitates only the ComfyUI HTTP API calls used by Mimify."""
    def __init__(self, *args, **kwargs):
        self.calls = []
        self.generated = _png((30, 180, 90))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def aclose(self):
        return None

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.endswith("/upload/image"):
            return FakeComfyResponse(payload={"name": kwargs["files"]["image"][0]})
        if url.endswith("/prompt"):
            return FakeComfyResponse(payload={"prompt_id": "test-prompt"})
        raise AssertionError("Unexpected POST " + url)

    async def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if "/history/" in url:
            return FakeComfyResponse(payload={
                "test-prompt": {
                    "status": {"completed": True, "status_str": "success"},
                    "outputs": {"9": {"images": [{"filename": "generated.png", "subfolder": "", "type": "output"}]}}
                }
            })
        if url.endswith("/view"):
            return FakeComfyResponse(content=self.generated)
        raise AssertionError("Unexpected GET " + url)


def test_mimify_processes_synthetic_image_and_mask_end_to_end(monkeypatch, tmp_path):
    output_dir = tmp_path / "mimify"
    monkeypatch.setattr(routes_mimify, "_OUT", output_dir)
    monkeypatch.setattr(routes_mimify, "_settings", lambda: {
        "url": "http://127.0.0.1:8188",
        "workflow": {
            "1": {"class_type": "LoadImage", "inputs": {"image": "source.png"}},
            "2": {"class_type": "LoadImage", "inputs": {"image": "mask.png"}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "old prompt", "clip": ["3", 0]}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative", "clip": ["3", 0]}},
        },
        "nodes": {"image": "1", "mask": "2", "positive": "6", "negative": "7"},
    })
    monkeypatch.setattr(routes_mimify.httpx, "AsyncClient", FakeComfyClient)

    source = _png((200, 80, 40))
    mask = _png((255, 255, 255))
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        response = client.post(
            "/api/mimify/generate",
            files={
                "image": ("source.png", source, "image/png"),
                "mask": ("mask.png", mask, "image/png"),
            },
            data={"prompt": "Replace the selected character with Mimi"},
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ok"] is True
    assert result["name"].startswith("mimify_")
    saved = output_dir / result["name"]
    assert saved.is_file()
    with Image.open(saved) as generated:
        assert generated.size == (96, 96)
        assert generated.getpixel((0, 0)) == (30, 180, 90)


def test_mimify_rejects_invalid_image(monkeypatch, tmp_path):
    monkeypatch.setattr(routes_mimify, "_settings", lambda: {
        "url": "http://127.0.0.1:8188",
        "workflow": {"1": {}, "2": {}, "6": {}},
        "nodes": {"image": "1", "mask": "2", "positive": "6"},
    })
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        response = client.post(
            "/api/mimify/generate",
            files={
                "image": ("source.png", b"not an image", "image/png"),
                "mask": ("mask.png", _png((255, 255, 255)), "image/png"),
            },
        )
    assert response.status_code == 400
    assert "valid image" in response.json()["detail"]
