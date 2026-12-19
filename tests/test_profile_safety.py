"""Profile moves keep everything, never overwrite and are verified; an explicitly configured profile
that isn't there is flagged, never replaced by an empty one; restoring into a brand-new profile works."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from puppytrinity import config, vault as V, vaultmgr
from puppytrinity.generate import library

FAST = {"t": 1, "m_kib": 64, "p": 1}
PASS = "a long enough passphrase"
SECRETS = {"danbooru_api_key": "dkey-1234567890", "pixiv_refresh_token": "rt-abcdefghij"}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def tree(root: Path) -> dict:
    return {f.relative_to(root).as_posix(): sha(f) for f in root.rglob("*") if f.is_file()}


@pytest.fixture()
def prof(tmp_path, monkeypatch):
    pdir = tmp_path / "profile"
    pdir.mkdir()
    settings = pdir / "settings.json"
    settings.write_text(json.dumps({"blacklist": "gore"}))
    monkeypatch.setattr(config, "PROFILE_DIR", pdir)
    monkeypatch.setattr(config, "SETTINGS_FILE", settings)
    monkeypatch.setattr(config, "PROFILE_STATUS", {"source": "default", "state": "ok", "configured": str(pdir)})
    monkeypatch.setattr(config, "BOOTSTRAP_DIR", tmp_path / "boot")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    v = V.Vault(pdir / "vault.json", backup_dirs=[pdir / "vault-backup"], kdf_override=FAST)
    monkeypatch.setattr(config, "VAULT", v)
    return pdir


def png(color) -> bytes:
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(b, "PNG")
    return b.getvalue()


def fill_profile(pdir: Path):
    """A profile that has used Generate: a generated picture, two references, Mimi's saved set."""
    (pdir / "favorites.json").write_text('[{"id": 1}]')
    (pdir / "favorites_thumbs").mkdir()
    (pdir / "favorites_thumbs" / "a.jpg").write_bytes(b"thumb")
    g = library.save(__import__("PIL.Image", fromlist=["Image"]).new("RGB", (64, 64), "red"), {"prompt": "x", "provider": "local"})
    r1 = library.add_ref(png("blue"), "search", {"key": "danbooru:1", "tags": ["mimi_(typh)"], "rating": "g"})
    r2 = library.add_ref(png("green"), "upload")
    library.set_preset_refs("mimi", [r1["id"], r2["id"]])
    return g["id"], r1["id"], r2["id"]


# ---------------------------------------------------------------- P0-2: profile move

def test_move_includes_generated_refs_and_state(prof, tmp_path):
    gid, r1, r2 = fill_profile(prof)
    target = tmp_path / "ext" / "TrinityProfile"
    res = vaultmgr.choose_location(str(target), create=True)
    assert res["verified"] > 0 and not res["conflicts"] and not res["missing_refs"]
    for rel in ("generate_state.json", f"generated/{gid}.png", f"generate_refs/{r1}.png", f"generate_refs/{r1}.json",
                f"generate_refs/{r2}.png", "favorites_thumbs/a.jpg", "favorites.json"):
        assert (target / rel).is_file(), rel
    # every copied file is byte-identical
    src = tree(prof)
    dst = tree(target)
    for rel, digest in src.items():
        assert dst.get(rel) == digest, rel


def test_mimi_reference_associations_survive_the_move(prof, tmp_path, monkeypatch):
    gid, r1, r2 = fill_profile(prof)
    target = tmp_path / "ext2"
    vaultmgr.choose_location(str(target), create=True)
    monkeypatch.setattr(config, "PROFILE_DIR", target)               # as after the restart
    assert library.preset_refs_all()["mimi"] == [r1, r2]
    meta = library.ref_meta(r1)
    assert meta["origin"] == "search" and "mimi_(typh)" in meta["info"]["tags"]     # trusted origin + tags came with it
    assert library.ref_path(r1).is_file()


def test_move_never_overwrites_existing_files(prof, tmp_path):
    fill_profile(prof)
    target = tmp_path / "ext"
    target.mkdir()
    mine = '[{"id": 99, "mine": true}]'
    (target / "favorites.json").write_text(mine)
    (target / "settings.json").write_bytes((prof / "settings.json").read_bytes())      # identical: fine
    res = vaultmgr.choose_location(str(target))
    assert (target / "favorites.json").read_text() == mine                # untouched
    assert "favorites.json" in res["conflicts"] and "settings.json" in res["kept"]
    assert (prof / "favorites.json").read_text() == '[{"id": 1}]'          # source untouched too


def test_existing_target_state_keeps_its_own_and_gains_missing_presets(prof, tmp_path):
    _, r1, r2 = fill_profile(prof)
    target = tmp_path / "ext"
    target.mkdir()
    (target / "generate_state.json").write_text(json.dumps({"preset_refs": {"other": ["rdeadbeefdeadbeef"]}}))
    res = vaultmgr.choose_location(str(target))
    st = json.loads((target / "generate_state.json").read_text())
    assert st["preset_refs"]["other"] == ["rdeadbeefdeadbeef"]             # not overwritten
    assert st["preset_refs"]["mimi"] == [r1, r2]                           # Mimi's set added
    assert not [m for m in res["missing_refs"] if m.startswith("mimi:")]


