"""The encrypted credential vault: encryption, backups, interrupted writes, restore."""
import json
import os

import pytest

from puppytrinity import vault as V

FAST = {"t": 1, "m_kib": 64, "p": 1}          # cheap Argon2id so the tests stay fast
PASS = "correct horse battery staple"


class FakeDPAPI:
    """Stands in for Windows DPAPI: reversible, bound to 'this Windows install'."""
    def __init__(self, tag=b"win1"):
        self.tag = tag

    def protect(self, b):
        return self.tag + b[::-1]

    def unprotect(self, b):
        if not b.startswith(self.tag):
            raise V.VaultError("different Windows install")
        return b[len(self.tag):][::-1]


def make(tmp_path, **kw):
    kw.setdefault("kdf_override", FAST)
    return V.Vault(tmp_path / "profile" / "vault.json", **kw)


SECRETS = {"danbooru_api_key": "dkey-1234567890", "gelbooru_user_id": "424242", "pixiv_refresh_token": "rt-abcdefghij"}


def test_roundtrip_and_ciphertext_hides_secrets(tmp_path):
    v = make(tmp_path)
    v.create(PASS, SECRETS)
    raw = v.path.read_bytes()
    for value in SECRETS.values():
        assert value.encode() not in raw
    env = json.loads(raw)
    assert env["cipher"] == "aes-256-gcm" and env["kdf"]["alg"] == "argon2id" and PASS not in raw.decode()
    v2 = make(tmp_path)
    assert v2.state() == "locked"
    v2.unlock(PASS)
    assert v2.secrets() == SECRETS and v2.state() == "unlocked"


def test_wrong_passphrase_and_tamper_detected(tmp_path):
    v = make(tmp_path)
    v.create(PASS, SECRETS)
    with pytest.raises(V.WrongPassphrase):
        make(tmp_path).unlock("not the passphrase!!")
    env = json.loads(v.path.read_text())
    env["vault_id"] = "someone-else"                         # header is authenticated (AAD)
    v.path.write_text(json.dumps(env))
    v.path.with_name("vault.json.bak").unlink(missing_ok=True)
    with pytest.raises(V.WrongPassphrase):
        make(tmp_path).unlock(PASS)


def test_short_passphrase_refused(tmp_path):
    with pytest.raises(V.VaultError):
        make(tmp_path).create("short", {})


def test_nonce_is_fresh_every_write(tmp_path):
    v = make(tmp_path)
    v.create(PASS, SECRETS)
    n1 = json.loads(v.path.read_text())["nonce"]
    v.update({"tumblr_api_key": "t" * 12})
    assert json.loads(v.path.read_text())["nonce"] != n1


def test_update_remove_and_auto_backup(tmp_path):
    bdir = tmp_path / "usb"
    v = make(tmp_path, backup_dirs=[bdir])
    v.create(PASS, SECRETS)
    v.update({"e621_api_key": "e621-secret-key", "pixiv_refresh_token": ""})
    assert "pixiv_refresh_token" not in v.secrets()
    # the backup folder holds the *current* vault, and opens with the same passphrase
    info = V.Vault.inspect_backup(bdir / "vault-backup.json", PASS)
    assert info["secrets"]["e621_api_key"] == "e621-secret-key"
    assert (bdir / "vault-backup.json.bak").exists()           # previous generation kept
    assert b"e621-secret-key" not in (bdir / "vault-backup.json").read_bytes()


def test_unplugged_backup_drive_is_reported_not_fatal(tmp_path, monkeypatch):
    blocker = tmp_path / "notadir"
    blocker.write_text("x")                                    # a file where a folder should be
    v = make(tmp_path, backup_dirs=[blocker / "sub"])
    v.create(PASS, SECRETS)
    assert v.backup_errors and v.state() == "unlocked"
    assert make(tmp_path).state() == "locked"                  # the live vault was still written


def test_missing_vault(tmp_path):
    v = make(tmp_path)
    assert v.state() == "none" and v.secrets() == {}
    with pytest.raises(V.VaultMissing):
        v.unlock(PASS)
    with pytest.raises(V.VaultLocked):
        v.update({"a": "b"})


def test_truncated_live_file_recovers_from_previous_generation(tmp_path):
    v = make(tmp_path)
    v.create(PASS, SECRETS)
    v.update({"tumblr_api_key": "t" * 12})                     # live = gen 2, .bak = gen 1
    v.path.write_bytes(v.path.read_bytes()[:50])               # power cut mid-write
    v2 = make(tmp_path)
    assert v2.state() == "locked"                              # .bak is still a complete vault
    note = v2.unlock(PASS)
    assert "Opened the copy" in note and v2.secrets()["danbooru_api_key"] == SECRETS["danbooru_api_key"]
    assert make(tmp_path).unlock(PASS) == ""                   # the live file was repaired


def test_recovers_from_backup_folder_when_profile_is_gone(tmp_path):
    bdir = tmp_path / "usb"
    v = make(tmp_path, backup_dirs=[bdir])
    v.create(PASS, SECRETS)
    for p in v.path.parent.iterdir():
        p.unlink()
    v2 = make(tmp_path, backup_dirs=[bdir])
    v2.unlock(PASS)
    assert v2.secrets() == SECRETS and v2.path.exists()


