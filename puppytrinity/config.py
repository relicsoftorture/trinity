"""Paths and user settings (API keys etc.).

Two places:
- DATA_DIR, the PUPPYTRINITY folder next to the app: saved images, caches, the Python setup.
- PROFILE_DIR, the portable profile: settings, the encrypted credential vault (vault.json),
  favourites, follows and the "For you" taste. By default a fixed per-user folder
  (%APPDATA%\\PUPPYTRINITY on Windows); it can be moved to any folder, e.g. D:\\TrinityProfile,
  so it survives a Windows reinstall (see resolve_profile and vault.py).

API keys and other credentials are NOT kept in settings.json once a vault exists: they are
encrypted in vault.json (credentials.py lists every such field). config.load() still returns
them merged in, so code that reads settings keeps working.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

from . import credentials, vault as vaultmod

ROOT = Path(__file__).resolve().parent
# PUPPYTRINITY_HOME is set by the launcher; ARTFINDER_HOME is its name before the app was renamed
DATA_DIR = Path(os.environ.get("PUPPYTRINITY_HOME") or os.environ.get("ARTFINDER_HOME")
                or Path.home() / "PUPPYTRINITY")
SAVE_DIR = DATA_DIR / "saved"


def _bootstrap_dir() -> Path:
    """The fixed per-user folder: the default profile, the Windows-protected unlock key, and one
    of the places the chosen profile location is remembered."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "PUPPYTRINITY"


POINTER_NAME = "profile_location.json"


def read_pointer(folder: Path) -> Path | None:
    try:
        v = json.loads((folder / POINTER_NAME).read_text(encoding="utf-8")).get("profile_dir")
        return Path(v) if v else None
    except Exception:  # noqa: BLE001 - none yet / unreadable
        return None


def resolve_profile(env: str | None, data_dir: Path, bootstrap: Path) -> tuple[Path, dict]:
    """Where the profile is, and whether it is usable.

    Order: PUPPYTRINITY_PROFILE, then the location chosen in Settings/launcher (remembered next
    to the app and in the per-user folder), then the per-user default. A chosen location that
    isn't there (drive unplugged, different letter) is NEVER silently replaced by a new empty
    profile: state is "unavailable" and a clearly marked temporary profile is used instead, so
    the app still starts and the UI can warn."""
    if env:
        return Path(env), {"source": "env", "state": "ok", "configured": env}
    chosen = read_pointer(data_dir) or read_pointer(bootstrap)
    if chosen is None:
        return bootstrap, {"source": "default", "state": "ok", "configured": str(bootstrap)}
    try:
        usable = chosen.is_dir() and os.access(chosen, os.W_OK)
    except OSError:
        usable = False
    if usable:
        return chosen, {"source": "chosen", "state": "ok", "configured": str(chosen)}
    return data_dir / "_profile_unavailable", {
        "source": "chosen", "state": "unavailable", "configured": str(chosen),
        "reason": f"The profile folder {chosen} can't be reached (is the drive plugged in?). "
                  "Trinity is using a temporary empty profile; nothing you change now is saved to your real one."}


