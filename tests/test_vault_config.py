"""Vault wired into settings: migration, redaction, locked behaviour, profile location."""
import json

import pytest

from puppytrinity import config, credentials, vault as V, vaultmgr

FAST = {"t": 1, "m_kib": 64, "p": 1}
PASS = "a long enough passphrase"
LEGACY = {"danbooru_login": "someone", "danbooru_api_key": "danbooru-key-123456", "gelbooru_user_id": "98765",
          "gelbooru_api_key": "gelbooru-key-123456", "pixiv_refresh_token": "pixiv-refresh-token-xyz",
          "bluesky_handle": "me.bsky.social", "bluesky_app_password": "abcd-efgh-ijkl-mnop",
          "blacklist": "gore", "personalize": "1", "sources": {"danbooru": True, "rule34": False}}


@pytest.fixture()
def prof(tmp_path, monkeypatch):
    """A throwaway profile with the old plaintext settings.json and a fresh (absent) vault."""
    pdir = tmp_path / "profile"
    pdir.mkdir()
    settings = pdir / "settings.json"
    settings.write_text(json.dumps(LEGACY))
    monkeypatch.setattr(config, "PROFILE_DIR", pdir)
    monkeypatch.setattr(config, "SETTINGS_FILE", settings)
    monkeypatch.setattr(config, "PROFILE_STATUS", {"source": "default", "state": "ok", "configured": str(pdir)})
    v = V.Vault(pdir / "vault.json", backup_dirs=[pdir / "vault-backup"], kdf_override=FAST)
    monkeypatch.setattr(config, "VAULT", v)
    return pdir, settings, v


def test_registry_covers_every_credential_like_default():
    for k in config.DEFAULTS:
        if k.endswith(("_api_key", "_token", "_password", "_secret", "_user_id", "_client_id", "_app_password")):
            assert credentials.is_credential(k), f"{k} looks like a credential but isn't in credentials.py"
    assert credentials.is_credential("lan_password")


def test_legacy_plaintext_still_works_before_a_vault_exists(prof):
    _, _, v = prof
    assert v.state() == "none"
    assert config.load()["danbooru_api_key"] == "danbooru-key-123456"
    assert vaultmgr.status()["plaintext_credentials"] == 7


def test_migration_encrypts_everything_and_removes_plaintext(prof):
    pdir, settings, v = prof
    before = config.load()
    res = vaultmgr.create_and_migrate(PASS)
    assert set(res["migrated"]) == {k for k in LEGACY if credentials.is_credential(k)}
    on_disk = settings.read_text()
    for value in ("danbooru-key-123456", "gelbooru-key-123456", "pixiv-refresh-token-xyz", "abcd-efgh-ijkl-mnop", "98765"):
        assert value not in on_disk                                       # no plaintext left in settings.json
        for f in pdir.rglob("*"):
            if f.is_file():
                assert value.encode() not in f.read_bytes(), f"{value} leaked into {f}"
    after = config.load()
    assert after == before                                                # config.load() is unchanged for callers
    assert json.loads(on_disk)["blacklist"] == "gore"                      # normal settings kept
    assert (pdir / "vault-backup" / "vault-backup.json").exists()


def test_failed_migration_leaves_settings_untouched(prof, monkeypatch):
    pdir, settings, v = prof
    original = settings.read_text()
    monkeypatch.setattr(V.Vault, "inspect_backup", staticmethod(lambda *a, **k: {"secrets": {}}))
    with pytest.raises(V.VaultError):
        vaultmgr.create_and_migrate(PASS)
    assert settings.read_text() == original
    assert v.state() == "none" and not (pdir / "vault.json").exists()
    assert config.load()["danbooru_api_key"] == "danbooru-key-123456"


def test_saving_a_key_after_migration_goes_to_the_vault_only(prof):
    pdir, settings, v = prof
    vaultmgr.create_and_migrate(PASS)
    config.save({"tumblr_api_key": "tumblr-key-abcdef", "blacklist": "x"})
    assert "tumblr-key-abcdef" not in settings.read_text()
    assert config.load()["tumblr_api_key"] == "tumblr-key-abcdef" and config.load()["blacklist"] == "x"
    info = V.Vault.inspect_backup(pdir / "vault-backup" / "vault-backup.json", PASS)   # backup kept current
    assert info["secrets"]["tumblr_api_key"] == "tumblr-key-abcdef"


def test_locked_vault_blocks_key_changes_but_not_other_settings(prof):
    pdir, settings, v = prof
    vaultmgr.create_and_migrate(PASS)
    v.lock()
    assert config.load()["danbooru_api_key"] == ""                         # not available while locked
    with pytest.raises(V.VaultLocked):
        config.save({"tumblr_api_key": "tumblr-key-abcdef"})
    config.save({"blacklist": "still works"})
    assert config.load()["blacklist"] == "still works"
    vaultmgr.unlock(PASS)
    assert config.load()["danbooru_api_key"] == "danbooru-key-123456"


def test_public_never_returns_secret_values(prof):
    vaultmgr.create_and_migrate(PASS)
    pub = config.public(config.load())
    blob = json.dumps(pub)
    for value in ("danbooru-key-123456", "gelbooru-key-123456", "pixiv-refresh-token-xyz", "abcd-efgh-ijkl-mnop", "98765"):
        assert value not in blob
    assert pub["danbooru_api_key"] is True and pub["gelbooru_user_id"] is True
    assert pub["bluesky_handle"] == "me.bsky.social"                       # identities are shown, not secret
    assert pub["tumblr_api_key"] is False


