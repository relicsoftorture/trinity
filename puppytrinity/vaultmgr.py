"""Vault + profile workflows used by Settings: create/migrate, unlock, backup, restore, verify,
and moving the profile to another folder or drive.

Nothing here ever returns a secret value; callers get field names, counts and plain-language
status only.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from . import config, credentials, vault as V

DISCLAIMER = ("Your credentials are encrypted with your passphrase. If you lose the passphrase, or lose every "
              "copy of the vault and its backups (for example the profile drive AND the backup drive), nobody "
              "can recover them, not even the developers: you would have to get new keys from each service.")


def _vault() -> V.Vault:
    return config.VAULT


def profile_status() -> dict:
    st = dict(config.PROFILE_STATUS)
    st["path"] = str(config.PROFILE_DIR)
    return st


def status() -> dict:
    v = _vault()
    state = v.state()
    raw = config._raw()
    plaintext = [k for k, val in raw.items() if credentials.is_credential(k) and val]
    creds = config._credentials(raw)
    return {
        "state": state,                                    # none / locked / unlocked / damaged
        "vault_file": str(v.path), "backup_dirs": [str(d) for d in v.backup_dirs],
        "backup_errors": list(v.backup_errors),
        "local_unlock": bool(v.protector),                 # Windows can open it for this account
        "plaintext_credentials": len(plaintext) if state == "none" else 0,   # waiting to be encrypted
        "providers": credentials.provider_report(creds, locked=state in ("locked", "damaged")),
        "profile": profile_status(),
        "disclaimer": DISCLAIMER,
        "min_passphrase": V.MIN_PASSPHRASE,
    }


# ------------------------------------------------------------ create / migrate

def create_and_migrate(passphrase: str) -> dict:
    """Encrypt every credential found in settings.json into a new vault, prove the vault and its
    backups open, and only then remove the plaintext copies. Any failure leaves settings.json exactly
    as it was."""
    v = _vault()
    with config._lock:
        if v.state() != "none":
            raise V.VaultError("A vault already exists for this profile.")
        if config.PROFILE_STATUS["state"] != "ok":
            raise V.VaultError(config.PROFILE_STATUS.get("reason") or "The profile folder isn't available.")
        raw = config._raw()
        found = {k: val for k, val in raw.items() if credentials.is_credential(k) and isinstance(val, str) and val}
        try:
            v.create(passphrase, found)
            # prove it before touching the plaintext: the files on disk must decrypt to exactly what we had
            for f in [v.path] + [d / "vault-backup.json" for d in v.backup_dirs if (d / "vault-backup.json").exists()]:
                if V.Vault.inspect_backup(f, passphrase)["secrets"] != found:
                    raise V.VaultError("The new vault did not read back correctly; nothing was changed.")
        except Exception:
            v.lock()
            for p in (v.path, v.path.with_name(v.path.name + ".bak")):
                p.unlink(missing_ok=True)
            for d in v.backup_dirs:
                for n in ("vault-backup.json", "vault-backup.json.bak"):
                    (d / n).unlink(missing_ok=True)
            v.forget_local_key()
            raise
        config._write_settings({**config.load(), **{k: "" for k in found}})
    return {"migrated": sorted(found), "count": len(found), "backup_errors": list(v.backup_errors)}


def reconcile_plaintext() -> int:
    """After an unlock: plaintext credentials found in settings.json (an old copy restored over the
    profile) are moved into the vault unless the vault already has that field, then removed."""
    v = _vault()
    raw = config._raw()
    stray = {k: val for k, val in raw.items() if credentials.is_credential(k) and isinstance(val, str) and val}
    if not stray or not v.unlocked:
        return 0
    have = v.secrets()
    v.update({k: val for k, val in stray.items() if not have.get(k)})
    config._write_settings(config.load())
    return len(stray)


def unlock(passphrase: str) -> dict:
    v = _vault()
    note = v.unlock(passphrase)
    reconcile_plaintext()
    return {"recovered": note}


def lock(forget_this_pc: bool = False) -> None:
    _vault().lock(forget_local=forget_this_pc)


def verify() -> dict:
    """Which providers still have their credentials (by field name only)."""
    s = status()
    ready = [p["label"] for p in s["providers"] if p["status"] == "ready"]
    broken = [p["label"] for p in s["providers"] if p["status"] == "incomplete"]
    return {"state": s["state"], "ready": ready, "incomplete": broken, "providers": s["providers"],
            "ok": s["state"] == "unlocked" and not broken}


# ------------------------------------------------------------ backups

def set_backup_dir(path: str) -> list[str]:
    """Add a second place (another drive, a synced folder) that always holds the current backup."""
    if path:
        p = Path(path).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        if not os.access(p, os.W_OK):
            raise V.VaultError(f"Can't write to {p}.")
    config.save({"vault_backup_dir": path})
    return _vault().refresh_backups() if _vault().unlocked else []


def export_backup(dest: str) -> str:
    return str(_vault().export_to(Path(dest).expanduser()))


def check_backup(path: Path, passphrase: str) -> dict:
    """Open a backup file with the passphrase, install nothing. Reports which providers it covers."""
    info = V.Vault.inspect_backup(path, passphrase)
    rep = credentials.provider_report(info["secrets"])
    return {"ok": True, "saved": time.strftime("%Y-%m-%d %H:%M", time.localtime(info["updated"])) if info["updated"] else "",
            "generation": info["seq"], "count": len(info["fields"]),
            "providers": [p for p in rep if p["has"]]}


def restore(path: Path, passphrase: str, replace: bool = False) -> dict:
    """Restore after a Windows reinstall: install the backup as this profile's vault."""
    if config.PROFILE_STATUS["state"] != "ok":
        raise V.VaultError(config.PROFILE_STATUS.get("reason") or "The profile folder isn't available.")
    with config._lock:
        out = _vault().restore_from(path, passphrase, replace=replace)
        reconcile_plaintext()
        config._write_settings(config.load())          # drop any plaintext leftovers
    return {**out, "providers": [p for p in credentials.provider_report(_vault().secrets()) if p["has"]]}


