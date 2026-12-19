# PUPPYTRINITY runtime dependency inventory

This file is the source-of-truth inventory for the packaged launcher. The Windows ZIP is self-contained with respect to the launcher itself: users do **not** need to install Go, Python, pip, or uv manually.

## Automatically provisioned on first launch

| Component | Version / source | Purpose | Required |
|---|---|---|---|
| Windows | Windows x64 | Supported packaged target | Yes |
| uv | 0.13.10, downloaded by launcher | Installs the private Python runtime and Python packages | Yes |
| CPython | 3.12, installed privately by uv | Runs the local API server and application | Yes |
| FastAPI | 0.163.2 | Local HTTP API | Yes |
| Uvicorn | 0.54.0 | Hosts the local API server | Yes |
| HTTPX | 0.29.0 | Fetches remote image-board and model data | Yes |
| python-multipart | 0.0.34 | Multipart image uploads | Yes |
| Pillow | 11.3.0 | Image decoding and processing | Yes |
| pywebview | >=5.0 | Optional embedded-window backend on platforms that use it | Package included |
| Anthropic SDK | 2.14.0 | Optional API-key-backed natural-language tag interpretation | Package included |
| cryptography | >=44,<52 | AES-256-GCM for the encrypted key vault | Yes |
| argon2-cffi | >=23.1 | Argon2id passphrase hashing for the vault | Yes |

The launcher installs Python and the packages into the app's private `PUPPYTRINITY\\_internal` directory. It does not rely on a system Python installation or modify the user's global Python packages.

## Windows browser/runtime requirements

The current Windows startup path deliberately runs the local server and opens the user's **existing default browser**. It does not create a WebView2 window on Windows. Therefore:

- A working default browser is required (Edge, Chrome, Firefox, or another browser registered with Windows).
- Microsoft Edge WebView2 Runtime is **not currently a prerequisite** for the Windows build. Installing it would not fix a failure in the current browser-based Windows launch path.
- The pywebview Python package remains in the cross-platform requirements, but the Windows startup path does not invoke its embedded browser backend.
- Go is compiled into the launcher; end users do not need Go.
- The Windows launcher targets x86-64. The app folder must be writable and the first launch needs internet access to obtain Python and the Python wheels.

If a future Windows build switches to an embedded pywebview window, WebView2 Evergreen Runtime must become a declared prerequisite and the launcher must detect, install, and verify it before starting the UI. Do not silently assume it is present.

## Feature-specific dependencies (installed only when the feature is requested)

| Feature | Python packages / runtime | Additional downloads |
|---|---|---|
| GIF maker / animation | numpy 2.5.3, opencv-python-headless 5.1.0.95, onnxruntime 1.29.0, imageio-ffmpeg 0.8.2 | isnet-anime character mask model (~176 MB) |
| Animate uploaded pictures | Same GIF dependencies | WD ViT tagger model (~379 MB) and tag list (~1 MB) |
| Similar look | numpy, onnxruntime | Quantized CLIP ViT-B/32 ONNX model (~89 MB) |
| Match words to pictures | numpy, onnxruntime, tokenizers | Text half of CLIP ViT-B/32 (~65 MB, pinned revision + SHA-256) plus the Similar-look image model |
| Image generation (local) | PyTorch (CUDA or CPU), diffusers 0.43.0, transformers >=5.24.1, accelerate, safetensors (~3 GB) | Animagine XL 4.0 (6.94 GB, CreativeML Open RAIL++-M); optional IP-Adapter Plus SDXL pack (3.4 GB, Apache-2.0); see docs/GENERATION.md |
| Strict No-AI detector | CPU PyTorch, transformers 5.24.1 | haywoodsloan/ai-image-detector-deploy model (~780 MB) |
| Smart Agent | Bundled/downloaded llamafile runtime | Qwen3-4B-Instruct GGUF (~2.5 GB); Vulkan backend library on supported Windows systems (~54 MB), with CPU fallback |

These optional components must remain optional: basic search, favourites, settings, and the normal browser UI should work without downloading the large feature models.

## Verification policy

The launcher must not treat a file existing on disk as proof that a dependency works. It verifies the private Python version and imports the required application modules, including the API routers, on every launch. If the environment is incomplete or damaged, it reinstalls the required package set and verifies it again before launching. A failed second verification is a startup error with details in `PUPPYTRINITY\\launcher.log`.

Optional model downloads are separately checksum-verified by their feature installers.