BOOTSTRAP_DIR = _bootstrap_dir()
PROFILE_DIR, PROFILE_STATUS = resolve_profile(os.environ.get("PUPPYTRINITY_PROFILE"), DATA_DIR, BOOTSTRAP_DIR)
SETTINGS_FILE = PROFILE_DIR / "settings.json"
for _d in (DATA_DIR, SAVE_DIR, PROFILE_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# what lives in the profile (files, then folders)
PROFILE_FILES = ("settings.json", "favorites.json", "follows.json", "prefs.json", "vault.json", "vault.json.bak")
PROFILE_DIRS = ("favorites_thumbs",)
_ADOPTED = ".adopted"
_APP_NAMES = ("PUPPYTRINITY", "ArtFinder")


def previous_installs(data_dir: Path, roots: list[Path]) -> list[Path]:
    """App folders (PUPPYTRINITY or the older ArtFinder) holding a settings.json: this copy's
    own folder, plus copies unzipped next to it or in Downloads/Desktop/Documents."""
    found = []
    def add(p: Path):
        try:
            if (p / "settings.json").is_file() and p not in found:
                found.append(p)
        except OSError:
            pass
    add(data_dir)
    for root in roots:
        for name in _APP_NAMES:
            add(root / name)
        try:
            subs = [d for d in root.iterdir() if d.is_dir()]
        except OSError:
            continue
        for d in subs[:500]:
            for name in _APP_NAMES:
                add(d / name)
    return found


def adopt_previous(profile: Path, data_dir: Path, roots: list[Path]) -> Path | None:
    """First start with a profile folder: copy settings, keys, favourites, follows and taste
    from the most recently used earlier copy of the app. Runs once; never overwrites anything
    already in the profile; the old copy is left as it was."""
    if (profile / _ADOPTED).exists():
        return None
    def when(p: Path) -> float:
        try:
            return (p / "settings.json").stat().st_mtime
        except OSError:
            return 0.0
    src = max(previous_installs(data_dir, roots), key=when, default=None)
    if src is not None:
        for name in PROFILE_FILES:
            if (src / name).is_file() and not (profile / name).exists():
                try:
                    shutil.copy2(src / name, profile / name)
                except OSError:
                    pass
        for name in PROFILE_DIRS:
            if (src / name).is_dir():
                try:
                    shutil.copytree(src / name, profile / name, dirs_exist_ok=True)
                except (OSError, shutil.Error):
                    pass
    try:
        (profile / _ADOPTED).write_text(json.dumps({"from": str(src or ""), "at": time.time()}), encoding="utf-8")
    except OSError:
        pass
    return src


def _search_roots() -> list[Path]:
    home = Path.home()
    roots = [DATA_DIR.parent.parent, home / "Downloads", home / "Desktop", home / "Documents"]
    return [r for i, r in enumerate(roots) if r not in roots[:i]]


try:
    _from = adopt_previous(PROFILE_DIR, DATA_DIR, _search_roots()) if PROFILE_STATUS["state"] == "ok" else None
    if _from:
        print(f"   Brought over your keys, settings and favourites from {_from}")
except Exception:  # noqa: BLE001 - never stop the app from starting over this
    pass

USER_AGENT = "PUPPYTRINITY/1.0 (personal image search)"

DEFAULTS = {
    # sources on/off
    "sources": {"danbooru": True, "gelbooru": True, "safebooru": True, "e621": True,
                "yandere": True, "konachan": True, "zerochan": True, "sankaku": True,
                "pixiv": True, "rule34": False, "tbib": True, "wallhaven": True, "sakugabooru": True,
                "deviantart": True, "tumblr": True, "reddit": True, "bluesky": True, "xbooru": True,
                # added later; off until switched on (keys or niche coverage), see sources.py
                "derpibooru": False, "furbooru": False, "aibooru": False, "openverse": False, "brave": False,
                "flickr": False, "mastodon": False, "lemmy": False},
    # optional accounts / keys (only ever sent to the matching site)
    "danbooru_login": "", "danbooru_api_key": "",
    "gelbooru_user_id": "", "gelbooru_api_key": "",
    "rule34_user_id": "", "rule34_api_key": "",
    "e621_username": "", "e621_api_key": "",
    "saucenao_api_key": "",
    "pixiv_refresh_token": "", "pixiv_user": "",
    "zerochan_username": "",
    "deviantart_client_id": "", "deviantart_client_secret": "",
    "tumblr_api_key": "",
    "reddit_client_id": "",
    "bluesky_handle": "", "bluesky_app_password": "",
    "anthropic_api_key": "",
    "flickr_api_key": "", "brave_api_key": "",
    "openverse_client_id": "", "openverse_client_secret": "", "derpibooru_api_key": "",
    "mastodon_token": "", "dashscope_api_key": "",
    # not secret: which Mastodon / Lemmy servers to search, and where else to keep vault backups
    "mastodon_instance": "mastodon.social", "lemmy_instance": "lemmy.world",
    "vault_backup_dir": "",
    # extra boards of a known family, as JSON: [{"key","name","family","url"}] (see sources_more.make_board)
    "custom_boards": "",
    # character presets: which one the Search "Mimi" shortcut starts; and whether a lone "mimi"
    # in a description means Mimi (Typh) (other Mimis stay one click away)
    "default_character": "mimi", "preset_bare_name": "1",
    "semantic_rank": "",                  # "1": also score how well pictures match the words (optional model)
    # image generation: where models/pictures go ("" = defaults), an optional own diffusers folder,
    # and the hosted Alibaba region / model ids (copy exact ids from your Model Studio console)
    "generate_models_dir": "", "generate_dir": "", "generate_local_model_dir": "",
    "dashscope_region": "intl", "dashscope_model": "qwen-image-plus", "dashscope_edit_model": "qwen-image-edit",
    # extra tags you never want to see (space-separated)
    "blacklist": "",
    # strict AI detection for untagged images: "off", "mark" or "hide"
    "strict_ai": "off",
    # "For you": nudge results towards artists/characters you save ("1" on, "" off)
    "personalize": "1",
    # the agent's local model: use it when installed ("1"), and on the graphics card ("1")
    "agent_model": "1", "agent_gpu": "1",
    # phone access over Wi-Fi ("1" = on; needs a password; applies on restart)
    "lan_enabled": "", "lan_password": "",
}

_lock = threading.RLock()


def _vault_backup_dirs() -> list[Path]:
    dirs = [PROFILE_DIR / "vault-backup"]
    try:
        extra = json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get("vault_backup_dir")
    except Exception:  # noqa: BLE001
        extra = ""
    if extra and isinstance(extra, str):
        dirs.append(Path(extra))
    return dirs


# The credential vault of this profile. Opened automatically when this Windows account has
# already unlocked it (DPAPI); otherwise "locked" until the passphrase is entered in Settings.
VAULT = vaultmod.Vault(PROFILE_DIR / "vault.json", backup_dirs=_vault_backup_dirs(), local_dir=BOOTSTRAP_DIR,
                       protector=vaultmod.default_protector())
try:
    VAULT.try_local_unlock()
except Exception:  # noqa: BLE001 - never stop the app from starting over this
    pass


def _raw() -> dict:
    try:
        d = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001 - corrupt file: fall back to defaults
        return {}


def _credentials(raw: dict) -> dict:
    """Credential values currently available: from the vault when unlocked, from the old
    plaintext settings file when no vault exists yet, nothing while it is locked."""
    state = VAULT.state()
    if state == "unlocked":
        return VAULT.secrets()
    if state == "none":
        return {k: v for k, v in raw.items() if credentials.is_credential(k) and isinstance(v, str)}
    return {}


def load() -> dict:
    with _lock:
        data = _raw()
        out = json.loads(json.dumps(DEFAULTS))
        for k, v in data.items():
            if credentials.is_credential(k):
                continue                      # credentials come from the vault, below
            if k == "sources" and isinstance(v, dict):
                out["sources"].update({s: bool(on) for s, on in v.items() if s in out["sources"]})
            elif k in out:
                out[k] = v
        for k, v in _credentials(data).items():
            if k in out and isinstance(v, str):
                out[k] = v
        return out


def _write_settings(cur: dict) -> None:
    """settings.json holds no credential once a vault exists (it never gets them back)."""
    keep_creds = VAULT.state() == "none"
    body = {k: v for k, v in cur.items() if keep_creds or not credentials.is_credential(k)}
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)


