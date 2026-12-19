"""Pinned local models and a resumable, checksum-verified downloader.

Every file is pinned to an exact Hugging Face revision with its size and SHA-256, so a changed or
corrupted file is rejected rather than loaded. Nothing downloads until the user confirms it.
The manifest values were read from the Hugging Face API (LFS oids for the big files) and, for the
small config/tokenizer files that have no LFS record, computed from the pinned revision.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlparse

import httpx


@dataclass(frozen=True)
class FileSpec:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelSpec:
    key: str
    label: str
    repo: str
    revision: str
    license: str
    license_url: str
    files: tuple[FileSpec, ...]
    purpose: str
    notes: str = ""

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)

    def url(self, f: FileSpec) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{f.path}"

    def public(self) -> dict:
        return {"key": self.key, "label": self.label, "repo": self.repo, "revision": self.revision,
                "license": self.license, "license_url": self.license_url, "size_bytes": self.size,
                "size_gb": round(self.size / 1e9, 2), "size_gib": round(self.size / 1024 ** 3, 2), "files": len(self.files),
                "purpose": self.purpose, "notes": self.notes}


F = FileSpec
ANIMAGINE = ModelSpec(
    key="animagine-xl-4", label="Animagine XL 4.0", repo="cagliostrolab/animagine-xl-4.0",
    revision="2b7c1b397761bf5bd3cc42e5b39ec99314a75a96",
    license="CreativeML Open RAIL++-M", license_url="https://huggingface.co/spaces/CompVis/stable-diffusion-license",
    purpose="Anime text-to-image and image-to-image (SDXL, tag prompts, fp16)",
    notes="Runs in about 8 GB of video memory using model offloading. Its training data may not know every "
          "character: for Mimi (Typh) reference pictures help more than the tag alone.",
    files=(
        F("model_index.json", 671, "38099bdb63000c6ef48d1d0d86f3f439faad88ca3e21ad549a246ecc4bee4867"),
        F("scheduler/scheduler_config.json", 613, "b48856048bbe9165658ed5830ecb9199049b3546b116d5da4df3d0d0ca864279"),
        F("text_encoder/config.json", 560, "6081c0e7e9c02c78e8d932f34ef4f118c009a4321b6d708b06fb0f766dce0eca"),
        F("text_encoder/model.safetensors", 246144152, "73528dedc471ea62c5d24bab6621e2ef6890aa136ca080c53f2d205c39ab18df"),
        F("text_encoder_2/config.json", 570, "786ac791f8ae2168eca583978d89e97b704579e4873a2ca36e2d8b5af561f625"),
        F("text_encoder_2/model.safetensors", 1389382176, "1669a15b906d7a8cc7e919fa44769750e612fe580e3d8ceed60acbc212aea1ca"),
        F("tokenizer/merges.txt", 524619, "9fd691f7c8039210e0fced15865466c65820d09b63988b0174bfe25de299051a"),
        F("tokenizer/special_tokens_map.json", 472, "c4864a9376a8401918425bed71fc14fc0e81f9b59ec45c1cf96cccb2df508eac"),
        F("tokenizer/tokenizer_config.json", 704, "7eb36a76a02551ce8583dbee08d062e672997a5fe1db82ebc642d88c7e79cc96"),
        F("tokenizer/vocab.json", 1059962, "e089ad92ba36837a0d31433e555c8f45fe601ab5c221d4f607ded32d9f7a4349"),
        F("tokenizer_2/merges.txt", 524619, "9fd691f7c8039210e0fced15865466c65820d09b63988b0174bfe25de299051a"),
        F("tokenizer_2/special_tokens_map.json", 460, "f118ab3a983206e4f32583448de6bd6aae4ee21869135cef1f5848a753cdaab6"),
        F("tokenizer_2/tokenizer_config.json", 855, "516314ccab66918d7cb647480ac27abd3520d14e1e5825aac99f50c851c16071"),
        F("tokenizer_2/vocab.json", 1059962, "e089ad92ba36837a0d31433e555c8f45fe601ab5c221d4f607ded32d9f7a4349"),
        F("unet/config.json", 1772, "bc592d0b27ebb7eae3891d714a63b4866e25d18a9086197a0be0db7b2b095ebf"),
        F("unet/diffusion_pytorch_model.safetensors", 5135149760, "3e16857a3a195315e01b47d8b76b7e932856cc71e9b5812c03f891de98551743"),
        F("vae/config.json", 782, "c766e609678a4d4de02cd678277a955ba1e5fa1a85b429312e6023aea06ffc11"),
        F("vae/diffusion_pytorch_model.safetensors", 167335342, "6353737672c94b96174cb590f711eac6edf2fcce5b6e91aa9d73c5adc589ee48"),
    ))

IP_ADAPTER = ModelSpec(
    key="ip-adapter-plus-sdxl", label="IP-Adapter Plus (SDXL, ViT-H) reference pack", repo="h94/IP-Adapter",
    revision="018e402774aeeddd60609b4ecdb7e298259dc729",
    license="Apache-2.0", license_url="https://huggingface.co/h94/IP-Adapter",
    purpose="Lets reference pictures guide the character's look in local generation",
    notes="Optional, ~3.4 GB more. Experimental here: the code path is covered by tests only up to loading, "
          "not run against the real weights on a GPU.",
    files=(
        F("models/image_encoder/config.json", 560, "625d37b31afbf2f0792a87846b3654ee23f20568409e35b78a1f795b04e1a7a1"),
        F("models/image_encoder/model.safetensors", 2528373448, "6ca9667da1ca9e0b0f75e46bb030f7e011f44f86cbfb8d5a36590fcd7507b030"),
        F("sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors", 847517512, "3f5062b8400c94b7159665b21ba5c62acdcd7682262743d7f2aefedef00e6581"),
    ))

MODELS = {m.key: m for m in (ANIMAGINE, IP_ADAPTER)}
MARK = ".verified.json"


class Cancelled(Exception):
    pass


class DownloadError(Exception):
    pass


class ChecksumError(DownloadError):
    pass


def host_ok(url: str) -> bool:
    p = urlparse(url)
    h = (p.hostname or "").lower()
    return p.scheme == "https" and (h == "huggingface.co" or h.endswith(".huggingface.co") or h == "hf.co"
                                    or h.endswith(".hf.co"))


def folder(root: Path, spec: ModelSpec) -> Path:
    return Path(root) / spec.key


def _marks(d: Path) -> dict:
    try:
        return json.loads((d / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _remember(d: Path, spec: ModelSpec, f: FileSpec) -> None:
    m = _marks(d)
    st = (d / f.path).stat()
    m[f.path] = {"size": st.st_size, "mtime": st.st_mtime_ns, "sha256": f.sha256, "revision": spec.revision}
    tmp = d / (MARK + ".tmp")
    tmp.write_text(json.dumps(m), encoding="utf-8")
    os.replace(tmp, d / MARK)


def file_ok(d: Path, spec: ModelSpec, f: FileSpec) -> bool:
    """Cheap check: right size and recorded as verified for this exact file state."""
    p = d / f.path
    try:
        st = p.stat()
    except OSError:
        return False
    m = _marks(d).get(f.path)
    return bool(m and st.st_size == f.size and m.get("size") == st.st_size and m.get("mtime") == st.st_mtime_ns
                and m.get("sha256") == f.sha256 and m.get("revision") == spec.revision)


def installed(root: Path, spec: ModelSpec) -> bool:
    d = folder(root, spec)
    return all(file_ok(d, spec, f) for f in spec.files)


def status(root: Path, spec: ModelSpec) -> dict:
    d = folder(root, spec)
    done = 0
    for f in spec.files:
        if file_ok(d, spec, f):
            done += f.size
        else:
            part = d / (f.path + ".part")
            if part.exists():
                done += min(part.stat().st_size, f.size)
    return {"installed": installed(root, spec), "downloaded_bytes": done, "size_bytes": spec.size,
            "partial": 0 < done < spec.size}


def verify(root: Path, spec: ModelSpec, cancel: Callable[[], bool] | None = None) -> list[str]:
    """Re-hash every file; returns the paths that are missing or wrong."""
    d = folder(root, spec)
    bad = []
    for f in spec.files:
        p = d / f.path
        if not p.exists() or p.stat().st_size != f.size:
            bad.append(f.path)
            continue
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(4 << 20), b""):
                if cancel and cancel():
                    raise Cancelled()
                h.update(chunk)
        if h.hexdigest() != f.sha256:
            bad.append(f.path)
    return bad


def _open(client: httpx.Client, url: str, headers: dict):
    """GET following redirects only to Hugging Face hosts."""
    for _ in range(6):
        if not host_ok(url):
            raise DownloadError("The download was redirected somewhere that isn't Hugging Face; stopped.")
        r = client.send(client.build_request("GET", url, headers=headers), stream=True, follow_redirects=False)
        if r.is_redirect and r.headers.get("location"):
            r.close()
            url = urljoin(url, r.headers["location"])
            continue
        return r
    raise DownloadError("Too many redirects.")


def download(spec: ModelSpec, root: Path, progress: Callable[[dict], None] | None = None,
             cancel: Callable[[], bool] | None = None, client: httpx.Client | None = None) -> Path:
    """Fetch (or resume) every file of `spec` into root/<key>. Each file is hashed as it arrives and
    only renamed into place if size and SHA-256 match. Interrupted downloads keep their .part file
    and continue from where they stopped."""
    d = folder(root, spec)
    d.mkdir(parents=True, exist_ok=True)
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(30, read=60), headers={"User-Agent": "Trinity"})
    total = spec.size
    base = sum(f.size for f in spec.files if file_ok(d, spec, f))
    t0, got0 = time.time(), base
    try:
        for f in spec.files:
            if file_ok(d, spec, f):
                continue
            dest = d / f.path
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(dest.name + ".part")
            h = hashlib.sha256()
            have = 0
            if part.exists():
                have = part.stat().st_size
                if have > f.size:
                    part.unlink()
                    have = 0
                else:
                    with open(part, "rb") as fh:
                        for chunk in iter(lambda: fh.read(4 << 20), b""):
                            h.update(chunk)
            if have < f.size:
                headers = {"Range": f"bytes={have}-"} if have else {}
                r = _open(client, spec.url(f), headers)
                try:
                    if r.status_code == 416:
                        part.unlink(missing_ok=True)
                        raise DownloadError("The server rejected the resume point; try again.")
                    if r.status_code not in (200, 206):
                        raise DownloadError(f"Download failed: HTTP {r.status_code} for {f.path}.")
                    if r.status_code == 200 and have:        # server ignored the range: start over
                        have, h = 0, hashlib.sha256()
                        part.unlink(missing_ok=True)
                    with open(part, "ab" if have else "wb") as out:
                        for chunk in r.iter_bytes(1 << 20):
                            if cancel and cancel():
                                raise Cancelled()
                            out.write(chunk)
                            h.update(chunk)
                            have += len(chunk)
                            if have > f.size:
                                raise ChecksumError(f"{f.path} is larger than expected; discarded.")
                            if progress:
                                done = base + have
                                el = max(time.time() - t0, 1e-3)
                                progress({"file": f.path, "done": done, "total": total,
                                          "speed": (done - got0) / el})
                        out.flush()
                        os.fsync(out.fileno())
                finally:
                    r.close()
            if have != f.size or h.hexdigest() != f.sha256:
                part.unlink(missing_ok=True)
                raise ChecksumError(f"{f.path} did not match its expected checksum; the partial file was removed. "
                                    "Try again; if it keeps failing the file may have changed upstream.")
            os.replace(part, dest)
            _remember(d, spec, f)
            base += f.size
        return d
    finally:
        if own:
            client.close()
