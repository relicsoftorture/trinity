# Image generation

The **Generate** tab: text-to-image, image-to-image, redraw from a picture (image-to-image), reference pictures, negative
prompts, sizes, seeds, several pictures at once, progress and Cancel, a library of everything you made (each
picture saved with its prompt, model, seed, steps, size and reference ids), and Vary / Edit / Reference / Reuse
on any result. All generation routes are local-only (not reachable from the phone/LAN mode).

## Where it runs

| Provider | Needs | Good for |
|---|---|---|
| **This PC: Animagine XL 4.0** (default) | NVIDIA GPU, about 7 GB download | Anime, tag prompts, img2img, references (optional pack), adult drawn content for adults |
| **Alibaba Model Studio (Qwen-Image)** | API key + region + model ids | No GPU/disk needed; natural-language prompts; instruction editing with multiple pictures |

The local Qwen-Image 2.1 / "uncensored" LoRA from the original brief was **not implemented**, as instructed:
the target PC (RTX 3060 Ti, 8 GB) can't run it comfortably and Trinity does not label any model "uncensored".

## Local model (exact files)

- **Animagine XL 4.0**, repo `cagliostrolab/animagine-xl-4.0`, revision
  `2b7c1b397761bf5bd3cc42e5b39ec99314a75a96`, licence **CreativeML Open RAIL++-M**, 6.94 GB (decimal; 6.46 GiB) in
  diffusers format: UNet 5,135,149,760 B, text encoders 246,144,152 B and 1,389,382,176 B, VAE 167,335,342 B plus
  configs/tokenizers. Every file's size and SHA-256 is pinned in `puppytrinity/generate/models.py` (the big
  files' hashes are Hugging Face's LFS hashes; the small ones were computed from the pinned revision).
- Optional **IP-Adapter Plus (SDXL, ViT-H)** reference pack, repo `h94/IP-Adapter`, revision
  `018e402774aeeddd60609b4ecdb7e298259dc729`, **Apache-2.0**, 3.4 GB (adapter 847,517,512 B + image encoder
  2,528,373,448 B). Experimental: see "Verified" below.
- Libraries (installed on demand into the private Python, separate from the basic install): PyTorch
  (CUDA build when an NVIDIA GPU is found, otherwise CPU), diffusers 0.43.0, transformers ≥ 5.24.1, accelerate,
  safetensors (about 3 GB).
- Nothing downloads on first launch or without a confirmation that shows the size, the target folder and the
  free space. Downloads **resume**, are hashed while they arrive, and a file is moved into place only if its size and
  SHA-256 match; redirects off Hugging Face are refused.

## Hardware (rules of thumb, not benchmarks)

| Video memory | Mode | Note |
|---|---|---|
| ≥ 15 GB | everything on the GPU | fastest |
| 7 – 15 GB (an 8 GB RTX 3060 Ti) | fp16, model offloading + VAE tiling | fits 8 GB; slower than a 16 GB card |
| 3.5 – 7 GB | sequential offloading | slow |
| none / CPU | CPU | minutes per picture; not recommended, use the hosted provider |

12 GB+ system RAM recommended; about 8 GB of disk for the model, 3 GB more for libraries.
**This project has not measured generation speed on any GPU.**

## Prompts

Animagine wants tag prompts. Trinity builds them the way the model card describes: count tag, then the
character, then your tags, then the quality tags (`masterpiece, high score, great score, absurdres`), plus the
card's standard negative prompt. Sizes are the model's trained set (1024², 1152×896, 1216×832, 1344×768,
1536×640 and the portrait versions). CLIP reads only 77 tokens: a longer prompt triggers a warning on the result.

## Mimi (Typh)

The preset inserts the verified tag `mimi (typh)`; it invents **no** appearance, age or personality. Animagine's
training data may not know her well; the dependable way to keep her look is **reference pictures you choose**
(search result → "Use as a reference in Generate", or upload), saved per character with "Save as this
character's references" and re-used with "Also use my saved reference pictures". Local references need the
IP-Adapter pack; hosted references are sent only after you confirm a dialog listing how many pictures go to the provider.

