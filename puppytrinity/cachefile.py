"""Small persistent key -> value caches with expiry (tag info, translations, related tags).

Kept in memory and saved to PUPPYTRINITY/_cache/<name>.json at most every few seconds, so
tag knowledge survives restarts and searches don't repeat dozens of lookups.
"""
from __future__ import annotations

import atexit
import json
import threading
import time

from . import config

_DIR = config.DATA_DIR / "_cache"
_all: list["Store"] = []


class Store:
    def __init__(self, name: str, ttl: float = 7 * 86400, miss_ttl: float = 86400, max_items: int = 20000):
        self.path = _DIR / f"{name}.json"
        self.ttl, self.miss_ttl, self.max_items = ttl, miss_ttl, max_items
        self._data: dict[str, list] = {}       # key -> [saved_at, value]
        self._loaded = False
        self._dirty = False
        self._last_save = 0.0
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        _all.append(self)

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._data = {k: v for k, v in raw.items() if isinstance(v, list) and len(v) == 2}
        except Exception:  # noqa: BLE001 - missing or corrupt: start empty
            self._data = {}

    def get(self, key: str) -> tuple[bool, object]:
        """(found, value). A stored None means "looked up: doesn't exist"."""
        self._load()
        hit = self._data.get(key)
        if not hit:
            return False, None
        saved, value = hit
        if time.time() - saved > (self.ttl if value is not None else self.miss_ttl):
            return False, None
        return True, value

    def put(self, key: str, value) -> None:
        self._load()
        with self._lock:
            self._data[key] = [time.time(), value]
            self._dirty = True
        if time.time() - self._last_save > 5:
            self.save()
        elif not getattr(self, "_timer", None):
            # a burst of new entries: save once a few seconds after it, even if nothing else comes
            self._timer = threading.Timer(5.0, self._timed_save)
            self._timer.daemon = True
            self._timer.start()

    def _timed_save(self) -> None:
        self._timer = None
        self.save()

    def save(self) -> None:
        # called from the event loop and from a timer thread: copy under the lock, write outside it
        with self._lock:
            if not self._dirty:
                return
            if len(self._data) > self.max_items:        # drop the oldest entries
                keep = sorted(self._data.items(), key=lambda kv: kv[1][0])[-int(self.max_items * 0.8):]
                self._data = dict(keep)
            snapshot = dict(self._data)
            self._dirty = False
            self._last_save = time.time()
        with self._write_lock:
            try:
                _DIR.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(f".{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self.path)
            except OSError:
                with self._lock:
                    self._dirty = True                  # try again next time


@atexit.register
def _flush_all() -> None:
    for s in _all:
        s.save()
