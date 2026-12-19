"""Encrypted, portable credential vault.

What is stored: every credential in credentials.py (API keys, tokens, client secrets, app
passwords, ...) as one JSON document, encrypted with AES-256-GCM. The key comes from a master
passphrase through Argon2id (scrypt only if argon2-cffi isn't installed). The passphrase is never
stored anywhere.

Files (all hold the *same* encrypted document, so one passphrase opens any of them):
  <profile>/vault.json                 the live vault, in the portable profile folder (e.g. D:\\TrinityProfile)
  <profile>/vault.json.bak             the previous generation, kept by every atomic write
  <backup dir>/vault-backup.json       rewritten automatically whenever a credential changes
  <backup dir>/vault-backup.json.bak   the generation before that
  anything you export                  `export_to()`

Convenience, not security: after you unlock once, the derived *key* (not the passphrase) is kept
under Windows DPAPI in the per-user app folder, so Trinity opens the vault by itself on this
Windows account. DPAPI does not survive a Windows reinstall, which is the point of the portable
files above: after a reinstall you unlock once with the passphrase and DPAPI is set up again.

No program can recover credentials when every copy of the vault and its backups is gone, or if
the passphrase is forgotten. That is what encryption means.
"""
from __future__ import annotations

import base64
import json
import os
import secrets as _secrets
import threading
import time
import uuid
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FORMAT, VERSION = "puppytrinity-vault", 1
MIN_PASSPHRASE = 10
# Argon2id: 64 MiB, 3 passes, 4 lanes (a good interactive setting; ~0.2 s on a modern PC).
DEFAULT_KDF = {"alg": "argon2id", "t": 3, "m_kib": 65536, "p": 4}
MAX_M_KIB, MAX_T = 1024 * 1024, 20          # a file claiming more is refused (can't be used to exhaust memory)
LOCAL_UNLOCK_NAME = "local_unlock.json"


class VaultError(Exception):
    """A problem worded for the person using the app."""


class VaultLocked(VaultError):
    pass


class WrongPassphrase(VaultError):
    pass


class VaultMissing(VaultError):
    pass


# ---------------------------------------------------------------- crypto

def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"), validate=True)


def _kdf_available() -> str:
    try:
        import argon2.low_level  # noqa: F401
        return "argon2id"
    except Exception:  # noqa: BLE001
        return "scrypt"


def new_kdf(**override) -> dict:
    kdf = dict(DEFAULT_KDF)
    if _kdf_available() == "scrypt":
        kdf = {"alg": "scrypt", "n": 2 ** 17, "r": 8, "p": 1}
    kdf.update(override)
    kdf["salt"] = _b64(_secrets.token_bytes(16))
    return kdf


def derive_key(passphrase: str, kdf: dict) -> bytes:
    salt = _unb64(kdf["salt"])
    if len(salt) < 8:
        raise VaultError("The vault file is damaged (bad salt).")
    pw = passphrase.encode("utf-8")
    alg = kdf.get("alg")
    if alg == "argon2id":
        t, m, p = int(kdf["t"]), int(kdf["m_kib"]), int(kdf["p"])
        if not (1 <= t <= MAX_T and 8 <= m <= MAX_M_KIB and 1 <= p <= 16):
            raise VaultError("The vault file asks for unreasonable key-derivation settings; refusing to open it.")
        from argon2.low_level import Type, hash_secret_raw
        return hash_secret_raw(pw, salt, time_cost=t, memory_cost=m, parallelism=p, hash_len=32, type=Type.ID)
    if alg == "scrypt":
        n, r, p = int(kdf["n"]), int(kdf["r"]), int(kdf["p"])
        if not (2 ** 10 <= n <= 2 ** 21 and n & (n - 1) == 0 and 1 <= r <= 16 and 1 <= p <= 8):
            raise VaultError("The vault file asks for unreasonable key-derivation settings; refusing to open it.")
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
        return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(pw)
    raise VaultError(f"Unknown key-derivation method {alg!r}.")


def _aad(env: dict) -> bytes:
    head = {k: env[k] for k in ("format", "version", "vault_id", "kdf", "cipher")}
    return json.dumps(head, sort_keys=True, separators=(",", ":")).encode("utf-8")


def seal(key: bytes, header: dict, payload: dict) -> dict:
    env = {"format": FORMAT, "version": VERSION, "vault_id": header["vault_id"], "kdf": header["kdf"],
           "cipher": "aes-256-gcm"}
    nonce = _secrets.token_bytes(12)               # fresh random nonce for every write
    ct = AESGCM(key).encrypt(nonce, json.dumps(payload, separators=(",", ":")).encode("utf-8"), _aad(env))
    env["nonce"], env["ct"] = _b64(nonce), _b64(ct)
    return env


