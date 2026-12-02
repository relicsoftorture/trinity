"""Paths and user settings (API keys etc.).

Two places:
- DATA_DIR, the PUPPYTRINITY folder next to the app: saved images, caches, the Python setup.
- PROFILE_DIR, a fixed per-user folder (%APPDATA%\\PUPPYTRINITY on Windows): settings and
  keys, favourites, follows and the "For you" taste. It doesn't depend on where the app was
  unzipped, so a new version run from any folder finds everything you set up.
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

ROOT = Path(__file__).resolve().parent
# PUPPYTRINITY_HOME is set by the launcher; ARTFINDER_HOME is its name before the app was renamed
DATA_DIR = Path(os.environ.get("PUPPYTRINITY_HOME") or os.environ.get("ARTFINDER_HOME")
                or Path.home() / "PUPPYTRINITY")
SAVE_DIR = DATA_DIR / "saved"


def _profile_dir() -> Path:
    if os.environ.get("PUPPYTRINITY_PROFILE"):
        return Path(os.environ["PUPPYTRINITY_PROFILE"])
    if os.name == "nt":
        base = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "PUPPYTRINITY"


PROFILE_DIR = _profile_dir()
SETTINGS_FILE = PROFILE_DIR / "settings.json"
for _d in (DATA_DIR, SAVE_DIR, PROFILE_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# what lives in the profile (files, then folders)
PROFILE_FILES = ("settings.json", "favorites.json", "follows.json", "prefs.json")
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
    _from = adopt_previous(PROFILE_DIR, DATA_DIR, _search_roots())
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
                "deviantart": True, "tumblr": True, "reddit": True, "bluesky": True, "xbooru": True},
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

_lock = threading.Lock()


def load() -> dict:
    with _lock:
        data = {}
        if SETTINGS_FILE.exists():
            try:
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - corrupt file: fall back to defaults
                data = {}
        out = json.loads(json.dumps(DEFAULTS))
        for k, v in data.items():
            if k == "sources" and isinstance(v, dict):
                out["sources"].update({s: bool(on) for s, on in v.items() if s in out["sources"]})
            elif k in out:
                out[k] = v
        return out


def save(new: dict) -> dict:
    cur = load()
    for k, v in new.items():
        if k == "sources" and isinstance(v, dict):
            cur["sources"].update({s: bool(on) for s, on in v.items() if s in cur["sources"]})
        elif k in cur and isinstance(v, str):
            cur[k] = v.strip()
    with _lock:
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, indent=2), encoding="utf-8")
        tmp.replace(SETTINGS_FILE)
    return cur


_SECRET_IN_TEXT = re.compile(r"(?i)(api_key|apikey|user_id|password|passwd|token|secret|client_secret|access_token|"
                             r"refresh_token|authorization)([=:]\s*|\"?\s*:\s*\"?)[^&\s'\",}]+")


def scrub(text: str) -> str:
    """Hide keys/passwords in text (URLs with api_key=..., auth headers) before it's logged."""
    return _SECRET_IN_TEXT.sub(lambda m: m.group(1) + m.group(2) + "***", str(text))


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
    """Settings for the UI: keys are reported as set/unset, never sent back."""
    out = {}
    for k, v in settings.items():
        if k.endswith(("_api_key", "_token", "_password", "_secret")):
            out[k] = bool(v)
        else:
            out[k] = v
    return out