def test_scrub_removes_saved_secret_values_anywhere(prof):
    vaultmgr.create_and_migrate(PASS)
    text = "GET /x failed: Bearer pixiv-refresh-token-xyz and abcd-efgh-ijkl-mnop in body"
    out = config.scrub(text)
    assert "pixiv-refresh-token-xyz" not in out and "abcd-efgh-ijkl-mnop" not in out


def test_plaintext_leftovers_are_imported_on_unlock(prof):
    pdir, settings, v = prof
    vaultmgr.create_and_migrate(PASS)
    v.lock()
    d = json.loads(settings.read_text())
    d["tumblr_api_key"] = "restored-old-settings-key"                       # an old settings.json copied back in
    settings.write_text(json.dumps(d))
    vaultmgr.unlock(PASS)
    assert config.load()["tumblr_api_key"] == "restored-old-settings-key"
    assert "restored-old-settings-key" not in settings.read_text()


def test_restore_on_fresh_profile_then_verify(prof, tmp_path, monkeypatch):
    pdir, settings, v = prof
    vaultmgr.create_and_migrate(PASS)
    exported = vaultmgr.export_backup(str(tmp_path))
    # "reinstall Windows": brand new empty profile, same backup file
    new = tmp_path / "fresh"
    new.mkdir()
    monkeypatch.setattr(config, "PROFILE_DIR", new)
    monkeypatch.setattr(config, "SETTINGS_FILE", new / "settings.json")
    nv = V.Vault(new / "vault.json", kdf_override=FAST)
    monkeypatch.setattr(config, "VAULT", nv)
    assert vaultmgr.verify()["state"] == "none"
    rep = vaultmgr.check_backup(exported and __import__("pathlib").Path(exported), PASS)
    assert rep["ok"] and rep["count"] == 7
    vaultmgr.restore(__import__("pathlib").Path(exported), PASS)
    assert config.load()["pixiv_refresh_token"] == "pixiv-refresh-token-xyz"
    v2 = vaultmgr.verify()
    assert "Danbooru" in v2["ready"] and "Pixiv" in v2["ready"] and v2["ok"]


def test_export_needs_unlocked_vault(prof, tmp_path):
    vaultmgr.create_and_migrate(PASS)
    config.VAULT.lock()
    with pytest.raises(V.VaultLocked):
        vaultmgr.export_backup(str(tmp_path))


# ---- profile location

def test_default_and_env_profile(tmp_path):
    boot, data = tmp_path / "boot", tmp_path / "data"
    assert config.resolve_profile(None, data, boot) == (boot, {"source": "default", "state": "ok", "configured": str(boot)})
    (tmp_path / "x").mkdir()
    p, st = config.resolve_profile(str(tmp_path / "x"), data, boot)
    assert p == tmp_path / "x" and st["source"] == "env" and st["state"] == "ok"


def test_chosen_profile_is_used_when_present(tmp_path):
    boot, data, ext = tmp_path / "boot", tmp_path / "data", tmp_path / "D" / "TrinityProfile"
    ext.mkdir(parents=True)
    boot.mkdir()
    (boot / config.POINTER_NAME).write_text(json.dumps({"profile_dir": str(ext)}))
    p, st = config.resolve_profile(None, data, boot)
    assert p == ext and st["state"] == "ok" and st["source"] == "chosen"


def test_missing_external_profile_is_flagged_not_silently_recreated(tmp_path):
    boot, data, ext = tmp_path / "boot", tmp_path / "data", tmp_path / "D" / "TrinityProfile"
    data.mkdir()
    (data / config.POINTER_NAME).write_text(json.dumps({"profile_dir": str(ext)}))
    p, st = config.resolve_profile(None, data, boot)
    assert st["state"] == "unavailable" and "can't be reached" in st["reason"]
    assert p != ext and not ext.exists() and not ext.parent.exists()       # the real path was not created
    assert p.name == "_profile_unavailable"


def test_choose_location_copies_profile_and_remembers_it(prof, tmp_path, monkeypatch):
    pdir, settings, v = prof
    boot, data = tmp_path / "boot", tmp_path / "data"
    monkeypatch.setattr(config, "BOOTSTRAP_DIR", boot)
    monkeypatch.setattr(config, "DATA_DIR", data)
    vaultmgr.create_and_migrate(PASS)
    target = tmp_path / "ext" / "TrinityProfile"
    with pytest.raises(V.VaultError):
        vaultmgr.choose_location(str(target))                              # missing: ask before creating
    res = vaultmgr.choose_location(str(target), create=True)
    assert res["restart_required"] and "vault.json" in res["copied"] and res["has_vault"]
    assert json.loads((boot / config.POINTER_NAME).read_text())["profile_dir"] == str(target)
    assert json.loads((data / config.POINTER_NAME).read_text())["profile_dir"] == str(target)
    assert (target / "settings.json").exists() and pdir.exists()           # the old profile is left in place
    with pytest.raises(V.VaultError):
        vaultmgr.choose_location("relative/folder")
