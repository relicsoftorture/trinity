"""Settings > "Keys & backup": vault and profile endpoints (/api/vault/..., /api/profile/...).

All of them act on this PC's files, so they are refused for phone/LAN visitors (server.LOCAL_ONLY_PREFIXES).
Responses carry field names, counts and plain-language messages, never a secret value, and
passphrases are only ever read from request bodies (never URLs) and never logged.
"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import config, vault as V, vaultmgr

router = APIRouter()
_fail_times: list[float] = []


def _guard(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except V.WrongPassphrase as e:
        _fail_times.append(time.time())
        raise HTTPException(401, str(e)) from None
    except V.VaultLocked as e:
        raise HTTPException(423, str(e)) from None
    except V.VaultMissing as e:
        raise HTTPException(404, str(e)) from None
    except V.VaultError as e:
        raise HTTPException(400, str(e)) from None
    except OSError as e:
        raise HTTPException(400, f"{type(e).__name__}: {e.strerror or e}") from None


def _throttle() -> None:
    """Argon2 already makes guessing slow; this also stops a script hammering the unlock box."""
    now = time.time()
    recent = [t for t in _fail_times if now - t < 60]
    _fail_times[:] = recent
    if len(recent) >= 8:
        raise HTTPException(429, "Too many wrong passphrases. Wait a minute and try again.")


@router.get("/api/vault/status")
async def vault_status():
    return vaultmgr.status()


class PassIn(BaseModel):
    passphrase: str


@router.post("/api/vault/create")
async def vault_create(body: PassIn):
    return _guard(vaultmgr.create_and_migrate, body.passphrase)


@router.post("/api/vault/unlock")
async def vault_unlock(body: PassIn):
    _throttle()
    return _guard(vaultmgr.unlock, body.passphrase)


class LockIn(BaseModel):
    forget_this_pc: bool = False


@router.post("/api/vault/lock")
async def vault_lock(body: LockIn):
    vaultmgr.lock(body.forget_this_pc)
    return {"ok": True}


class ChangeIn(BaseModel):
    old: str
    new: str


@router.post("/api/vault/change-passphrase")
async def vault_change(body: ChangeIn):
    _throttle()
    _guard(config.VAULT.change_passphrase, body.old, body.new)
    return {"ok": True}


@router.post("/api/vault/verify")
async def vault_verify():
    return vaultmgr.verify()


class DirIn(BaseModel):
    path: str = ""


@router.post("/api/vault/backup-dir")
async def vault_backup_dir(body: DirIn):
    problems = _guard(vaultmgr.set_backup_dir, body.path.strip())
    return {"ok": True, "problems": problems, "status": vaultmgr.status()}


@router.post("/api/vault/export")
async def vault_export(body: DirIn):
    if not body.path.strip():
        raise HTTPException(400, "Choose a file or folder for the backup.")
    return {"path": _guard(vaultmgr.export_backup, body.path.strip())}


@router.get("/api/vault/download")
async def vault_download():
    """The encrypted vault as a file, for the browser's Save dialog."""
    if not config.VAULT.unlocked:
        raise HTTPException(423, "Unlock the vault to download a backup.")
    _guard(config.VAULT.refresh_backups)
    return FileResponse(config.VAULT.path, filename="trinity-vault-backup.json", media_type="application/json")


async def _backup_file(path: str, upload: UploadFile | None) -> tuple[Path, bool]:
    if upload is not None and upload.filename:
        data = await upload.read(2_000_000 + 1)
        if len(data) > 2_000_000:
            raise HTTPException(400, "That file is too big to be a Trinity vault backup.")
        tmp = Path(tempfile.mkstemp(prefix="vault-upload-", suffix=".json")[1])
        tmp.write_bytes(data)
        return tmp, True
    if path.strip():
        p = Path(path.strip()).expanduser()
        if p.stat().st_size > 2_000_000:
            raise HTTPException(400, "That file is too big to be a Trinity vault backup.")
        return p, False
    raise HTTPException(400, "Choose a backup file.")


@router.post("/api/vault/test-backup")
async def vault_test_backup(passphrase: str = Form(...), path: str = Form(""), file: UploadFile | None = File(None)):
    _throttle()
    f, temp = await _backup_file(path, file)
    try:
        return _guard(vaultmgr.check_backup, f, passphrase)
    finally:
        if temp:
            f.unlink(missing_ok=True)


@router.post("/api/vault/restore")
async def vault_restore(passphrase: str = Form(...), path: str = Form(""), replace: bool = Form(False),
                        file: UploadFile | None = File(None)):
    _throttle()
    f, temp = await _backup_file(path, file)
    try:
        return _guard(vaultmgr.restore, f, passphrase, replace)
    finally:
        if temp:
            f.unlink(missing_ok=True)


@router.get("/api/profile/status")
async def profile_status():
    return vaultmgr.profile_status()


class LocationIn(BaseModel):
    path: str
    copy_existing: bool = True
    create: bool = False


@router.post("/api/profile/location")
async def profile_location(body: LocationIn):
    return _guard(vaultmgr.choose_location, body.path, body.copy_existing, body.create)
