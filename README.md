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
```

Data lives in `~/.local/share/mcx` (SQLite message store, maps) and `~/.local/state/mcx` (API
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