def parse(raw: bytes) -> dict:
    """Envelope from file bytes, or VaultError when it isn't a (complete) vault file."""
    try:
        env = json.loads(raw.decode("utf-8"))
        assert env["format"] == FORMAT and int(env["version"]) == VERSION
        assert isinstance(env["kdf"], dict) and env["cipher"] == "aes-256-gcm"
        _unb64(env["nonce"]), _unb64(env["ct"])
        assert isinstance(env["vault_id"], str)
    except Exception:  # noqa: BLE001 - empty, truncated, wrong file
        raise VaultError("This isn't a complete Trinity vault file.") from None
    return env


def open_with_key(env: dict, key: bytes) -> dict:
    try:
        plain = AESGCM(key).decrypt(_unb64(env["nonce"]), _unb64(env["ct"]), _aad(env))
        data = json.loads(plain.decode("utf-8"))
    except InvalidTag:
        raise WrongPassphrase("Wrong passphrase, or the file was altered or damaged.") from None
    if not isinstance(data, dict) or not isinstance(data.get("secrets"), dict):
        raise VaultError("The vault's contents are not in the expected format.")
    return data


# ---------------------------------------------------------------- files

def atomic_write(path: Path, data: bytes, keep_previous: str | None = ".bak") -> None:
    """Write so a crash at any moment leaves either the old file or the new one (or the old one
    as `.bak`): temp file in the same folder, fsync, previous generation rotated, atomic replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if keep_previous and path.exists():
            bak = path.with_name(path.name + keep_previous)
            try:
                parse(path.read_bytes())                 # only a *good* generation becomes the .bak
                bak_tmp = bak.with_name(bak.name + ".tmp")
                bak_tmp.write_bytes(path.read_bytes())
                os.replace(bak_tmp, bak)
            except (VaultError, OSError):
                pass
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    try:                                                   # make the rename itself durable (not on Windows)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


class WindowsDPAPI:
    """Per-Windows-account protection of the derived key. Convenience only: it does not survive
    a Windows reinstall (the portable vault + passphrase do)."""
    ENTROPY = b"puppytrinity-vault-key-v1"

    @staticmethod
    def available() -> bool:
        return os.name == "nt"

    def _call(self, data: bytes, protect: bool) -> bytes:
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        def blob(b: bytes):
            buf = ctypes.create_string_buffer(b, len(b))
            return Blob(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf
        crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
        inb, keep1 = blob(data)
        ent, keep2 = blob(self.ENTROPY)
        out = Blob()
        UI_FORBIDDEN = 0x1
        if protect:
            ok = crypt32.CryptProtectData(ctypes.byref(inb), "Trinity vault key", ctypes.byref(ent), None, None,
                                          UI_FORBIDDEN, ctypes.byref(out))
        else:
            ok = crypt32.CryptUnprotectData(ctypes.byref(inb), None, ctypes.byref(ent), None, None,
                                            UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise VaultError("Windows could not protect/unprotect the key (different Windows account or install).")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(out.pbData)
            del keep1, keep2

    def protect(self, data: bytes) -> bytes:
        return self._call(data, True)

    def unprotect(self, data: bytes) -> bytes:
        return self._call(data, False)


def default_protector():
    return WindowsDPAPI() if WindowsDPAPI.available() else None


# ---------------------------------------------------------------- the vault

class Vault:
    """One profile's vault. All methods are safe to call from several threads."""

    def __init__(self, path: Path, backup_dirs: list[Path] | None = None, local_dir: Path | None = None,
                 protector=None, kdf_override: dict | None = None):
        self.path = Path(path)
        self.backup_dirs = [Path(p) for p in (backup_dirs or [])]
        self.local_dir = Path(local_dir) if local_dir else None     # where the DPAPI-protected key lives
        self.protector = protector
        self.kdf_override = kdf_override or {}
        self._lock = threading.RLock()
        self._key: bytes | None = None
        self._header: dict | None = None
        self._data: dict | None = None            # the decrypted payload while unlocked
        self.last_recovery = ""                   # "recovered from <where>" after a fallback read
        self.backup_errors: list[str] = []

    # ------------------------------------------------------------ discovery
    def candidates(self) -> list[Path]:
        out = [self.path, self.path.with_name(self.path.name + ".bak")]
        for d in self.backup_dirs:
            out += [d / "vault-backup.json", d / "vault-backup.json.bak"]
        return out

    def _read_envelopes(self) -> list[tuple[Path, dict]]:
        found = []
        for p in self.candidates():
            try:
                found.append((p, parse(p.read_bytes())))
            except (VaultError, OSError):
                continue
        return found

    def exists(self) -> bool:
        return bool(self._read_envelopes())

    @property
    def unlocked(self) -> bool:
        return self._data is not None

    def state(self) -> str:
        """none (no vault anywhere) / locked / unlocked / damaged (files exist but none is complete)."""
        if self.unlocked:
            return "unlocked"
        if self._read_envelopes():
            return "locked"
        if any(p.exists() for p in self.candidates()):
            return "damaged"
        return "none"

    # ------------------------------------------------------------ opening
    def _open_best(self, passphrase: str | None = None, key: bytes | None = None) -> tuple[Path, dict, dict, bytes]:
        """Decrypt every readable copy; use the newest generation. Raises WrongPassphrase when copies
        exist but none opens, VaultMissing when there are none."""
        envs = self._read_envelopes()
        if not envs:
            raise VaultMissing("No vault found.")
        good, wrong = [], 0
        keys: dict[str, bytes] = {}
        for p, env in envs:
            try:
                k = key
                if k is None:
                    tag = json.dumps(env["kdf"], sort_keys=True)
                    if tag not in keys:
                        keys[tag] = derive_key(passphrase or "", env["kdf"])
                    k = keys[tag]
                good.append((p, env, open_with_key(env, k), k))
            except WrongPassphrase:
                wrong += 1
        if not good:
            raise WrongPassphrase("Wrong passphrase, or the vault is damaged." if wrong else "Vault unreadable.")
        good.sort(key=lambda g: (g[2].get("seq", 0), g[2].get("updated", 0)), reverse=True)
        return good[0]

    def unlock(self, passphrase: str) -> str:
        with self._lock:
            path, env, data, key = self._open_best(passphrase=passphrase)
            self._install(env, data, key)
            self.last_recovery = "" if path == self.path else f"Opened the copy at {path}"
            if path != self.path:
                self._persist()                        # repair the live file from the good copy
            self._remember_key()
            return self.last_recovery

    def try_local_unlock(self) -> bool:
        """Open with the DPAPI-protected key, if this Windows account has one for this vault."""
        with self._lock:
            if self.unlocked:
                return True
            if not (self.protector and self.local_dir):
                return False
            f = self.local_dir / LOCAL_UNLOCK_NAME
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                key = self.protector.unprotect(_unb64(rec["blob"]))
                envs = [e for _, e in self._read_envelopes() if e["vault_id"] == rec.get("vault_id")]
                if not envs:
                    return False
                self._header = None
                _, env, data, key = self._open_best(key=key)
            except Exception:  # noqa: BLE001 - no record, other Windows account, vault replaced: stay locked
                return False
            self._install(env, data, key)
            return True

    def _install(self, env: dict, data: dict, key: bytes) -> None:
        self._header = {"vault_id": env["vault_id"], "kdf": env["kdf"]}
        self._key, self._data = key, data

    def _remember_key(self) -> None:
        if not (self.protector and self.local_dir and self._key and self._header):
            return
        try:
            rec = {"vault_id": self._header["vault_id"], "blob": _b64(self.protector.protect(self._key)),
                   "note": "Windows-account-protected key, not the passphrase."}
            atomic_write(self.local_dir / LOCAL_UNLOCK_NAME, json.dumps(rec).encode(), keep_previous=None)
        except Exception:  # noqa: BLE001 - convenience only
            pass

    def forget_local_key(self) -> None:
        if self.local_dir:
            try:
                (self.local_dir / LOCAL_UNLOCK_NAME).unlink()
            except OSError:
                pass

    def lock(self, forget_local: bool = False) -> None:
        with self._lock:
            self._key = self._data = self._header = None
            if forget_local:
                self.forget_local_key()

    # ------------------------------------------------------------ creating / changing
    def create(self, passphrase: str, secrets: dict | None = None) -> None:
        if len(passphrase) < MIN_PASSPHRASE:
            raise VaultError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
        with self._lock:
            if self.state() in ("locked", "unlocked"):
                raise VaultError("A vault already exists here. Unlock it, or restore a backup over it explicitly.")
            kdf = new_kdf(**self.kdf_override)
            header = {"vault_id": uuid.uuid4().hex, "kdf": kdf}
            key = derive_key(passphrase, kdf)
            data = {"secrets": {k: str(v) for k, v in (secrets or {}).items() if v not in (None, "")},
                    "seq": 0, "updated": time.time()}
            self._header, self._key, self._data = header, key, data
            self._persist()
            self._remember_key()

    def _persist(self) -> None:
        """Write the live vault and every backup location (atomically). The live write must succeed;
        a backup location that can't be written (drive unplugged) is reported, not fatal."""
        if not self.unlocked:
            raise VaultLocked("The vault is locked.")
        self._data["seq"] = int(self._data.get("seq", 0)) + 1
        self._data["updated"] = time.time()
        raw = json.dumps(seal(self._key, self._header, self._data), indent=1).encode("utf-8")
        atomic_write(self.path, raw)
        self.backup_errors = []
        for d in self.backup_dirs:
            try:
                atomic_write(d / "vault-backup.json", raw, keep_previous=".bak")
            except OSError as e:
                self.backup_errors.append(f"{d}: {e.strerror or type(e).__name__}")

    def secrets(self) -> dict:
        with self._lock:
            return dict(self._data["secrets"]) if self._data else {}

    def update(self, values: dict) -> None:
        """Set (non-empty string) or remove (None / "") credentials, then persist + back up."""
        with self._lock:
            if not self.unlocked:
                raise VaultLocked("The vault is locked: unlock it in Settings first.")
            cur = dict(self._data["secrets"])
            for k, v in values.items():
                if v in (None, ""):
                    cur.pop(k, None)
                else:
                    cur[k] = str(v)
            if cur == self._data["secrets"]:
                return
            self._data["secrets"] = cur
            self._persist()

    def change_passphrase(self, old: str, new: str) -> None:
        if len(new) < MIN_PASSPHRASE:
            raise VaultError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
        with self._lock:
            if not self.unlocked:
                raise VaultLocked("The vault is locked.")
            _, _, _, k = self._open_best(passphrase=old)       # proves the old passphrase
            kdf = new_kdf(**self.kdf_override)
            self._header = {"vault_id": self._header["vault_id"], "kdf": kdf}
            self._key = derive_key(new, kdf)
            self._persist()
            self._remember_key()

    # ------------------------------------------------------------ backups
    def export_to(self, dest: Path) -> Path:
        """Copy the current encrypted vault to `dest` (a file path, or a folder)."""
        with self._lock:
            if not self.unlocked:
                raise VaultLocked("Unlock the vault to export it.")
            self._persist()
            dest = Path(dest)
            if dest.is_dir():
                dest = dest / f"trinity-vault-backup-{time.strftime('%Y%m%d-%H%M%S')}.json"
            atomic_write(dest, self.path.read_bytes(), keep_previous=None)
            return dest

    def refresh_backups(self) -> list[str]:
        """Write the backups again (e.g. after choosing a new backup folder); returns problems."""
        with self._lock:
            if not self.unlocked:
                raise VaultLocked("Unlock the vault first.")
            self._persist()
            return list(self.backup_errors)

    def set_backup_dirs(self, dirs: list[Path]) -> None:
        with self._lock:
            self.backup_dirs = [Path(d) for d in dirs]

    @staticmethod
    def inspect_backup(path: Path, passphrase: str) -> dict:
        """Open a backup file WITHOUT installing it: proves it works. Returns only metadata."""
        raw = Path(path).read_bytes()
        env = parse(raw)
        data = open_with_key(env, derive_key(passphrase, env["kdf"]))
        return {"vault_id": env["vault_id"], "seq": data.get("seq", 0), "updated": data.get("updated", 0),
                "fields": sorted(data["secrets"]), "secrets": data["secrets"]}

    def restore_from(self, path: Path, passphrase: str, replace: bool = False) -> dict:
        """Install an exported/backup vault as this profile's vault (a fresh Windows install)."""
        with self._lock:
            raw = Path(path).read_bytes()
            env = parse(raw)
            key = derive_key(passphrase, env["kdf"])
            data = open_with_key(env, key)
            if self.state() in ("locked", "unlocked") and not replace:
                raise VaultError("This profile already has a vault. Restoring would replace it; confirm to continue.")
            atomic_write(self.path, raw)
            self._install(env, data, key)
            self._persist()                     # rewrites the live file and all backup folders
            self._remember_key()
            return {"fields": sorted(data["secrets"]), "seq": data.get("seq", 0)}
