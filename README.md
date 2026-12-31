# TeleBotDrive

<p align="center">
  <img src="docs/Teledrive.jpeg" alt="TeleDrive logo" width="320">
</p>

**A cross-platform virtual drive backed by a Telegram Bot.** Store files as
messages in your own private Telegram channel and mount the whole thing as a
native drive letter / folder on **Windows and Linux** — or manage everything
straight from the bot with slash commands. Bot API only: **no MTProto, no
Telegram user account, no phone number** — just a bot token.

Inspired by [Tele2Drive](https://github.com/dimzfrantic/Tele2Drive), but it
works with a plain **Telegram bot** directly.

```
┌─────────────┐   WebDAV (127.0.0.1:8764)   ┌──────────────────────┐
│ Windows      │ ──────────────────────────▶ │  TeleBotDrive        │
│ T: drive     │ ◀────────────────────────── │  ┌────────────────┐  │      ┌─────────────────┐
└─────────────┘   net use / rclone+WinFsp   │  │ SQLite index   │  │ Bot  │  private       │
┌─────────────┐   WebDAV                     │  │ (paths ↔       │◀─┼─────▶│  Telegram       │
│ Linux        │ ──────────────────────────▶ │  │  message_id /  │  │ API  │  channel        │
│ ~/TeleBotDrive│ ◀────────────────────────── │  │  file_id)      │  │      │  (bot = admin)  │
└─────────────┘   davfs2 / rclone+FUSE       │  └────────────────┘  │      └─────────────────┘
┌─────────────┐                              │  chunking · AES-256  │
│ Telegram bot │ ──────────────────────────▶ │  mirror (pinned msg) │
│ /ls /get ... │ ◀────────────────────────── │                      │
└─────────────┘        long polling          └──────────────────────┘
```

---

## Table of contents

1. [Features](#features)
2. [How it works](#how-it-works)
3. [Requirements](#requirements)
4. [Quick start](#quick-start)
5. [Create the bot (@BotFather)](#create-the-bot-botfather)
6. [Create & bind the private channel](#create--bind-the-private-channel)
7. [Mounting on Windows](#mounting-on-windows)
8. [Mounting on Linux](#mounting-on-linux)
9. [Bot command reference](#bot-command-reference)
10. [Chunking: files larger than 50 MB](#chunking-files-larger-than-50-mb)
11. [Client-side encryption (AES-256)](#client-side-encryption-aes-256)
12. [Index mirror, recovery & multi-machine sync](#index-mirror-recovery--multi-machine-sync)
13. [CLI reference](#cli-reference)
14. [Configuration reference](#configuration-reference)
15. [Running a local Bot API server](#running-a-local-bot-api-server)
16. [Tests](#tests)
17. [Troubleshooting](#troubleshooting)
18. [Limitations](#limitations)

---

## Features

- **Telegram as the storage backend** — every file becomes a document
  message in a private channel only you and the bot can see.
- **Mountable as a native drive** — built-in WebDAV server on
  `127.0.0.1` with a persisted session token; mount with rclone
  (+WinFsp/FUSE — recommended) or `net use`/davfs2 everywhere. One-command
  quick-start scripts for Windows and Linux; the server mounts the drive
  even when Telegram is unreachable (VPN down) and reconnects later.
- **Full file operations** — upload, download, list, rename, delete, move,
  copy, create/delete folders; streaming downloads (parts are reassembled
  on the fly, not buffered to disk).
- **Transparent chunking** — files larger than the Bot API limits are split
  into `<name>.tbdpart0000 …` messages and reassembled on download.
- **Durable index** — SQLite maps virtual paths to `message_id` / `file_id`;
  the index survives restarts and is mirrored to a **pinned message** in the
  channel for recovery and multi-machine sync.
- **Direct bot commands** — `/start /bind /ls /upload /get /mkdir /rm /mv
  /cp /info /stats` (plus `/sync`, `/token`, `/unbind`, `/help`).
- **Optional AES-256-GCM client-side encryption** — off by default, per-part
  encryption with scrypt-derived keys.
- **Local Bot API server support** — flip two env vars to unlock 2 GB parts.
- **Logging to `debug.log`**, token-scrubbed; `telebotdrive doctor`
  diagnoses python/deps/env/proxy/telegram/mounts in one shot.
- **Proxy-friendly** — `TELEBOTDRIVE_PROXY` for networks where Telegram is
  only reachable through a local VPN HTTP proxy.

## How it works

```
file  ──split──▶ 16 MiB chunks ──(AES-256-GCM, optional)──▶ sendDocument
                                                              │
              ┌───────────────────────────────────────────────┘
              ▼
     channel message (caption = JSON metadata: path, part, size, enc)
              │  message_id + file_id
              ▼
     SQLite index  /smoke/report.pdf  →  (part 0: msg 123, part 1: msg 124 …)
              │
              ├── WebDAV GET /smoke/report.pdf  → getFile → stream parts → reassemble
              ├── /get /smoke/report.pdf        → re-send by file_id (instant)
              └── pinned index.tbd.json         → rebuild index anywhere
```

1. **Storage channel.** You create a *private* Telegram channel and add the
   bot as an administrator. The bot stores files as document messages there
   — this is your drive.
2. **Index.** A local SQLite database (`~/.telebotdrive/index.db`) maps
   virtual paths (`/photos/2026/cat.jpg`) to the channel messages that hold
   the bytes. Folder tree, sizes, mime types, sha256 and chunk metadata all
   live here.
3. **WebDAV.** `telebotdrive serve` runs a WebDAV server bound to
   `127.0.0.1:8764` (configurable) protected with a per-session token
   (Basic auth: any username, token as password). Mount it with the helper
   scripts in [`scripts/`](scripts/) and the drive appears in Explorer /
   your file manager.
4. **Bot commands.** The same operations work from any Telegram client by
   talking to the bot directly — including uploading files *to* the bot.
5. **Mirror.** After every change (debounced) the index is serialized to
   `index.tbd.json`, uploaded to the channel and pinned. A fresh machine
   (or a wiped `index.db`) rebuilds itself from that pinned message.

## Requirements

- Python **3.9+** (3.10+ recommended)
- `pip install aiohttp cryptography` (installed automatically below)
- A Telegram bot token from [@BotFather](https://t.me/BotFather)
- A private channel where the bot is an administrator

## Quick start

### One command (recommended)

**Windows** — double-click or run in `cmd`:

```bat
scripts\quickstart_windows.bat
```

That single command: finds Python → creates `.venv` + installs
dependencies → creates `.env` and asks for your bot token → runs
`telebotdrive doctor` → starts the server hidden → installs rclone/WinFsp
if needed → mounts the drive (default `T:`) → verifies read/write.
Daily use: `scripts\start-teledrive.bat` / `scripts\stop-teledrive.bat`;
auto-start at login: `scripts\install-autostart.bat`.

**Linux/macOS:**

```bash
bash scripts/quickstart_linux.sh        # add --no-mount for server only
```

Daily use: `scripts/start-teledrive.sh` / `scripts/stop-teledrive.sh`;
auto-start at login: `scripts/install-systemd.sh` (systemd `--user` unit
that starts the server **and mounts the drive**, then
`loginctl enable-linger $USER` to keep it after logout).

### Manual steps

```bash
# 1. get the code
git clone https://github.com/bokuwaparsa/TeleBotDrive.git
cd TeleBotDrive

# 2. install
pip install -r requirements.txt
pip install -e .          # optional: provides the `telebotdrive` command

# 3. configure
cp .env.example .env
#   → put your bot token into TELEGRAM_BOT_TOKEN

# 4. check your setup (env, proxy, telegram, mounts)
telebotdrive doctor

# 5. run
telebotdrive serve
# or: python -m telebotdrive serve

# 6. in Telegram: create a private channel, add the bot as admin,
#    then send /bind to the bot (see next section)

# 7. mount (Linux)                    # mount (Windows, PowerShell)
./scripts/mount_linux.sh              # .\scripts\mount_windows.ps1
```

The `.env` file is found even when you start from another folder: the
search order is `TELEBOTDRIVE_ENV_FILE` → `./.env` → the project root
(`pyproject.toml` ancestor) → `~/.telebotdrive/.env`.

On first run TeleBotDrive prints the WebDAV URL and the session token
(generated **once** and persisted at `~/.telebotdrive/session-token` —
delete that file to rotate it); send `/token` to the bot any time to
retrieve them.

## Create the bot (@BotFather)

1. Open [@BotFather](https://t.me/BotFather) → `/newbot`.
2. Choose a display name (e.g. `My Drive`) and a username ending in `bot`
   (e.g. `mystorage_bot`).
3. Copy the **token** (`123456789:AA…`) into `TELEGRAM_BOT_TOKEN` in your
   `.env` — never commit it.
4. Recommended: `/setuserpic` and `/setdescription` for a nicer profile.
5. Nothing else is needed — TeleBotDrive uses long polling, so no webhook
   or domain setup is required.

## Create & bind the private channel

1. In Telegram: **New Channel** → set a name (e.g. `My Cloud`) →
   **Private channel** (invite link only).
2. Open the channel → **Administrators → Add Admin** → search for your bot
   → grant at least:
   - **Post messages**
   - **Edit messages**
   - **Delete messages**
   - **Pin messages**
3. Bind the channel to the bot — any **one** of these works:

   | Method | How |
   |---|---|
   | Forward | Forward **any message from the channel** to the bot in a private chat |
   | Numeric ID | Send `/bind -1001234567890` (a positive id like `5748273097` is accepted and normalized to the required `-100…` form automatically) |
   | In-channel | Post `/bind` inside the channel itself |
   | Env var | Put `TELEBOTDRIVE_CHANNEL_ID=-100…` into `.env` and restart |

   `/bind` verifies the bot's admin rights and remembers the channel.
   `/unbind` disconnects; `/stats` shows the current binding.

## Mounting on Windows

Start the server first (`telebotdrive serve`), then use **one** of:

### A) rclone + WinFsp (recommended — works on any port, reliable, large files)

1. Install [WinFsp](https://winfsp.dev/rel/) and
   [rclone](https://rclone.org/install/) (`winget install WinFsp.WinFsp`
   and `winget install Rclone.Rclone`).
2. `rclone config` → `n` → name `telebotdrive` → type `webdav` →
   url `http://127.0.0.1:8764/dav` → vendor `other` →
   user `telebotdrive` → pass `<session-token>`.
   (The remote name is free — the scripts use `telebotdrive`, so using
   the same name means the script-managed remote and a manual one agree.)
3. Mount:

```powershell
rclone mount telebotdrive: T: --vfs-cache-mode writes --dir-cache-time 5s
```

Or let the helper script do steps 1–3 (it installs rclone/WinFsp, reads
host/port/token from `.env`, waits for the server, mounts and verifies):

```powershell
.\scripts\mount_windows.ps1                  # rclone mount, drive T:
.\scripts\mount_windows.ps1 -DriveLetter X:  # other letter (auto-picks a free one)
.\scripts\mount_windows.ps1 -Unmount
```

### B) Built-in WebDAV redirector (`net use` — experimental, no extra software)

```powershell
# one-time: enable the WebClient service (admin PowerShell)
Set-Service WebClient -StartupType Automatic
Start-Service WebClient
# one-time: allow Basic auth over plain HTTP
Set-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\WebClient\Parameters" -Name BasicAuthLevel -Value 2
Restart-Service WebClient

# mount (port 80 or 443 only!)
telebotdrive serve --port 80
net use T: http://127.0.0.1:80/dav /user:telebotdrive <session-token> /persistent:yes
```

> **Notes on `net use`:** the redirector officially supports ports **80 and
> 443** only, needs `BasicAuthLevel = 2` for HTTP Basic auth, and writes
> files through an empty PUT followed by `Content-Range` PUTs — TeleBotDrive
> supports all of that (zero-byte files included), but appends re-upload the
> file each time, so writes are slower than with rclone. **Prefer rclone +
> WinFsp**; the script enables this path with
> `.\scripts\mount_windows.ps1 -Method netuse -Port 80`.

The token is picked up from `-Token`, `TELEBOTDRIVE_WEBDAV_TOKEN`, the
repo `.env`, or `%USERPROFILE%\.telebotdrive\session-token` automatically.
It is never printed to the console or logs.

## Mounting on Linux

Start the server first (`telebotdrive serve`), then use **one** of:

### A) davfs2

```bash
sudo apt install davfs2                     # or dnf/pacman
mkdir -p ~/TeleBotDrive

# credentials (script does this for you)
echo "http://127.0.0.1:8764/dav telebotdrive <session-token>" >> ~/.davfs2/secrets  # chmod 600
echo "use_locks 0" >> ~/.davfs2/davfs2.conf

sudo mount -t davfs http://127.0.0.1:8764/dav ~/TeleBotDrive
```

### B) rclone + FUSE (recommended — streaming, better for chunked files)

```bash
rclone config        # webdav remote "telebotdrive", url http://127.0.0.1:8764/dav, vendor other
rclone mount telebotdrive: ~/TeleBotDrive --vfs-cache-mode writes --daemon
```

### Helper script

```bash
./scripts/mount_linux.sh                    # rclone if available, else davfs2
./scripts/mount_linux.sh --rclone           # rclone + FUSE (recommended)
./scripts/mount_linux.sh --davfs2           # davfs2 fallback
./scripts/mount_linux.sh /mnt/tbd           # custom mountpoint
./scripts/mount_linux.sh --unmount
./scripts/mount_linux.sh --install-service  # systemd --user unit (auto-start)
```

The script reads host/port/token from the repo `.env`, waits for the
server before mounting, updates `~/.davfs2/secrets` when the token
rotates, and verifies the mount with a write/read test. The token is
picked up from `TELEBOTDRIVE_WEBDAV_TOKEN` or
`~/.telebotdrive/session-token` automatically. (macOS works via rclone
+ FUSE for Mac; davfs2 is Linux-only.)

## Bot command reference

All commands work in a private chat with the bot. `path` arguments are
virtual paths like `/docs/report.pdf` (root is `/`).

| Command | Example | Description |
|---|---|---|
| `/start`, `/help` | `/start` | Welcome + full help |
| `/bind` | `/bind -1001234567890` | Connect the storage channel (see above) |
| `/unbind` | `/unbind` | Disconnect the channel |
| `/ls` | `/ls /docs` | List a folder (🧩 marks chunked files) |
| `/mkdir` | `/mkdir /photos/2026` | Create folder (parents auto-created) |
| `/upload` | reply to a file with `/upload /docs/x.bin` | Store the replied-to document/photo/video/audio/voice |
| `/upload` | send a document with caption `/upload /docs/x.bin` | Same, caption style |
| `/get` | `/get /docs/report.pdf` | Download a file: single-part files are re-sent instantly by `file_id`; chunked files ≤45 MB are reassembled and sent, bigger ones are delivered as parts |
| `/info` | `/info /docs/report.pdf` | Size, mime, sha256, parts, message ids, encryption |
| `/rm` | `/rm /docs/old.bin` | Delete a file or folder (recursive) — removes index entries and tries to delete the channel messages |
| `/mv` | `/mv /a.txt /docs/b.txt` | Move / rename (index-level, no re-upload) |
| `/cp` | `/cp /a.bin /backup/a.bin` | Copy (new channel messages via `file_id` re-send — no download needed) |
| `/stats` | `/stats` | File/folder counts, total size, chunk stats |
| `/sync` | `/sync` | Rebuild the local index from the pinned mirror |
| `/token` | `/token` | Show WebDAV URL + session token |

## Chunking: files larger than 50 MB

The public Bot API accepts uploads up to **50 MB** per request and serves
downloads (`getFile`) up to **20 MB**. TeleBotDrive therefore splits every
upload into parts and reassembles them on the fly:

- Default part size: **16 MiB** (`TELEBOTDRIVE_CHUNK_SIZE=16777216`) —
  safely under the 20 MB download cap, so every part stays downloadable.
- A 120 MB file becomes `file.tbdpart0000 … file.tbdpart0007`
  (`part 0` keeps the original filename for readability in the channel).
- Each message's caption carries compact JSON metadata
  (`{"tbd":1,"path":"…","part":2,"size":…,"enc":0}`) — the channel stays
  human-inspectable and the index can be rebuilt from it.
- **Downloads stream**: parts are fetched and joined sequentially with
  bounded memory (no temp files), so a 5 GB virtual file downloads through
  WebDAV without filling your disk.
- sha256 is computed during upload and stored in the index; `/info` shows it.

Need bigger parts / faster transfers? Run a
[local Bot API server](#running-a-local-bot-api-server) and raise the chunk
size (up to 2 GB per part, or 4 GB in recent versions).

## Client-side encryption (AES-256)

Off by default. When enabled, **every part is encrypted before it leaves
your machine** (AES-256-GCM, scrypt-derived key, per-part random nonce, the
part index bound as AAD so parts can't be reordered undetected):

```env
TELEBOTDRIVE_ENCRYPT=1
TELEBOTDRIVE_ENCRYPTION_KEY=a-long-passphrase-only-you-know
```

- Downloads are decrypted transparently (WebDAV, `/get`, CLI).
- Parts carry the `TBDENC1` magic header, so encrypted data is detected even
  if the index flag is lost.
- Files uploaded before encryption was enabled still download fine.
- **Losing the passphrase loses the data** — there is no recovery.

## Index mirror, recovery & multi-machine sync

- After every index change (debounced ~10 s) the full index is serialized
  and pinned in the channel as `index.tbd.json` (old pin replaced).
- **Recovery:** if `index.db` is lost, run `/sync` (bot), `telebotdrive sync`
  (CLI), or just start `serve` with an empty data dir — the index is rebuilt
  from the pinned dump automatically. A safety backup
  (`index.db.pre-restore.bak`) is written before every restore.
- **Multi-machine:** point a second machine at the same bot token + channel;
  it adopts the pinned index on first start. While `serve` runs, the machine
  both mirrors its own changes out **and** automatically pulls newer pinned
  dumps every `TELEBOTDRIVE_SYNC_INTERVAL` seconds (default 60, `0` to
  disable), so files created elsewhere — e.g. through
  [TeleDriveWeb](https://github.com/bokuwaparsa/TeleDriveWeb/) — appear on
  this machine without manual `/sync`. Unchanged channels cost one
  `getChat` per tick. Local edits are always flushed before a pull, so a
  sync never overwrites newer local work (near-simultaneous edits on two
  machines remain last-writer-wins; deletions made on another machine are
  adopted, deletions made locally win until the other machine syncs).
- Disable with `TELEBOTDRIVE_INDEX_MIRROR=0`.

## CLI reference

```
telebotdrive serve [--host H] [--port P] [--token TOK] [--no-mirror]
telebotdrive token            # show/create the WebDAV session token
telebotdrive doctor [--offline]    # diagnose the whole installation
telebotdrive ls [path]        # list the index from the shell
telebotdrive put <local> <vpath>   # upload a local file (chunked)
telebotdrive get <vpath> <local>   # download + verify sha256
telebotdrive stats            # index statistics
telebotdrive sync             # rebuild index from the pinned mirror
telebotdrive check            # verify bot token, channel, admin rights
telebotdrive mount-info       # mount instructions for this OS
```

## Configuration reference

All settings are environment variables (or `.env` — the search order is
`TELEBOTDRIVE_ENV_FILE` → `./.env` → project root →
`~/.telebotdrive/.env`; see [.env.example](.env.example)):

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — | **required** bot token |
| `TELEBOTDRIVE_CHANNEL_ID` | — | bound channel id (set automatically by `/bind`; positive ids are normalized to `-100…`) |
| `TELEBOTDRIVE_OWNER_ID` | first `/bind` user | Telegram user id allowed to use commands |
| `TELEBOTDRIVE_CHUNK_SIZE` | `16777216` | part size in bytes (16 MiB) |
| `TELEBOTDRIVE_API_BASE` | `https://api.telegram.org` | Bot API base (local server: `http://127.0.0.1:8081`) |
| `TELEBOTDRIVE_FILE_BASE` | derived | download base (`<api_base>/file/bot<token>`) |
| `TELEBOTDRIVE_PROXY` | — | optional HTTP proxy for Bot API traffic (e.g. `http://127.0.0.1:10810`); aiohttp ignores system proxies, so this must be set explicitly when a VPN proxy is required |
| `TELEBOTDRIVE_ENV_FILE` | — | explicit `.env` path (overrides the discovery order) |
| `TELEBOTDRIVE_WEBDAV_HOST` | `127.0.0.1` | bind address (keep loopback!) |
| `TELEBOTDRIVE_WEBDAV_PORT` | `8764` | WebDAV port (rclone works on any port; Windows `net use` needs 80/443). The Linux scripts also accept the legacy alias `TELEBOTDRIVE_PORT` |
| `TELEBOTDRIVE_WEBDAV_TOKEN` | generated once, persisted | WebDAV basic-auth token (`<data_dir>/session-token`) |
| `TELEBOTDRIVE_ENCRYPT` | `0` | `1` = AES-256-GCM client-side encryption |
| `TELEBOTDRIVE_ENCRYPTION_KEY` | — | passphrase for key derivation |
| `TELEBOTDRIVE_INDEX_MIRROR` | `1` | pin the index to the channel |
| `TELEBOTDRIVE_DATA_DIR` | `~/.telebotdrive` | state directory (`index.db`, `debug.log`, `session-token`) |
| `TELEBOTDRIVE_MOUNTPOINT` | `~/TeleBotDrive` | Linux/macOS mountpoint used by `mount_linux.sh` and the start/stop scripts |
| `TELEBOTDRIVE_LOG_LEVEL` | `DEBUG` (file) | console level for `debug.log` companion |

State layout: `~/.telebotdrive/{index.db, session-token, debug.log}` plus
script artifacts — `serve.out` and `rclone.log` (created by the start
scripts), `last-drive.txt` (Windows start script remembers the mounted
letter for idempotent restarts), `last-mountpoint` (Linux start script
remembers the mountpoint for `stop-teledrive.sh` / `--unmount`).

## Running a local Bot API server

To lift the 50 MB upload / 20 MB download caps to **2 GB**:

1. Build & run [telegram-bot-api](https://github.com/tdlib/telegram-bot-api):
   `telegram-bot-api --api-id <ID> --api-hash <HASH> --local`
2. Point TeleBotDrive at it:

```env
TELEBOTDRIVE_API_BASE=http://127.0.0.1:8081
TELEBOTDRIVE_FILE_BASE=http://127.0.0.1:8081/file/bot<your-token>
TELEBOTDRIVE_CHUNK_SIZE=1073741824        # 1 GiB parts
```

3. Restart `telebotdrive serve`. Files uploaded while the local server is
   active can use the larger limits; existing small parts keep working.

## Tests

```bash
pip install -r requirements.txt pytest
pytest                      # 85 tests: index ops, chunk reassembly,
                            # WebDAV (real HTTP, incl. zero-byte +
                            # Content-Range PUTs), bot commands, mirror,
                            # .env discovery, doctor, script hygiene
```

The suite runs fully offline against an in-memory fake of the Bot API.
For a **live** check against real Telegram:

```bash
export TELEGRAM_BOT_TOKEN=...        # your token
export TELEBOTDRIVE_CHANNEL_ID=-100… # your bound channel
python scripts/smoke_test.py         # end-to-end storage roundtrips
TELEBOTDRIVE_RUN_BIG=1 python scripts/smoke_test.py   # + 55 MB chunked file
```

## Troubleshooting

<details>
<summary><b>Windows: <code>net use</code> fails with "network path not found" / error 67</b></summary>

The Windows WebDAV redirector (WebClient) only supports ports 80/443 and
some builds refuse `http://127.0.0.1`. Fixes: run the server on port 80
(`telebotdrive serve --port 80`), make sure the **WebClient** service is
running, or use the rclone + WinFsp method (recommended).
</details>

<details>
<summary><b><code>net use</code> auth fails on plain HTTP</b></summary>

The WebClient service allows Basic auth over HTTPS only by default
(`BasicAuthLevel = 1`). As admin:
<code>Set-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\WebClient\Parameters" -Name BasicAuthLevel -Value 2</code>
then `Restart-Service WebClient`. Or just use rclone + WinFsp.
</details>

<details>
<summary><b>Files copied with <code>net use</code> stay at 0 bytes / writes are slow</b></summary>

The redirector writes via an empty PUT plus sequential `Content-Range`
PUTs; TeleBotDrive supports both, but each ranged append re-uploads the
file, so writing through `net use` is slow by design. Use rclone +
WinFsp for real workloads.
</details>

<details>
<summary><b>Telegram is blocked on this network / server exits at boot</b></summary>

Set `TELEBOTDRIVE_PROXY=http://127.0.0.1:<port>` (aiohttp ignores system
proxies, so it must be explicit) and keep the VPN on. Since v1.1 the
WebDAV server starts **before** Telegram: the drive mounts immediately
and the bot connects in the background with retry/backoff — boot order no
longer matters, but writes need a working Telegram connection.
</details>

<details>
<summary><b><code>getChat</code> says the channel was not found</b></summary>

Channel ids need the `-100` prefix (`-1005748273097`, not
`5748273097`). `/bind` and `TELEBOTDRIVE_CHANNEL_ID` normalize positive
ids automatically; a manual `.env` edit should use the `-100…` form.
</details>

<details>
<summary><b><code>.env</code> not found when started from another folder</b></summary>

The search order is `TELEBOTDRIVE_ENV_FILE` → `./.env` → project root
(`pyproject.toml` ancestor) → `~/.telebotdrive/.env`. Set
`TELEBOTDRIVE_ENV_FILE` to an explicit path for exotic setups.
</details>

<details>
<summary><b>rclone logs "symlinks not supported without the --links flag"</b></summary>

Harmless noise printed once by rclone's local backend while preparing the
mount; it does not affect the drive. Ignore it (the mount works), or keep
the log at INFO level as the scripts do.
</details>

<details>
<summary><b>davfs2 mount fails or is very slow</b></summary>

Put `use_locks 0` in `~/.davfs2/davfs2.conf` (the script does it), make sure
`~/.davfs2/secrets` is `chmod 600` (and re-run the script after a token
rotation — it updates the stored line), and mount with the full URL. For
heavy use prefer rclone + FUSE.
</details>

<details>
<summary><b>"no channel bound yet (use /bind first)"</b></summary>

The bot doesn't know your storage channel yet. Create the channel, add the
bot as admin, then `/bind` (see above), or set `TELEBOTDRIVE_CHANNEL_ID`.
Verify with `telebotdrive check`.
</details>

<details>
<summary><b>Uploads of large files stall / 429 flood waits</b></summary>

Telegram rate-limits bots; TeleBotDrive retries automatically and logs the
wait. If you upload many big files, raise `TELEBOTDRIVE_CHUNK_SIZE` with a
local Bot API server (fewer requests) or just be patient — flood waits are
normal Telegram behavior.
</details>

<details>
<summary><b>"missing file_id for a stored part"</b></summary>

Someone deleted the channel message holding that part. Restore from the
pinned index mirror won't help (the bytes are gone) — re-upload the file.
Keep the channel's "protect content" off and don't clean the channel.
</details>

<details>
<summary><b>Downloads >20 MB fail on the public API</b></summary>

That's the Bot API `getFile` cap. TeleBotDrive's default 16 MiB parts stay
under it. If you raised `TELEBOTDRIVE_CHUNK_SIZE` above 20 MB, you need a
local Bot API server (see above).
</details>

<details>
<summary><b>Files deleted via /rm still appear in the channel</b></summary>

Bot API can only delete recent messages in channels. TeleBotDrive always
removes the index entry (so the file "disappears" from the drive); stale
channel messages can be cleaned by hand. Deleting recent messages works.
</details>

<details>
<summary><b>Where are logs?</b></summary>

`<data dir>/debug.log` (default `~/.telebotdrive/debug.log`, DEBUG level,
5 MB rotation). Bot tokens are scrubbed automatically.
</details>

## Limitations

- Random-access writes to chunked files are not supported (mounts use
  full-file reads/writes; enable `--vfs-cache-mode writes` with rclone).
  Ranged writes through the Windows redirector work as sequential appends
  (each append re-uploads the file).
- Telegram stores files as-is; per-file retention is Telegram's.
- The index is per-machine until synced via the pinned mirror; simultaneous
  writes from two machines can race (last mirror push wins).
- Bot API `deleteMessage` may not delete old channel messages — see
  troubleshooting.

## Project layout

```
telebotdrive/
├── src/telebotdrive/
│   ├── bot/          # Bot API client (proxy-aware) + command router
│   ├── webdav/       # WebDAV server (PROPFIND/GET/PUT incl. Content-Range,
│   │                 # MKCOL/COPY/MOVE/LOCK, zero-byte files)
│   ├── index/        # SQLite index (paths ↔ message_id/file_id, mirror JSON)
│   ├── storage/      # chunked upload/download, append, index mirror
│   ├── mount/        # mounting instructions helper
│   ├── utils/        # config (.env discovery), AES-256-GCM crypto, logging
│   ├── doctor.py     # installation diagnostics
│   ├── app.py        # serve: WebDAV first, Telegram reconnect in background
│   └── cli.py        # telebotdrive CLI (serve/token/ls/put/get/stats/sync/
│                     # check/doctor/mount-info)
├── scripts/
│   ├── quickstart_windows.bat   # one-command setup + start + mount
│   ├── start-teledrive.bat      # daily start (proxy wait → server → mount)
│   ├── stop-teledrive.bat       # targeted stop (mount + server)
│   ├── install-autostart.bat    # Startup-folder shortcut (--uninstall)
│   ├── quickstart_linux.sh      # one-command setup + start + mount
│   ├── start-teledrive.sh       # daily start (--no-mount supported)
│   ├── stop-teledrive.sh        # targeted stop
│   ├── install-systemd.sh       # systemd --user unit (auto-start)
│   ├── mount_windows.ps1        # rclone main / net use experimental
│   ├── mount_linux.sh           # rclone+FUSE / davfs2, --install-service
│   └── smoke_test.py            # live end-to-end test
├── tests/            # offline tests (pytest)
├── requirements.txt
├── pyproject.toml
├── .env.example
└── .gitignore        # .env, data/, debug.log are never committed
```

## License

MIT — see [LICENSE](LICENSE).
