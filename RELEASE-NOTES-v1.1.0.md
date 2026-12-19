Pre-release built from branch `feature/trinity-upgrade` (not merged to `main`), commit 8501206.

## What's in it
Encrypted credential vault, Mimi (Typh) preset, multi-signal ranking, new sources (Openverse, Brave, Mastodon, Lemmy, Flickr and more), Generate tab (local Animagine XL 4.0, hosted Alibaba Qwen-Image, and an optional local ComfyUI provider for Qwen-Image 2.1 + Omni LoRA), tags, safe profile migration/backups, evaluation tools. Full details: README and docs/.

## Tested
- 491 automated tests pass (Linux, CPU); GitHub CI "Tests" passes on this commit's parent.
- Workflows for the ComfyUI provider were accepted by a real ComfyUI 0.49.0 validator (with empty placeholder models).

## NOT verified
- `PUPPYTRINITY.exe` was cross-compiled on Linux and has never been run on Windows (DPAPI unlock untested).
- No picture has been made on a real GPU; Qwen-Image 2.1 + Omni LoRA has not run on real weights and is not shown to fit in 8 GB VRAM. Animagine on an 8 GB card is also untested on real weights.
- Live sources (Openverse, Brave, Mastodon, etc.) and Alibaba hosted generation were not reachable from the build environment.
- Ranking and detector evaluations have never been run on real data.

## SHA-256
```
faef85b7d790475b8f359b62a7c90fe1502c22ef44f5cedc5a75d286fb1b4002  PUPPYTRINITY.exe
2e222acf2e1f54e1e3e536cc784961a103aab03c960f38ca19a39e4c6f0be3d3  puppytrinity-launcher (Linux)
```