def test_missing_reference_picture_is_reported(prof, tmp_path):
    _, r1, _ = fill_profile(prof)
    (prof / "generate_refs" / f"{r1}.png").unlink()                        # damaged source
    res = vaultmgr.choose_location(str(tmp_path / "ext"), create=True)
    assert f"mimi:{r1}" in res["missing_refs"]


def test_failed_verification_aborts_and_does_not_move(prof, tmp_path, monkeypatch):
    fill_profile(prof)
    real = config.shutil.copyfile
    def corrupt(src, dst, *a, **k):
        real(src, dst)
        if str(src).endswith("favorites.json"):
            Path(dst).write_bytes(b"garbage")
    monkeypatch.setattr(config.shutil, "copyfile", corrupt)
    target = tmp_path / "ext"
    with pytest.raises(V.VaultError, match="NOT moved"):
        vaultmgr.choose_location(str(target), create=True)
    assert not (target / "favorites.json").exists()                        # bad copy removed
    assert not (config.BOOTSTRAP_DIR / config.POINTER_NAME).exists()       # pointer not written: old profile stays


def test_move_without_vault_or_generate_data_still_works(prof, tmp_path):
    res = vaultmgr.choose_location(str(tmp_path / "plain"), create=True)
    assert "settings.json" in res["copied"] and res["verified"] >= 1


# ---------------------------------------------------------------- P0-3: PUPPYTRINITY_PROFILE

def test_env_profile_missing_drive_is_unavailable_not_created(tmp_path):
    drive = tmp_path / "E_drive"                                   # the unplugged external drive
    want = drive / "TrinityProfile"
    p, st = config.resolve_profile(str(want), tmp_path / "data", tmp_path / "boot")
    assert st["state"] == "unavailable" and st["source"] == "env"
    assert "PUPPYTRINITY_PROFILE" in st["reason"] and str(want) in st["reason"]
    assert p.name == "_profile_unavailable" and not drive.exists()  # nothing created at the real location


def test_env_profile_that_is_a_file_is_unavailable(tmp_path):
    f = tmp_path / "afile"
    f.write_text("x")
    _, st = config.resolve_profile(str(f), tmp_path / "d", tmp_path / "b")
    assert st["state"] == "unavailable" and "isn't a folder" in st["reason"]


def test_inaccessible_folder_is_unavailable(tmp_path, monkeypatch):
    folder = tmp_path / "locked"
    folder.mkdir()
    monkeypatch.setattr(config.os, "access", lambda *a, **k: False)     # (root ignores chmod, so simulate it)
    _, st = config.resolve_profile(str(folder), tmp_path / "d", tmp_path / "b")
    assert st["state"] == "unavailable" and "permissions" in st["reason"]


def test_read_only_folder_is_unavailable(tmp_path, monkeypatch):
    folder = tmp_path / "ro"
    folder.mkdir()
    real = Path.write_bytes
    def deny(self, data):
        if self.parent == folder:
            raise PermissionError("read-only file system")
        return real(self, data)
    monkeypatch.setattr(Path, "write_bytes", deny)
    _, st = config.resolve_profile(str(folder), tmp_path / "d", tmp_path / "b")
    assert st["state"] == "unavailable" and "read-only" in st["reason"]
    assert not list(folder.iterdir())                                   # the probe left nothing behind


def test_chosen_profile_read_only_is_unavailable_too(tmp_path, monkeypatch):
    ext, data = tmp_path / "ext", tmp_path / "data"
    ext.mkdir()
    data.mkdir()
    (data / config.POINTER_NAME).write_text(json.dumps({"profile_dir": str(ext)}))
    monkeypatch.setattr(config, "_can_write", lambda p: False)
    _, st = config.resolve_profile(None, data, tmp_path / "b")
    assert st["state"] == "unavailable" and st["source"] == "chosen"


def test_recovery_when_the_drive_comes_back(tmp_path):
    want = tmp_path / "E" / "TrinityProfile"
    _, st = config.resolve_profile(str(want), tmp_path / "d", tmp_path / "b")
    assert st["state"] == "unavailable"
    want.mkdir(parents=True)                                            # drive plugged in again
    p, st = config.resolve_profile(str(want), tmp_path / "d", tmp_path / "b")
    assert p == want and st["state"] == "ok"
    assert not list(want.iterdir())                                     # the probe cleaned up after itself


def test_app_starts_with_missing_external_profile_and_warns(tmp_path):
    """End to end in a fresh interpreter: config import with PUPPYTRINITY_PROFILE on a missing drive."""
    want = tmp_path / "gone" / "TrinityProfile"
    env = {**os.environ, "PUPPYTRINITY_PROFILE": str(want), "PUPPYTRINITY_HOME": str(tmp_path / "home"),
           "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "APPDATA": str(tmp_path / "cfg")}
    code = ("import json; from puppytrinity import config, vaultmgr, vault; "
            "print(json.dumps({'st': config.PROFILE_STATUS, 'dir': str(config.PROFILE_DIR)}))")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=Path(__file__).parent.parent)
    assert out.returncode == 0, out.stderr
    info = json.loads(out.stdout.strip().splitlines()[-1])
    assert info["st"]["state"] == "unavailable" and "_profile_unavailable" in info["dir"]
    assert not (tmp_path / "gone").exists()


