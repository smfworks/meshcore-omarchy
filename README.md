![MeshCore for Omarchy — off-grid mesh messaging, maps and local AI: a laptop running the mesh chat and map, a USB LoRa radio board, and a glowing mesh map of the United States](assets/hero.jpg)

# MeshCore for Omarchy

A desktop app for [MeshCore](https://github.com/meshcore-dev/MeshCore) LoRa mesh radios on
[Omarchy](https://omarchy.org) Linux. Plug a MeshCore companion radio into USB and get:

- **Messages**: direct messages with delivery acks and retries, and channels.
- **Contacts and adverts**: everything the radio knows, plus nodes you hear that are not added yet.
- **Repeater and room admin**: login, status, telemetry, neighbours, path discovery and trace.
- **Status**: battery, noise floor, RSSI/SNR, packets heard and an airtime ledger.
- **Offline map**: a MapLibre map of your nodes over a downloaded US basemap (no internet needed).
- **Local AI** (optional): draft, shorten and summarize with a local model. A bot mode that only
  answers people and channels you allowlist is off by default.
- **Omarchy integration**: an app window, a bar widget, an Omarchy menu entry and the `mcx` CLI.

Made by SMF Works. MIT licensed.

## Install

Requirements: Python 3.12+, a MeshCore **companion (USB serial)** firmware on the radio, and your
user in the serial group (`uucp` on Arch/Omarchy, `dialout` on Debian/Ubuntu).

```bash
git clone https://github.com/smfworks/meshcore-omarchy
cd meshcore-omarchy
./install.sh
```

The installer puts the app in `~/.local/share/mcx/venv`, links `mcx` and `mcxd` into
`~/.local/bin`, starts the `mcxd` systemd user service, and adds the Omarchy menu entry, the app
launcher and the bar widget. It never needs root. `./install.sh --with-udev` additionally
installs a udev rule (with `sudo`) that gives the logged-in user access to common LoRa boards
and a stable `/dev/meshcore0` name.

Arch users can build a package instead: `cd packaging/arch && makepkg -si`.

### Offline map

```bash
mcx maps download     # US basemap from the Protomaps daily build, resumable
mcx maps assets       # map fonts and icons (14 MB)
mcx maps status
```

The download covers the contiguous US, Alaska, Hawaii, Puerto Rico and the US Virgin Islands up to
zoom 15 (street level) in 25 regional chunks, about **20 GB** in total. It always keeps 50 GB of
disk free (change with `--floor-gb`), stops cleanly if space runs low, and picks up where it left
off when re-run. `--maxzoom 13` gives a ~4 GB city-level map.

## Use

| | |
| --- | --- |
| App window | `mcx open`, Omarchy menu > **MeshCore**, or click the bar icon and press Enter |
| Bar widget | radio icon on the right; badge shows `!` when the radio is unplugged and the count of messages in the last hour; middle-click opens the app |
| CLI | `mcx status`, `mcx contacts`, `mcx messages dm alice`, `mcx send channel friends "on my way"` |

Anything that transmits says so: `mcx send`, `mcx advert --yes`, `mcx node ...` and `mcx trace`.
Posting on the mesh-wide **Public** channel always needs an explicit confirmation
(`--confirm-public` on the CLI, a dialog in the app).

## Flash firmware (works offline)

The **Flash** tab (and `mcx flash ...`) puts MeshCore firmware on a board from a local firmware
library, so a power cut or an internet outage does not stop you from setting up or repairing a
node. Only adding builds from the online list needs internet; flashing never does. esptool is
installed with the app and runs from its own environment; nothing is downloaded at flash time.

1. **Board.** Attached USB serial ports with their USB id, the by-id path, the bridge chip and the
   boards that usually carry it, plus mounted UF2 drives and small unmounted removable disks (an
   nRF52 bootloader drive; **Mount** uses udisks). **Detect chip** asks an ESP32 what it is; it
   resets the board, so it only runs when you press it. A port another program holds (for example
   `mtxd`) is shown with the program's name and is never opened; ports in `flash.protected_ports`
   are never opened at all.
2. **Firmware.** The library (`~/.local/share/mcx/firmware`, or `flash.library_dir`) holds one folder
   per build with the files, a `<file>.sha256` sidecar for each, and `build.json` (source URLs,
   release, board, role, platform, sha256 and download date). Add builds by:
   - **Official releases** from github.com/meshcore-dev/MeshCore: each role has its own release
     (`companion-v1.19.0`, `repeater-v1.19.0`, `room-server-v1.19.0`). Pick a release from the cached
     list (refreshing it needs internet), pick board and role pairs, download. Downloads only go to
     GitHub release hosts over HTTPS (every redirect is checked) and every file must match the
     sha256 GitHub publishes for it. For ESP32 boards a build holds the `-merged.bin` full image
     (written at 0x0 after an erase) and the `.bin` update (written at 0x10000); for nRF52 boards
     the `.uf2`. DFU `.zip` and `.hex` files are not used. **Download recommended set** fetches the
     latest stable companion (Bluetooth and USB), repeater and room-server builds for Heltec V3 and
     V4, T-Deck, T-Beam SX1262, Station G2, RAK4631, T-Echo and Heltec T114 (29 builds, about 51 MB
     in the library; a board with no build for a role, like T-Deck room server, is skipped).
   - **Add files from disk** (upload in the app, `mcx flash import FILE...`), or copy files into the
     library's `import/` folder, for example from a USB stick, and press **Scan import folder**
     (`mcx flash rescan`). Official file names are grouped by board and role; other files are
     checked by contents: ESP32 image header and chip, partition table for a full image, UF2
     blocks and family.
3. **Review and flash.** Pick full erase and install, update (app only, keeps identity and
   settings) or restore a backup, review the exact plan (board, firmware, version, role, method,
   erase or not, every write with its offset and size, warnings), then type the plan's phrase, such
   as `ERASE Heltec_v3`. A plan runs once and expires after 15 minutes. During the job the app's
   radio connection is released and then resumes, and the board's port is locked so that
   Meshtastic for Omarchy's discovery leaves it alone too (the lock is shared by both apps).

| Boards | Method | Backup | Status |
| --- | --- | --- | --- |
| ESP32, ESP32-S3, -C3, -C6 (Heltec V3/V4, T-Beam, T-Deck, Station G2) | esptool over USB serial: full (`--erase-all`, merged image at 0x0), update (app at 0x10000), restore | whole flash read into the library first (on by default) | simulated only |
| nRF52840 (RAK4631, T-Echo, Heltec T114) | UF2 copy to the bootloader drive (double-tap reset), or a 1200-baud touch on the serial port when you tick it | not possible | simulated only |
| RP2040 | UF2 copy (hold BOOTSEL) | not possible | simulated only |
| nRF52 serial DFU (adafruit-nrfutil), OTA over BLE/WiFi, STM32 | not implemented | | |

Checks before and after: the library re-hashes every file before a job; esptool is told the chip
(`--chip`) and stops if the board is a different one; a detected chip that differs from the build
is refused before anything runs; a board whose USB bridge is an nRF52 or RP2040 is refused for an
ESP32 build. After writing, esptool reads back each region's hash ("Hash of data verified."): the
job fails unless every write is verified. A UF2 install succeeds when the drive ejects (the
bootloader accepted the image and restarted). Every job writes a log to the library's `logs/`
with the plan, each file's sha256, the full tool output, the result and a rollback note (the
`mcx flash plan --build <backup> --mode restore` command when a backup was taken).

A **full erase gives the node a new identity**: a new public key, so contacts and repeaters that
knew it must add it again, and its contacts, channels, name and radio settings are gone. Note them
down first. An update keeps them.

**Offline flashing, step by step** (board on USB, no internet):

```bash
mcx flash devices                       # find the board's /dev/serial/by-id path
mcx flash builds                        # pick a build id for that board and role
mcx flash plan --build <id> --device /dev/serial/by-id/<board> --mode full --backup
mcx flash run <plan-id>                 # type the phrase it shows, e.g. ERASE Heltec_v3
# nRF52: double-tap reset, then use the drive's mount point as --device
mcx flash plan --build <uf2-id> --device /run/media/$USER/<DRIVE> --mode full
```

Or open the app's **Flash** tab and follow the three steps.

Honest gaps:

- **Flashing has not been tried on a real board yet.** The flash flow is tested end to end with a
  simulated esptool (its real output format), fake USB/sysfs trees and a fake UF2 drive, and the
  official builds were downloaded and verified for real, but no board has been erased or written
  with it. Until one has, keep the backup on and have a second way to flash (the official web
  flasher) handy.
- Flashing nRF52 boards needs the UF2 bootloader; serial DFU with adafruit-nrfutil is not
  implemented, and neither is OTA over BLE or WiFi.
- The holder check sees only your own processes. A port opened by another user's process (for
  example a root service) is not named; esptool then fails to talk to the board and the job stops.
