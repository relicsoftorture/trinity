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

### Two different ways in (don't confuse them)

| | Windows (DPAPI) unlock | Passphrase recovery |
|---|---|---|
| What it is | A key wrapped for *this Windows account on this install*, stored in `%APPDATA%\PUPPYTRINITY` | The passphrase you chose; it derives the key from the vault file itself |
| Works after a Windows reinstall, a new account or another PC | **No.** The wrapped key can't be opened there (tested with a simulated different install; real DPAPI is untested here) | **Yes**, with any intact copy of the vault or a backup |
| Works if the vault/backup files are copied elsewhere | No | Yes |
| Needed for backups | No | **Yes. This is the only thing a backup relies on.** |

So: after a reinstall Trinity will ask for the passphrase once, then re-arms Windows unlock for the new
install. If you forget the passphrase, Windows unlock on the *old* install is the only thing that still works,
and only until that install is gone, so don't rely on it.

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
4. Restoring needs a usable profile folder. If your configured profile drive isn't there, Trinity says so and
   refuses to restore into the temporary profile; plug the drive in (or choose another location) and restart.

Restoring into a completely new, empty profile (no `settings.json`, no vault, no Windows key) is covered by an
automated test (`tests/test_profile_safety.py`), including a backup that lives on a different drive from the
profile. A backup folder you set is remembered in `settings.json`, which is *inside the profile*: after a
reinstall that setting is gone, so choose the backup file by its path (or re-add the folder after restoring).

## Profile on another drive

Settings → **Keep my profile on another drive**, or `PUPPYTRINITY.exe -profile D:\TrinityProfile`. Settings,
favourites, follows, the vault, **Generate's pictures (`generated\`), reference pictures (`generate_refs\`) and
the saved reference sets per character such as Mimi (`generate_state.json`)** live there.

Moving copies all of that, **never overwrites a file that is already in the new folder** (a different file with
the same name is kept and listed as a conflict; `generate_state.json` gets the missing character sets added),
reads every copied file back and compares SHA-256, and checks each saved reference set still points at pictures
that exist. If any file fails the check the move is cancelled and the old profile stays in use. The old folder is
left untouched. If you set a custom *generated pictures folder* in Settings it is outside the profile and is not moved.

`PUPPYTRINITY_PROFILE` overrides both. If the folder it names (or the one you chose) **doesn't exist, isn't a
folder, can't be read/written, or is on a read-only drive**, Trinity shows an "unavailable profile" warning and
runs on a clearly marked temporary profile: it **never creates** the missing folder or an empty replacement
profile. Plug the drive back in and restart; everything is where you left it.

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
