"""The vault over HTTP: no secret ever leaves the server, restore works through the API."""
import json

import pytest
from fastapi.testclient import TestClient

from puppytrinity import config, server, vault as V

FAST = {"t": 1, "m_kib": 64, "p": 1}
PASS = "a long enough passphrase"
KEYS = {"danbooru_login": "someone", "danbooru_api_key": "danbooru-key-123456",
        "tumblr_api_key": "tumblr-key-abcdefg", "bluesky_handle": "me.bsky.social", "bluesky_app_password": "abcd-efgh-ijkl-mnop"}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    pdir = tmp_path / "profile"
    pdir.mkdir()
    (pdir / "settings.json").write_text(json.dumps(KEYS))
    monkeypatch.setattr(config, "PROFILE_DIR", pdir)
    monkeypatch.setattr(config, "SETTINGS_FILE", pdir / "settings.json")
    monkeypatch.setattr(config, "PROFILE_STATUS", {"source": "default", "state": "ok", "configured": str(pdir)})
    monkeypatch.setattr(config, "VAULT", V.Vault(pdir / "vault.json", backup_dirs=[pdir / "vault-backup"], kdf_override=FAST))
    with TestClient(server.app, client=("127.0.0.1", 50000)) as tc:
        yield tc


def test_no_secret_value_in_any_response(api):
    seen = [api.get("/api/settings").text, api.get("/api/vault/status").text]
    assert api.post("/api/vault/create", json={"passphrase": PASS}).status_code == 200
    seen += [api.get("/api/settings").text, api.get("/api/vault/status").text,
             api.post("/api/vault/verify").text,
             api.post("/api/settings", json={"tumblr_api_key": "new-tumblr-key-9999", "blacklist": "x"}).text]
    for body in seen:
        for secret in ("danbooru-key-123456", "tumblr-key-abcdefg", "abcd-efgh-ijkl-mnop", "new-tumblr-key-9999", PASS):
            assert secret not in body
    s = api.get("/api/settings").json()
    assert s["danbooru_api_key"] is True and s["vault_state"] == "unlocked" and s["danbooru_login"] == "someone"


def test_create_requires_long_passphrase_and_keeps_plaintext_on_failure(api):
    r = api.post("/api/vault/create", json={"passphrase": "short"})
    assert r.status_code == 400
    assert "danbooru-key-123456" in (config.SETTINGS_FILE).read_text()          # untouched


def test_locked_vault_rejects_key_changes_with_423(api):
    api.post("/api/vault/create", json={"passphrase": PASS})
    api.post("/api/vault/lock", json={})
    assert api.post("/api/settings", json={"tumblr_api_key": "x" * 12}).status_code == 423
    assert api.post("/api/settings", json={"blacklist": "ok"}).status_code == 200
    assert api.post("/api/vault/unlock", json={"passphrase": "wrong passphrase!"}).status_code == 401
    assert api.post("/api/vault/unlock", json={"passphrase": PASS}).status_code == 200
    assert api.post("/api/settings", json={"tumblr_api_key": "x" * 12}).status_code == 200


def test_clear_removes_a_credential(api):
    api.post("/api/vault/create", json={"passphrase": PASS})
    api.post("/api/settings", json={"clear": ["tumblr_api_key"]})
    assert config.load()["tumblr_api_key"] == ""
    assert api.get("/api/settings").json()["tumblr_api_key"] is False


def test_export_test_and_restore_through_api(api, tmp_path, monkeypatch):
    api.post("/api/vault/create", json={"passphrase": PASS})
    dl = api.get("/api/vault/download")
    assert dl.status_code == 200 and b"danbooru-key-123456" not in dl.content
    backup = tmp_path / "backup.json"
    backup.write_bytes(dl.content)
    assert api.post("/api/vault/test-backup", data={"passphrase": "wrong passphrase!"},
                    files={"file": ("b.json", dl.content)}).status_code == 401
    t = api.post("/api/vault/test-backup", data={"passphrase": PASS}, files={"file": ("b.json", dl.content)}).json()
    assert t["ok"] and t["count"] == 5
    # fresh Windows: empty profile
    new = tmp_path / "fresh"
    new.mkdir()
    monkeypatch.setattr(config, "PROFILE_DIR", new)
    monkeypatch.setattr(config, "SETTINGS_FILE", new / "settings.json")
    monkeypatch.setattr(config, "VAULT", V.Vault(new / "vault.json", kdf_override=FAST))
    assert api.get("/api/vault/status").json()["state"] == "none"
    r = api.post("/api/vault/restore", data={"passphrase": PASS, "path": str(backup)})
    assert r.status_code == 200 and {p["provider"] for p in r.json()["providers"]} >= {"danbooru", "tumblr", "bluesky"}
    assert config.load()["tumblr_api_key"] == "tumblr-key-abcdefg"
    v = api.post("/api/vault/verify").json()
    assert v["ok"] and "Danbooru" in v["ready"]


def test_vault_endpoints_refuse_phone_visitors(tmp_path):
    with TestClient(server.app, client=("192.168.1.50", 50000)) as tc:
        assert tc.post("/api/vault/unlock", json={"passphrase": PASS}).status_code == 403
        assert tc.get("/api/vault/download").status_code == 403
        assert tc.post("/api/profile/location", json={"path": str(tmp_path)}).status_code == 403


def test_profile_unavailable_is_reported(api, monkeypatch):
    monkeypatch.setattr(config, "PROFILE_STATUS", {"source": "chosen", "state": "unavailable", "configured": "D:\\TrinityProfile",
                                                   "reason": "The profile folder D:\\TrinityProfile can't be reached"})
    s = api.get("/api/settings").json()
    assert s["profile_state"] == "unavailable" and "can't be reached" in s["profile_warning"]
    assert api.post("/api/vault/create", json={"passphrase": PASS}).status_code == 400   # won't create into the temp profile