# ------------------------------------------------------------ profile location

def choose_location(path: str, copy_existing: bool = True, create: bool = False) -> dict:
    """Point Trinity at another profile folder (D:\\TrinityProfile, a USB drive, a synced folder).
    Takes effect after a restart. With `copy_existing`, the current profile is copied there first
    (nothing already in the target is overwritten); the old folder is left untouched."""
    if not path.strip():
        raise V.VaultError("Choose a folder.")
    dst = Path(path).expanduser()
    if not dst.is_absolute():
        raise V.VaultError("Use a full folder path such as D:\\TrinityProfile.")
    if not dst.exists():
        if not create:
            raise V.VaultError(f"{dst} doesn't exist. Check the drive is plugged in, or confirm to create it.")
        dst.mkdir(parents=True)
    if not dst.is_dir() or not os.access(dst, os.W_OK):
        raise V.VaultError(f"{dst} isn't a writable folder.")
    src = config.PROFILE_DIR
    report = {"copied": [], "kept": [], "conflicts": [], "failed": [], "verified": 0, "missing_refs": []}
    if copy_existing and config.PROFILE_STATUS["state"] == "ok" and src.resolve() != dst.resolve():
        report = config.copy_profile(src, dst)
        if report["failed"]:
            # don't point Trinity at a half-copied profile: the old one stays in use
            raise V.VaultError("These files didn't copy correctly, so the profile was NOT moved: "
                               + ", ".join(report["failed"][:8]) + ". Check the destination has free space and try again.")
    pointer = json.dumps({"profile_dir": str(dst), "set": time.time()})
    for folder in (config.DATA_DIR, config.BOOTSTRAP_DIR):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            V.atomic_write(folder / config.POINTER_NAME, pointer.encode(), keep_previous=None)
        except OSError:
            pass
    has_vault = (dst / "vault.json").exists()
    custom_gen = (config.load().get("generate_dir") or "").strip()
    return {"path": str(dst), "copied": report["copied"], "kept": report["kept"], "conflicts": report["conflicts"],
            "verified": report["verified"], "missing_refs": report["missing_refs"],
            "outside_profile": [f"generated pictures folder ({custom_gen})"] if custom_gen else [],
            "restart_required": True, "has_vault": has_vault,
            "env_override": bool(os.environ.get("PUPPYTRINITY_PROFILE"))}
