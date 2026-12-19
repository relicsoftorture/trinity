# Keys vault and profile folder

## What is protected

API keys, passwords, tokens and user IDs listed in `puppytrinity/credentials.py` (an explicit list, not a
guess from field names) are stored in **`vault.json`**, encrypted with **AES-256-GCM**. The key is derived
from your passphrase with **Argon2id** (time 3, 64 MiB, 4 lanes; scrypt only if Argon2 is unavailable).
Usernames/handles (Danbooru login, e621 username, Bluesky handle, Pixiv user) are not secret and are shown in
Settings. Secrets are never returned by the API (the UI sees only "saved"), never written to
`localStorage`, never logged (known secret values are also scrubbed from error text), never committed.

Your passphrase is never stored next to the vault. **On Windows**, "unlock automatically on this PC" stores
only the *derived key*, wrapped by Windows DPAPI for your account, in your per-user folder. It is a
convenience; it is not what a backup relies on.

## Set it up

Settings → **Keys vault** → choose a passphrase (10+ characters) → **Encrypt my keys**. Existing keys in
`%APPDATA%\PUPPYTRINITY\settings.json` are encrypted first, the vault and its backups are read back and
checked, and only then are the plain-text copies removed. If anything fails, settings.json is left as it was.

## Backups (so a Windows reinstall doesn't lose your keys)

- A second encrypted copy is kept automatically in `<profile>\vault-backup\`, rewritten after every change
  (written to a temporary file, flushed, then renamed, with the previous copy kept as `.bak`).
- Settings → **Also keep a backup copy in this folder** adds another location: a USB stick, `D:\TrinityBackup`,
  or a synced folder. Do this: a copy on the same drive as Windows does not survive a reformat.
- **Download a backup file** saves a copy through the browser.
- On start-up the newest readable copy wins and a damaged live file is repaired from a backup.

## After reinstalling Windows

1. Install/unzip Trinity again and start it.
2. Plug in the drive that holds your backup (or your external profile folder).
3. Settings → Keys vault → **Restore from a backup**: choose `vault-backup.json` (or your downloaded file),
   type its passphrase, press **Test backup** (opens it without installing anything), then **Restore**.
   If you kept the whole profile on another drive, instead use **Keep my profile on another drive** (or start
   the launcher with `PUPPYTRINITY.exe -profile D:\TrinityProfile`) and unlock with your passphrase.

## Profile on another drive

Settings → **Keep my profile on another drive**, or `PUPPYTRINITY.exe -profile D:\TrinityProfile`. Settings,
favourites, follows and the vault live there. If that drive is missing when Trinity starts it shows a warning and
runs on a clearly marked temporary profile: it **never silently creates a new empty profile** in its place.
Setting the environment variable `PUPPYTRINITY_PROFILE` overrides both.

## What cannot be recovered

**No application can recover your keys if every copy of the vault and its backups is destroyed, or if you
forget the passphrase.** There is no reset and no back door. Keep the passphrase in a password manager or
written down somewhere safe, and keep at least one backup on a different drive. Keys can always be created
again at each provider; that is the fallback.

## Tested / not tested

Tested (offline): encryption/decryption, wrong passphrase, tampering, interrupted writes, newest-copy
selection, backup restore on a clean profile, migration from plain text without loss, missing vault,
redaction of secrets in settings/responses/errors, the HTTP layer. **Not tested:** Windows DPAPI (this was
built on Linux; the code path is there and falls back to passphrase-only), and behaviour with a real
unplugged USB drive on Windows.