def save(new: dict) -> dict:
    """Save settings. Credentials go to the vault (encrypted) once it exists; while the vault is
    locked they can't be changed (vault.VaultLocked), other settings still can."""
    with _lock:
        cur = load()
        creds = {}
        for k, v in new.items():
            if k == "sources" and isinstance(v, dict):
                cur["sources"].update({s: bool(on) for s, on in v.items() if s in cur["sources"]})
            elif k in cur and isinstance(v, str):
                if credentials.is_credential(k):
                    creds[k] = v.strip()
                else:
                    cur[k] = v.strip()
        if creds:
            state = VAULT.state()
            if state == "unlocked":
                VAULT.update(creds)
            elif state != "none":
                raise vaultmod.VaultLocked("The credential vault is locked. Unlock it in Settings to change keys.")
            cur.update(creds)
        _write_settings(cur)
        VAULT.set_backup_dirs(_vault_backup_dirs())
        return cur


def known_secret_values() -> list[str]:
    """Current values of every secret credential (for redacting them out of text)."""
    try:
        vals = _credentials(_raw())
    except Exception:  # noqa: BLE001
        return []
    return [v for k, v in vals.items() if credentials.is_secret(k) and isinstance(v, str) and len(v) >= 6]


_SECRET_IN_TEXT = re.compile(r"(?i)(api_key|apikey|user_id|password|passwd|token|secret|client_secret|access_token|"
                             r"refresh_token|authorization)([=:]\s*|\"?\s*:\s*\"?)[^&\s'\",}]+")


def scrub(text: str) -> str:
    """Hide keys/passwords in text (URLs with api_key=..., auth headers, and any saved secret's
    exact value wherever it shows up) before it's logged or shown."""
    out = _SECRET_IN_TEXT.sub(lambda m: m.group(1) + m.group(2) + "***", str(text))
    for v in known_secret_values():
        if v in out:
            out = out.replace(v, "***")
    return out


def log_exception(where: str) -> None:
    """Append the current exception's traceback to ArtFinder's errors.log (keys hidden), so a
    problem can be reported exactly. Capped at about 1 MB."""
    import traceback
    try:
        path = DATA_DIR / "errors.log"
        if path.exists() and path.stat().st_size > 1_000_000:
            path.write_text("", encoding="utf-8")
        with path.open("a", encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}  {where}\n{scrub(traceback.format_exc())}\n")
    except OSError:
        pass


def zerochan_ua() -> str:
    """Zerochan asks API clients to identify themselves with a username."""
    return f"PUPPYTRINITY - {load().get('zerochan_username') or 'anonymous'}"


def public(settings: dict) -> dict:
    """Settings for the UI: secret credentials are reported as set/unset and never sent back.
    Which fields are secret comes from the explicit registry (credentials.py); the old
    name-suffix rule stays as a safety net for fields nobody registered yet."""
    out = {}
    for k, v in settings.items():
        if credentials.is_secret(k) or (not credentials.is_credential(k) and k.endswith(
                ("_api_key", "_token", "_password", "_secret"))):
            out[k] = bool(v)
        else:
            out[k] = v
    return out