def test_moving_or_restoring_is_refused_while_the_profile_is_unavailable(prof, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "PROFILE_STATUS", {"source": "env", "state": "unavailable", "configured": "E:\\x",
                                                   "reason": "The profile folder E:\\x doesn't exist"})
    with pytest.raises(V.VaultError, match="doesn't exist"):
        vaultmgr.create_and_migrate(PASS)
    with pytest.raises(V.VaultError, match="doesn't exist"):
        vaultmgr.restore(tmp_path / "nothing.json", PASS)


# ---------------------------------------------------------------- P0-4: reinstall and restore

class FakeDPAPI:
    def __init__(self, tag=b"win1"):
        self.tag = tag
    def protect(self, b):
        return self.tag + b[::-1]
    def unprotect(self, b):
        if not b.startswith(self.tag):
            raise V.VaultError("different Windows install")
        return b[len(self.tag):][::-1]


def test_backup_outside_system_drive_restores_into_a_brand_new_profile(tmp_path):
    usb = tmp_path / "USB_E" / "TrinityBackup"                       # a different drive from the profile
    old_profile = tmp_path / "C_old" / "profile"
    old_local = tmp_path / "C_old" / "AppData"
    v = V.Vault(old_profile / "vault.json", backup_dirs=[old_profile / "vault-backup", usb], local_dir=old_local,
                protector=FakeDPAPI(b"win-old"), kdf_override=FAST)
    v.create(PASS, SECRETS)
    assert (usb / "vault-backup.json").exists()
    # --- Windows reinstalled: the old profile, AppData and DPAPI key are all gone
    import shutil
    shutil.rmtree(tmp_path / "C_old")
    new_profile, new_local = tmp_path / "C_new" / "profile", tmp_path / "C_new" / "AppData"
    fresh = V.Vault(new_profile / "vault.json", backup_dirs=[new_profile / "vault-backup"], local_dir=new_local,
                    protector=FakeDPAPI(b"win-new"), kdf_override=FAST)
    assert fresh.state() == "none" and fresh.try_local_unlock() is False      # nothing local can open it
    with pytest.raises(V.WrongPassphrase):
        V.Vault.inspect_backup(usb / "vault-backup.json", "wrong passphrase!!")
    info = V.Vault.inspect_backup(usb / "vault-backup.json", PASS)            # test without installing
    assert info["fields"] == sorted(SECRETS) and fresh.state() == "none"
    out = fresh.restore_from(usb / "vault-backup.json", PASS)
    assert out["fields"] == sorted(SECRETS) and fresh.secrets() == SECRETS
    assert (new_profile / "vault.json").exists() and (new_profile / "vault-backup" / "vault-backup.json").exists()
    # the new install is now armed for Windows-account unlock (convenience), the passphrase still opens it
    again = V.Vault(new_profile / "vault.json", local_dir=new_local, protector=FakeDPAPI(b"win-new"), kdf_override=FAST)
    assert again.try_local_unlock() and again.secrets() == SECRETS


def test_local_unlock_key_is_not_a_portable_recovery_path(tmp_path):
    """Copying the DPAPI blob (or the vault) to another account/PC never opens the vault without the passphrase."""
    local = tmp_path / "AppData"
    v = V.Vault(tmp_path / "p" / "vault.json", local_dir=local, protector=FakeDPAPI(b"A"), kdf_override=FAST)
    v.create(PASS, SECRETS)
    moved = V.Vault(tmp_path / "p" / "vault.json", local_dir=local, protector=FakeDPAPI(b"B"), kdf_override=FAST)
    assert moved.try_local_unlock() is False and moved.state() == "locked"
    moved.unlock(PASS)
    assert moved.secrets() == SECRETS


def test_restore_through_the_manager_into_a_new_profile(prof, tmp_path):
    usb = tmp_path / "USB"
    config.VAULT.set_backup_dirs([prof / "vault-backup", usb])
    config.load()
    config.VAULT.create(PASS, SECRETS)
    # brand-new profile on the "reinstalled" system
    new = tmp_path / "newprof"
    new.mkdir()
    config.PROFILE_DIR = new
    config.VAULT = V.Vault(new / "vault.json", backup_dirs=[new / "vault-backup"], kdf_override=FAST)
    config.SETTINGS_FILE = new / "settings.json"
    chk = vaultmgr.check_backup(usb / "vault-backup.json", PASS)
    assert chk["ok"] and chk["count"] == len(SECRETS)
    res = vaultmgr.restore(usb / "vault-backup.json", PASS)
    assert sorted(res["fields"]) == sorted(SECRETS) and config.VAULT.state() == "unlocked"
