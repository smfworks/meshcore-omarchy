"""Fakes for the Flash feature: sysfs/dev/proc trees, firmware images, an HTTP transport.

Nothing here touches a real device: every path lives under a pytest tmp dir."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from mcx.flash.devices import Roots

FAKE_ESPTOOL = Path(__file__).with_name("fake_esptool.py")


def esp_bytes(chip_id: int = 9, size: int = 0x4000, full: bool = False, esp32_pad: bool = False) -> bytes:
    """An ESP image: 0xE9 header with chip_id at +12; merged images get a partition table at 0x8000."""
    size = max(size, 0x9000 if full else 0x100)
    data = bytearray(b"\xff" * size)
    start = 0x1000 if esp32_pad else 0
    data[start] = 0xE9
    struct.pack_into("<H", data, start + 12, chip_id)
    if full:
        data[0x8000:0x8002] = b"\xaa\x50"
    return bytes(data)


def uf2_bytes(family: int = 0xADA52840, blocks: int = 4) -> bytes:
    out = bytearray()
    for i in range(blocks):
        block = bytearray(512)
        struct.pack_into(
            "<8I", block, 0, 0x0A324655, 0x9E5D5157, 0x2000, 0x26000 + i * 256, 256, i, blocks, family
        )
        struct.pack_into("<I", block, 508, 0x0AB16F30)
        out += block
    return bytes(out)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


@dataclass
class FakeTree:
    """A fake /sys, /dev, /proc and mount root."""

    base: Path
    roots: Roots = field(init=False)

    def __post_init__(self) -> None:
        self.roots = Roots(self.base / "sys", self.base / "dev", self.base / "proc", self.base / "mnt")
        for p in (
            self.roots.sys / "class" / "tty",
            self.roots.sys / "block",
            self.roots.dev / "serial" / "by-id",
            self.roots.proc,
            self.roots.mnt,
        ):
            p.mkdir(parents=True, exist_ok=True)
        (self.roots.proc / "mounts").write_text("")

    def add_serial(
        self, name: str, vid: str, pid: str, by_id: str = "", product: str = "", bus: str = "3-2"
    ) -> str:
        usb = self.roots.sys / "devices" / "usb3" / bus
        iface = usb / f"{bus}:1.0" / name
        iface.mkdir(parents=True, exist_ok=True)
        for key, value in (
            ("idVendor", vid),
            ("idProduct", pid),
            ("product", product),
            ("manufacturer", "Test"),
            ("serial", "0001"),
        ):
            (usb / key).write_text(value + "\n")
        (self.roots.sys / "class" / "tty" / name).mkdir(exist_ok=True)
        os.symlink(iface, self.roots.sys / "class" / "tty" / name / "device")
        dev = self.roots.dev / name
        dev.write_text("")
        if by_id:
            os.symlink(f"../../{name}", self.roots.dev / "serial" / "by-id" / by_id)
            return str(self.roots.dev / "serial" / "by-id" / by_id)
        return str(dev)

    def hold(self, name: str, pid: int, comm: str) -> None:
        fd = self.roots.proc / str(pid) / "fd"
        fd.mkdir(parents=True, exist_ok=True)
        (self.roots.proc / str(pid) / "comm").write_text(comm + "\n")
        os.symlink(str(self.roots.dev / name), fd / "3")

    def add_uf2_drive(self, dev: str, mount: str, info: str) -> Path:
        path = self.roots.mnt / mount.lstrip("/")
        path.mkdir(parents=True, exist_ok=True)
        (path / "INFO_UF2.TXT").write_text(info)
        with (self.roots.proc / "mounts").open("a") as fh:
            fh.write(f"{dev} {mount} vfat rw 0 0\n")
        return path

    def add_block(self, name: str, sectors: int, removable: bool = True, model: str = "Board") -> None:
        base = self.roots.sys / "block" / name
        (base / "device").mkdir(parents=True, exist_ok=True)
        (base / "removable").write_text("1\n" if removable else "0\n")
        (base / "size").write_text(f"{sectors}\n")
        (base / "device" / "vendor").write_text("Adafruit\n")
        (base / "device" / "model").write_text(model + "\n")


def esptool_cmd(scenario: str, record: Path) -> tuple[str, ...]:
    return (sys.executable, str(FAKE_ESPTOOL), "--scenario", scenario, "--record", str(record))


class FakeResponse:
    def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.status = status
        self.headers = headers
        self._body = body

    async def iter_chunks(self) -> AsyncIterator[bytes]:
        for i in range(0, len(self._body), 1 << 16):
            yield self._body[i : i + (1 << 16)]


class FakeTransport:
    """Serves canned responses by URL and records every URL asked for."""

    def __init__(self, routes: dict[str, tuple[int, bytes, dict[str, str]]]) -> None:
        self.routes = routes
        self.requested: list[str] = []

    @asynccontextmanager
    async def open(self, url: str, accept: str) -> AsyncIterator[FakeResponse]:
        self.requested.append(url)
        status, body, headers = self.routes.get(url, (404, b"", {}))
        yield FakeResponse(status, body, headers)


VERSION = "1.19.0"
COMMIT = "a292187"
TAG = f"companion-v{VERSION}"
API = "https://api.github.com/repos/meshcore-dev/MeshCore/releases?per_page=40"
CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/1"


def dl(tag: str) -> str:
    return f"https://github.com/meshcore-dev/MeshCore/releases/download/{tag}"


def meshcore_files(role: str = "companion") -> dict[str, bytes]:
    """Assets shaped like an official MeshCore release (names copied from companion-v1.19.0)."""
    files: dict[str, bytes] = {}
    variants = {"companion": ["companion_radio_ble", "companion_radio_usb"], "repeater": ["repeater"]}[role]
    for v in variants:
        files[f"Heltec_v3_{v}-v{VERSION}-{COMMIT}-merged.bin"] = esp_bytes(9, 0x9000, full=True)
        files[f"Heltec_v3_{v}-v{VERSION}-{COMMIT}.bin"] = esp_bytes(9, 0x3000)
        files[f"RAK_4631_{v}-v{VERSION}-{COMMIT}.uf2"] = uf2_bytes()
        files[f"RAK_4631_{v}-v{VERSION}-{COMMIT}.zip"] = b"PK\x03\x04dfu"  # DFU package: not used
    if role == "companion":
        files[f"Heltec_t114_without_display_companion_radio_ble-v{VERSION}-{COMMIT}.uf2"] = uf2_bytes()
        files[f"Station_G2_companion_radio_usb-v{VERSION}-{COMMIT}-merged.bin"] = esp_bytes(
            9, 0x9000, full=True
        )
        files[f"Station_G2_companion_radio_usb-v{VERSION}-{COMMIT}.bin"] = esp_bytes(9, 0x3000)
        files["README.md"] = b"notes"
    else:
        # Some repeater builds use a capital R in the official names.
        files[f"Tbeam_SX1262_Repeater-v{VERSION}-{COMMIT}-merged.bin"] = esp_bytes(0, 0x9000, full=True)
        files[f"Tbeam_SX1262_Repeater-v{VERSION}-{COMMIT}.bin"] = esp_bytes(0, 0x3000)
    return files


def meshcore_routes(
    tamper: str = "", roles: tuple[str, ...] = ("companion", "repeater")
) -> dict[str, tuple[int, bytes, dict[str, str]]]:
    releases = []
    routes: dict[str, tuple[int, bytes, dict[str, str]]] = {}
    for i, role in enumerate(roles):
        tag = f"{role}-v{VERSION}"
        files = meshcore_files(role)
        assets = []
        for name, data in files.items():
            digest = sha256(b"other" if name == tamper else data)
            assets.append(
                {
                    "name": name,
                    "size": len(data),
                    "browser_download_url": f"{dl(tag)}/{name}",
                    "digest": f"sha256:{digest}",
                }
            )
            routes[f"{dl(tag)}/{name}"] = (302, b"", {"Location": f"{CDN}/{name}?sig={i}"})
            routes[f"{CDN}/{name}?sig={i}"] = (200, data, {})
        releases.append(
            {
                "tag_name": tag,
                "name": f"{role.title()} Firmware v{VERSION}",
                "prerelease": False,
                "draft": False,
                "published_at": f"2026-11-2{i}T12:00:00Z",
                "html_url": f"https://github.com/meshcore-dev/MeshCore/releases/tag/{tag}",
                "assets": assets,
            }
        )
    releases.append({"tag_name": "wasm-preview", "name": "not firmware", "draft": False, "assets": []})
    routes[API] = (200, json.dumps(releases).encode(), {})
    return routes