- Jobs and plans live in the daemon's memory: restarting `mcxd` forgets them (the logs and the
  library stay). If a flash is interrupted mid-write, the board needs a full erase and install.

## The AI layer

The AI layer talks only to a model server on `127.0.0.1` over plain HTTP (an OpenAI-compatible
`/v1/chat/completions`, such as llama.cpp). Nothing leaves the machine. Before each call it checks
the host: it refuses to run when the AMD GPU is at 85 °C or hotter, or when less than 12.4 GB of
memory is free (both configurable).

**Assist** (on by default) helps you write: *AI draft* turns a note into a reply, *AI shorten* fits
text into the 150-byte limit, *Summarize* recaps a conversation. Nothing is sent until you press Send.

**Bot** (off by default) answers on your behalf, with these rules enforced in code and tests:

- Only contacts and channels on its allowlist, and **never the Public channel**, recognised by
  name or by its well-known key, even if someone edits the config by hand.
- Channel messages must start with the trigger (`@ai`); DMs from allowlisted contacts need none.
- Every reply starts with `[ai]`, and the bot never answers a message carrying that tag, so two
  bots cannot loop.
- Per-sender, per-channel and global rate limits, plus an airtime governor: the bot may not
  transmit once the radio has used 1% of the last hour (36 s), counting your own messages and the
  firmware's acks.