def test_interrupted_write_never_loses_the_old_vault(tmp_path, monkeypatch):
    v = make(tmp_path)
    v.create(PASS, SECRETS)
    real_replace = os.replace
    calls = {"n": 0}

    def crashy(src, dst):
        calls["n"] += 1
        if str(dst).endswith("vault.json") and not str(src).endswith(".bak.tmp"):
            raise OSError("power cut")                          # dies at the final swap
        return real_replace(src, dst)
    monkeypatch.setattr(V.os, "replace", crashy)
    with pytest.raises(OSError):
        v.update({"tumblr_api_key": "t" * 12})
    monkeypatch.undo()
    v2 = make(tmp_path)
    v2.unlock(PASS)
    assert v2.secrets() == SECRETS                              # still the complete old state
    assert not list(v.path.parent.glob("*.tmp"))                # no litter


def test_newest_generation_wins(tmp_path):
    bdir = tmp_path / "usb"
    v = make(tmp_path, backup_dirs=[bdir])
    v.create(PASS, SECRETS)
    old = v.path.read_bytes()
    v.update({"tumblr_api_key": "t" * 12})
    v.path.write_bytes(old)                                     # live file rolled back to gen 1
    v2 = make(tmp_path, backup_dirs=[bdir])
    v2.unlock(PASS)
    assert v2.secrets().get("tumblr_api_key") == "t" * 12       # the backup folder had gen 2


def test_restore_on_a_clean_profile_after_reinstall(tmp_path):
    old = make(tmp_path / "old")
    old.create(PASS, SECRETS)
    (tmp_path / "usb").mkdir()
    exported = old.export_to(tmp_path / "usb")                  # a folder: file name is chosen
    assert exported.name.startswith("trinity-vault-backup-")
    fresh = V.Vault(tmp_path / "newwindows" / "vault.json", kdf_override=FAST)
    assert fresh.state() == "none"
    meta = V.Vault.inspect_backup(exported, PASS)                # "test backup" opens it without installing
    assert meta["fields"] == sorted(SECRETS) and fresh.state() == "none"
    fresh.restore_from(exported, PASS)
    assert fresh.secrets() == SECRETS and fresh.state() == "unlocked"
    again = V.Vault(tmp_path / "newwindows" / "vault.json", kdf_override=FAST)
    again.unlock(PASS)
    assert again.secrets() == SECRETS


def test_restore_refuses_to_replace_without_confirmation(tmp_path):
    a = make(tmp_path / "a")
    a.create(PASS, SECRETS)
    b = make(tmp_path / "b")
    b.create("another passphrase!", {"tumblr_api_key": "t" * 12})
    with pytest.raises(V.VaultError):
        b.restore_from(a.path, PASS)
    b.restore_from(a.path, PASS, replace=True)
    assert b.secrets() == SECRETS


def test_restore_wrong_passphrase_changes_nothing(tmp_path):
    a = make(tmp_path / "a")
    a.create(PASS, SECRETS)
    fresh = make(tmp_path / "fresh")
    with pytest.raises(V.WrongPassphrase):
        fresh.restore_from(a.path, "wrong passphrase!!")
    assert fresh.state() == "none"


def test_local_unlock_with_dpapi_and_after_reinstall(tmp_path):
    local = tmp_path / "appdata"
    v = make(tmp_path, local_dir=local, protector=FakeDPAPI())
    v.create(PASS, SECRETS)
    assert b"correct horse" not in (local / V.LOCAL_UNLOCK_NAME).read_bytes()      # key only, never the passphrase
    again = make(tmp_path, local_dir=local, protector=FakeDPAPI())
    assert again.state() == "locked" and again.try_local_unlock() and again.secrets() == SECRETS
    # fresh Windows install: DPAPI key can't be opened (and the file is gone anyway): passphrase needed once
    reinstalled = make(tmp_path, local_dir=local, protector=FakeDPAPI(b"win2"))
    assert reinstalled.try_local_unlock() is False
    reinstalled.unlock(PASS)
    assert reinstalled.secrets() == SECRETS
    assert V.Vault(tmp_path / "profile" / "vault.json", local_dir=local, protector=FakeDPAPI(b"win2"),
                   kdf_override=FAST).try_local_unlock()      # DPAPI re-armed for the new install


def test_change_passphrase_updates_every_copy(tmp_path):
    bdir = tmp_path / "usb"
    v = make(tmp_path, backup_dirs=[bdir])
    v.create(PASS, SECRETS)
    with pytest.raises(V.WrongPassphrase):
        v.change_passphrase("not right at all!", "brand new passphrase")
    v.change_passphrase(PASS, "brand new passphrase")
    for f in (v.path, bdir / "vault-backup.json"):
        assert V.Vault.inspect_backup(f, "brand new passphrase")["secrets"] == SECRETS
        with pytest.raises(V.WrongPassphrase):
            V.Vault.inspect_backup(f, PASS)


def test_hostile_kdf_parameters_are_refused(tmp_path):
    v = make(tmp_path)
    v.create(PASS, SECRETS)
    env = json.loads(v.path.read_text())
    env["kdf"]["m_kib"] = 64 * 1024 * 1024                      # 64 GiB: must not even be attempted
    f = tmp_path / "evil.json"
    f.write_text(json.dumps(env))
    with pytest.raises(V.VaultError):
        V.Vault.inspect_backup(f, PASS)


def test_not_a_vault_file(tmp_path):
    f = tmp_path / "x.json"
    f.write_text("{}")
    with pytest.raises(V.VaultError):
        V.Vault.inspect_backup(f, PASS)