## Safety rules (enforced server-side, whatever the UI says)

- Sexual content involving minors: refused in every mode and provider.
- Adult-only prompts need the explicit "18+" confirmation, run **only on the local model**, and refuse
  real people / photos / cosplay / deepfakes. Minor terms are always added to the negative prompt.
- Adult content of a preset character whose adulthood isn't established is refused. Mimi's age is not
  assumed: the preset is `adult_verified=False`.
- Adult generation can't start from an uploaded or linked picture (it could be a real person); pictures from a
  filtered search result or generated here are allowed.
- Hosted providers: their moderation is respected and never bypassed. A rejection is shown as received and
  not retried with different wording. Hosted results are downloaded to your library immediately.
- Limits: this is keyword and origin screening. It cannot recognise a real person by name in free text or judge
  a character's age from a picture.

## Hosted: Alibaba Model Studio

Settings → Image generation: API key (stored in the vault), region (Singapore / US / Beijing: the key must belong
to the same region) and **model ids** (defaults `qwen-image-plus` for text-to-image and `qwen-image-edit` for
editing; copy the exact ids from your console, names and prices change). Qwen 3 / other ids can be typed in
the same way. Trinity never claims a hosted model uses a LoRA.
**Unverified:** the request/response shape was written from Alibaba's documentation without being able to
reach it; try it with a small request first.

## Verified here vs not

Verified (tests, CPU): hardware parsing and device plan, the pinned manifest, resumable/checksummed downloads
against a fake server (resume, tampered file, bad redirect, cancel), the safety rules, prompt building, the
library and reference store, and the **real diffusers pipeline** with a tiny random SDXL model: text-to-image,
image-to-image/edit, seeds (same seed → identical picture), several pictures, cancel, progress, token warning,
errors, and the whole path through the HTTP API and the browser UI.
**Not verified:** the real 7 GB Animagine checkpoint, GPU/offloading on an 8 GB card, speed, the IP-Adapter
weights, the CUDA PyTorch install on Windows, and the Alibaba API.


## Redraw vs. real editing, Reuse and Vary

- **Redraw from a picture** (local, image-to-image): the model repaints the *whole* picture using yours as a
  rough start and your prompt as the guide. "How much to change" low keeps the layout, high ignores it. It
  **cannot** do "change only her hair". The local provider no longer offers an "edit" mode (older saved pictures
  that say "edit" are repeated as a redraw, with a note).
- **Edit by instruction** (hosted only, Qwen-Image-Edit through Model Studio; unverified against the live API): a
  model that is meant to change what you describe and keep the rest. The picture and prompt are uploaded after you confirm.
- **Reuse** puts the original provider, mode, prompt, *your own* negative prompt (stored separately from the model's
  defaults in `user_negative`), size, steps, CFG, seed, strength, character, reference pictures, start picture and
  reference strength back in the form, and pins the hosted model id it used. **Vary** does the same and runs it
  with a new random seed (one picture), recording the original as its parent. Anything that can't be restored
  (a deleted reference, a provider you removed, a size the provider no longer offers, a different local model) is
  listed next to the Generate button; nothing is silently replaced. Adult mode is never restored silently:
  Reuse unticks it, Vary asks you to confirm again.
- Pictures saved before `user_negative` existed restore everything except the negative box (with a note).

## Third provider: your own ComfyUI (optional)

"Qwen-Image 2.1 + Omni LoRA (your ComfyUI)" is separate from Animagine (built in) and hosted Qwen (Alibaba). It runs on
this PC through a ComfyUI you install, supports text-to-image and instruction editing, and only talks to a ComfyUI on
this PC. It is **not** shown to work on an 8 GB card and has not been run with the real model files; see
[COMFYUI-QWEN.md](COMFYUI-QWEN.md) for the files, memory estimates and exactly what was and wasn't checked.