- All mesh text is treated as untrusted data in the prompt.
- A kill switch (app, bar widget, menu, `mcx bot kill`), and the bot switches itself off after
  three failures in a row.

```bash
mcx bot allow-contact alice      # or a 12+ character key prefix
mcx bot allow-channel friends
mcx bot on
mcx bot kill                     # stop immediately; `mcx bot revive` to clear
```

## Configuration

`~/.config/mcx/config.toml` (created on first start):

```toml
[radio]
port = "auto"            # or e.g. "/dev/serial/by-id/usb-Silicon_Labs_CP2102..."
sync_clock = true        # set the radio's clock from this computer on connect (no RF)

[web]
port = 8765              # always bound to 127.0.0.1

[ai]
endpoint = "http://127.0.0.1:8080/v1/chat/completions"
gpu_temp_limit_c = 85.0
min_mem_available_gb = 12.4

[bot]
enabled = false
allow_contacts = []
allow_channels = []
airtime_fraction = 0.01

[flash]
library_dir = ""         # firmware library; "" means ~/.local/share/mcx/firmware
baud = 460800            # esptool speed: 115200, 230400, 460800 or 921600
protected_ports = []     # by-id paths the Flash page must never open, e.g. a companion you rely on
```

Data lives in `~/.local/share/mcx` (SQLite message store, maps, firmware library) and `~/.local/state/mcx` (API
token, kill switch). The web API listens on loopback only, checks the `Host` and `Origin` headers
and needs the token; `mcx open` signs the window in with a one-time code.

## Architecture

```
radio (USB) ── meshcore lib ── MeshCoreSerialBackend ─┐
                                                       ├─ Service ── SQLite store
              local model (127.0.0.1) ── Assist / Bot ─┘     │
                                                             ├─ aiohttp REST + WebSocket + tiles ── web UI
                                                             └─ mcx CLI ── bar widget, menu
```

The radio sits behind a small `RadioBackend` protocol (`src/mcx/radio/base.py`), so a Meshtastic
backend can be added later without touching the service, UI or AI code.

## Development

```bash
uv sync
uv run pytest
uv run ruff check src tests && uv run mypy
```

Tests use fakes in `tests/fakes.py`; nothing in `src/` contains test doubles. See
[AGENTS.md](AGENTS.md) for the rules every change has to keep.

## Credits

MeshCore and the [meshcore Python library](https://github.com/meshcore-dev/meshcore_py) (MIT),
[MapLibre GL JS](https://maplibre.org) (BSD-3-Clause), [Protomaps](https://protomaps.com) basemaps
(BSD-3-Clause; map data © OpenStreetMap contributors, ODbL).
