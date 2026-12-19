"""What this PC can run. Reads the GPU through nvidia-smi (no torch needed), RAM and free disk.

Everything here is a measurement of the machine or a rule of thumb stated as one; speeds are NOT
promised, because this project has not benchmarked generation on real GPUs.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import time
from pathlib import Path

GIB = 1024 ** 3
_cache: dict = {"t": 0.0, "v": None}


def _gpu() -> dict:
    """NVIDIA card via nvidia-smi: {name, vram_gb, free_gb, driver} or {} when there isn't one."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    try:
        out = subprocess.run([exe, "--query-gpu=name,memory.total,memory.free,driver_version",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return {}
    if out.returncode != 0 or not out.stdout.strip():
        return {}
    return parse_smi(out.stdout)


def parse_smi(text: str) -> dict:
    """First line of `nvidia-smi --query-gpu=... --format=csv,noheader,nounits` (memory in MiB)."""
    try:
        name, total, free, driver = [p.strip() for p in text.strip().splitlines()[0].split(",", 3)]
        return {"name": name, "vram_gb": round(float(total) / 1024, 2), "free_gb": round(float(free) / 1024, 2),
                "driver": driver}
    except (ValueError, IndexError):
        return {}


def _ram_gb() -> float:
    try:
        if os.name == "nt":
            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = MS()
            ms.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))  # type: ignore[attr-defined]
            return round(ms.ullTotalPhys / GIB, 1)
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / 1024 / 1024, 1)
    except (OSError, ValueError, AttributeError):
        pass
    return 0.0


def detect(path: str | Path = ".", fresh: bool = False) -> dict:
    now = time.time()
    if not fresh and _cache["v"] is not None and now - _cache["t"] < 20:
        info = dict(_cache["v"])
    else:
        info = {"gpu": _gpu(), "ram_gb": _ram_gb()}
        _cache.update(t=now, v=dict(info))
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        info["disk_free_gb"] = round(shutil.disk_usage(p).free / GIB, 1)
    except OSError:
        info["disk_free_gb"] = 0.0
    return info


def device_plan(vram_gb: float | None) -> str:
    """How to run SDXL on this card. 'full' keeps everything on the GPU, 'model_offload' moves one
    part at a time (fits 8 GB cards), 'sequential_offload' is slower and fits ~4 GB, 'cpu' is the
    last resort."""
    if not vram_gb or vram_gb < 3.5:
        return "cpu"
    if vram_gb >= 15:
        return "full"
    if vram_gb >= 7:
        return "model_offload"
    return "sequential_offload"


def advise(hw: dict, model_size_gb: float, min_ram_gb: float = 12.0) -> dict:
    """Plain-language fit of a model on this machine (a rule of thumb, not a benchmark)."""
    vram = (hw.get("gpu") or {}).get("vram_gb")
    plan = device_plan(vram)
    ram = hw.get("ram_gb") or 0
    notes: list[str] = []
    if plan == "cpu":
        level = "not-recommended"
        notes.append("No usable NVIDIA GPU found: generation would run on the CPU, which takes many minutes per picture. "
                     "A hosted provider (Settings > Generate) is a better fit for this PC.")
    elif plan == "full":
        level = "comfortable"
        notes.append(f"{vram:g} GB of video memory: the whole model stays on the GPU.")
    elif plan == "model_offload":
        level = "comfortable"
        notes.append(f"{vram:g} GB of video memory: the model runs in half precision and moves one part at a time to the GPU, "
                     "so it fits an 8 GB card but is slower than a 16 GB one. Not benchmarked by this project.")
    else:
        level = "tight"
        notes.append(f"{vram:g} GB of video memory is below what SDXL likes: it will run in low-memory mode, slowly.")
    if ram and ram < min_ram_gb:
        notes.append(f"{ram:g} GB of RAM is less than the {min_ram_gb:g} GB recommended: loading may swap.")
        if level == "comfortable":
            level = "tight"
    free = hw.get("disk_free_gb") or 0
    need = model_size_gb * 1.1
    if free and free < need:
        notes.append(f"Only {free:g} GB free on the model drive; about {need:.0f} GB is needed.")
        level = "not-recommended"
    return {"plan": plan, "level": level, "notes": notes}
