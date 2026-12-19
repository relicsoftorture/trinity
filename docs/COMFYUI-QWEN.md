# Qwen-Image 2.1 + "Uncensored Omni" LoRA through your own ComfyUI (optional)

**Status: built and tested against a fake ComfyUI and checked against a real ComfyUI's workflow validator. It has
NOT produced a picture on a GPU, NOT been run in 8 GB of video memory, and NOT been tried with the LoRA on a
quantized base.** Read "What was and wasn't verified" before relying on it.

This is a separate, optional provider ("Qwen-Image 2.1 + Omni LoRA (your ComfyUI)"). It does not replace
**Animagine XL 4.0** (the built-in model that runs on an 8 GB card) or **Alibaba Model Studio Qwen-Image**
(hosted). All three are listed side by side in the Generate tab and keep their own labels.

## What it is

Trinity doesn't download, bundle or start any of this. You install ComfyUI and the model files; Trinity builds a
ComfyUI workflow from your prompt, queues it at `http://127.0.0.1:<port>`, waits, fetches the picture and saves it
in your library like any other provider. Only a ComfyUI on **this PC** is accepted (`127.x`, `::1`, `localhost`);
anything else is refused, so the setting can't be used to make Trinity talk to other machines. Pictures and prompts
never leave your PC.

## Which files (all from Hugging Face; sizes from the repositories' file lists)

| Purpose | Repo / file | Size |
|---|---|---|
| Diffusion model, int8 (smaller) | `Comfy-Org/Qwen-Image-2.1` · `diffusion_models/qwen_image_2.1_int8_convrot.safetensors` | 7.26 GB |
| Diffusion model, bf16 (full) | same repo · `diffusion_models/qwen_image_2.1_bf16.safetensors` | 14.23 GB |
| Text encoder (Qwen3-VL 8B), w4a8 | same repo · `text_encoders/qwen3vl_8b_w4a8.safetensors` | 6.31 GB |
| Text encoder, int8 / bf16 | same repo · `…_int8_convrot` / `…_bf16` | 9.35 / 17.53 GB |
| VAE | same repo · `vae/qwen_image_2.1_vae_bf16.safetensors` | 0.68 GB |
| Omni LoRA v0.1 (step 32,000) | `chatrlabs/Qwen-Image-2.1-Uncensored-Omni-LoRA-v0.1` · `chatrlabs-omni-lora-v0.1-bf16.safetensors` | 0.67 GB |
| Optional 8-step Turbo LoRA | same repo · `chatrlabs-omni-turbo-8step-fp32.safetensors` | 0.67 GB |

Put them in ComfyUI's `models/diffusion_models`, `models/text_encoders`, `models/vae` and `models/loras`. Then type
the exact file names into **Settings → Image generation**. Trinity checks that ComfyUI lists each file and tells
you what is missing.

**Merged builds are a different thing.** `chatrlabs/Qwen-Image-2.1-Uncensored-Omni-Quantized` holds checkpoints
with the Omni weights already merged in (a later training step, 90,000, than the adapter's 32,000). Use one of
those *instead of* a base + LoRA: choose it as the diffusion model and leave the LoRA field empty. Do **not** stack
the LoRA on a merged build. The GGUF files there need the ComfyUI-GGUF custom node and the "GGUF" loader choice; whether that node supports
Qwen-Image 2.1's architecture was **not** checked.

## How the settings map to the workflow

`UNETLoader` (or `UnetLoaderGGUF`) → `LoraLoaderModelOnly` (Omni, your strength) → optional `LoraLoaderModelOnly`
(Turbo, strength 1) → `QwenImage21Cache`; `CLIPLoader` (type `qwen_image`); `VAELoader`; `TextEncodeQwenImage21`
(prompt, negative, `images.image_1…`); `EmptyLatentImage` (or the encoder's own latent for edits); `KSampler`
(euler / simple); `VAEDecode`; `PreviewImage`. Defaults follow the LoRA's model card: **35 steps, CFG 5.0, negative
prompt a single space** (an empty negative silently turns true-CFG off); with the Turbo LoRA set: **8 steps, CFG 1.0**.
Sizes are about one megapixel and multiples of 16. "Edit by instruction" sends up to 3 pictures (your start picture plus
references) to the encoder.

## Memory (an estimate from file sizes, not a measurement)

| Setup | Weights to hold | Realistic note |
|---|---|---|
| int8 diffusion + w4a8 text encoder + VAE + LoRA | ≈ 7.3 + 6.3 + 0.7 + 0.7 ≈ **15 GB** | ComfyUI has to offload most of it from an 8 GB card to system RAM; you need roughly 16 GB+ RAM (32 GB is safer). Slow. |
| bf16 diffusion + bf16 text encoder | ≈ 14.2 + 17.5 ≈ **32 GB** | Not realistic on 8 GB VRAM. |
| 24 GB-class card | fits int8 + w4a8 | Expected to work; untested here. |

Your RTX 3060 Ti (8 GB) is below what this model is built for. It *may* run through ComfyUI's automatic offloading, slowly,
or it may run out of memory: that is untested. If it doesn't, **Animagine (built in) or hosted Qwen are the options that are
known to fit / not need your PC**.

## What was and wasn't verified

Verified (this environment: Linux, CPU only, no GPU):
- The LoRA's header: all 224 targeted layers (32 blocks × 7 projections) exist in the base transformer with the same
  names and shapes; the 8-step Turbo LoRA matches the same layers. (Header read only.)
- ComfyUI's own source (QwenImage21, its LoRA key mapping) is consistent with loading this LoRA through the core
  `LoraLoaderModelOnly` node. (Source read, not executed.)
- The workflows Trinity produces (text-to-image, turbo chain, merged build, edit with 1–3 pictures) are **accepted by a real
  ComfyUI 0.49.0's `/prompt` validator** when given correctly-named empty placeholder model files; wrong input names, missing
  nodes and missing model files are rejected, and Trinity's status check and error translation were run against that server
  (it stops at loading the empty placeholder weights, as expected).
- The HTTP client logic (queue, poll, fetch, upload, cancel, error translation, size and file-name limits, loopback-only) against a
  fake server, plus the safety rules (adult confirmation, Mimi never adult-generated, minors refused) for this provider.

**Not verified:** generating any picture with the real weights; the LoRA loading onto the int8 base (it was trained
on the full-precision model; quantized bases may need different handling); the Turbo recipe (fused/unfused LoRA
details); GGUF loading; behaviour and speed on 8 GB VRAM; Windows; edit quality; and how it behaves under ComfyUI versions other than 0.49.

## Licences and responsibility

The model and LoRA are under the **Qwen Research License** (check it yourself before any use beyond personal research).
The LoRA is described by its author as uncensored. Trinity still applies its own checks before sending a prompt to
ComfyUI: no sexual content involving minors, no real people, adult mode needs explicit confirmation, and Mimi (Typh) is
never generated as adult-only. It cannot see what your ComfyUI does with other workflows.

## Set-up in short

1. Install ComfyUI (recent enough to have `TextEncodeQwenImage21`; Trinity says if it is too old) and start it.
2. Download the files above into its model folders.
3. Settings → Image generation: enter the file names; leave the address at `http://127.0.0.1:8188` unless you changed ComfyUI's port.
4. Generate tab → choose "Qwen-Image 2.1 + Omni LoRA (your ComfyUI)". The first picture also loads the models, which can take minutes.
