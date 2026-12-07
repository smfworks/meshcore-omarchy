"""Official MeshCore firmware releases (github.com/meshcore-dev/MeshCore).

Each firmware role has its own release: ``companion-v1.19.0``, ``repeater-v1.19.0`` and
``room-server-v1.19.0``. Assets are named ``<Board>_<role>-v<version>-<commit>[-merged].<ext>``:
for ESP32 boards ``-merged.bin`` is the full image written at 0x0 after an erase and ``.bin`` the
app-only update at 0x10000; nRF52 boards ship a ``.uf2`` (plus a DFU ``.zip`` and sometimes a
``.hex``, which this app does not use). GitHub publishes a sha256 digest for every asset, and
each file is checked against it before it is added to the library."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .fetch import Fetcher, FetchError
from .images import is_full_esp_image
from .library import FILE_NAME_RE, Build, Library, LibraryError

APP = "meshcore"
REPO = "meshcore-dev/MeshCore"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=40"
SOURCE_LABEL = "MeshCore official releases (github.com/meshcore-dev/MeshCore)"
TAG_RE = re.compile(r"^(?P<role>companion|repeater|room-server)-v(?P<ver>\d+\.\d+\.\d+)$")
# The role suffix is matched last so board names with extra words stay whole
# ("Heltec_t114_without_display", "Station_G2_logging").
ASSET_RE = re.compile(
    r"^(?P<board>[A-Za-z0-9][A-Za-z0-9_.+-]*?)_(?P<variant>companion_radio_ble|companion_radio_usb|"
    r"companion_radio_wifi|repeater|Repeater|room_server)-v(?P<ver>\d+\.\d+\.\d+)-(?P<commit>[0-9a-f]{6,40})"
    r"(?P<merged>-merged)?\.(?P<ext>bin|uf2)$"
)
VARIANT_NAMES = {
    "companion_radio_ble": "companion (Bluetooth)",
    "companion_radio_usb": "companion (USB)",
    "companion_radio_wifi": "companion (WiFi)",
    "repeater": "repeater",
    "room_server": "room server",
}
RECOMMENDED = (
    "Heltec_v3",
    "heltec_v4",
    "LilyGo_TDeck",
    "Tbeam_SX1262",
    "Station_G2",
    "RAK_4631",
    "LilyGo_T-Echo",
    "Heltec_t114",
)
RECOMMENDED_VARIANTS = {
    "companion": ["companion_radio_ble", "companion_radio_usb"],
    "repeater": ["repeater"],
    "room-server": ["room_server"],
}
MAX_ASSET_BYTES = 16 * 1024 * 1024
UPDATE_OFFSET = 0x10000

ERASE_NOTE = (
    "A full erase gives the node a new identity: a new public key, so your contacts, and repeaters "
    "or room servers that knew this node, must add it again. Its contacts, channels, name and radio "
    "settings are gone. Note them down first."
)
UPDATE_NOTE = "An update keeps the identity key, contacts, channels and settings."

Progress = Callable[[str, int, int | None], None]


@dataclass
class Asset:
    name: str
    size: int
    url: str
    sha256: str | None


@dataclass
class Release:
    tag: str
    version: str
    name: str
    prerelease: bool
    published_at: str
    url: str
    assets: list[Asset]
    role: str = ""

    def asset(self, name: str) -> Asset | None:
        return next((a for a in self.assets if a.name == name), None)


def _release_from_api(raw: dict[str, Any]) -> Release | None:
    tag = str(raw.get("tag_name", ""))
    m = TAG_RE.match(tag)
    if not m or raw.get("draft"):
        return None
    assets = []
    for a in raw.get("assets", []):
        digest = str(a.get("digest") or "")
        assets.append(
            Asset(
                name=str(a["name"]),
                size=int(a["size"]),
                url=str(a["browser_download_url"]),
                sha256=digest.removeprefix("sha256:") if digest.startswith("sha256:") else None,
            )
        )
    return Release(
        tag,
        m["ver"],
        str(raw.get("name") or tag),
        bool(raw.get("prerelease")),
        str(raw.get("published_at", "")),
        str(raw.get("html_url", "")),
        assets,
        m["role"],
    )


def _release_from_cache(raw: dict[str, Any]) -> Release:
    raw = dict(raw)
    assets = [Asset(**a) for a in raw.pop("assets")]
    return Release(**raw, assets=assets)


def _variant(raw: str) -> str:
    return raw.lower()


class Catalog:
    app = APP
    source_label = SOURCE_LABEL
    erase_note = ERASE_NOTE
    update_note = UPDATE_NOTE

    def __init__(self, library: Library, fetcher: Fetcher | None = None) -> None:
        self.library = library
        self.fetcher = fetcher or Fetcher()

    # -- release list -----------------------------------------------------
    @property
    def _cache(self) -> Path:
        return self.library.catalog_dir / "releases.json"

    async def refresh(self) -> list[Release]:
        raw = await self.fetcher.get_json(RELEASES_URL)
        if not isinstance(raw, list):
            raise FetchError("unexpected release list")
        releases = [r for r in (_release_from_api(x) for x in raw) if r is not None]
        self.library.catalog_dir.mkdir(parents=True, exist_ok=True)
        payload = {"fetched_at": time.time(), "releases": [asdict(r) for r in releases]}
        tmp = self._cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload))
        tmp.replace(self._cache)
        return releases

    def cached(self) -> tuple[float | None, list[Release]]:
        try:
            payload = json.loads(self._cache.read_text())
            return float(payload["fetched_at"]), [_release_from_cache(r) for r in payload["releases"]]
        except (OSError, ValueError, KeyError, TypeError):
            return None, []

    def release(self, tag: str) -> Release:
        for r in self.cached()[1]:
            if r.tag == tag:
                return r
        raise LibraryError(f"release {tag!r} is not in the cached list; refresh the online list first")

    def latest_stable(self, role: str = "companion") -> Release:
        stable = [r for r in self.cached()[1] if not r.prerelease and r.role == role]
        if not stable:
            raise LibraryError(f"no stable {role} release in the cached list; refresh the online list first")
        return max(stable, key=lambda r: r.published_at)

    # -- boards in a release ----------------------------------------------
    def _targets(self, rel: Release) -> dict[tuple[str, str], dict[str, Asset]]:
        """(board, variant) -> {"factory": asset, "update": asset} or {"uf2": asset}."""
        out: dict[tuple[str, str], dict[str, Asset]] = {}
        for a in rel.assets:
            m = ASSET_RE.match(a.name)
            if not m or m["ver"] != rel.version:
                continue
            role = "uf2" if m["ext"] == "uf2" else "factory" if m["merged"] else "update"
            out.setdefault((m["board"], _variant(m["variant"])), {})[role] = a
        return out

    async def boards(self, tag: str) -> list[dict[str, Any]]:
        rel = self.release(tag)
        entries = []
        for (board, variant), files in sorted(self._targets(rel).items(), key=lambda kv: kv[0][0].lower()):
            entries.append(
                {
                    "board": board,
                    "variant": variant,
                    "key": f"{board}:{variant}",
                    "name": f"{board.replace('_', ' ')} · {VARIANT_NAMES.get(variant, variant)}",
                    "platform": "uf2 (nRF52/RP2040)" if "uf2" in files else "esp32",
                    "variants": [variant],
                }
            )
        return entries

    # -- download ---------------------------------------------------------
    def _wanted(
        self, rel: Release, boards: list[str], variants: list[str] | None
    ) -> list[tuple[str, str, dict[str, Asset]]]:
        targets = self._targets(rel)
        wanted: list[tuple[str, str, dict[str, Asset]]] = []
        unknown = []
        for key in boards:
            board, _, variant = key.partition(":")
            if variant:
                pairs = [(board, variant)] if (board, variant) in targets else []
            else:
                pairs = [(b, v) for (b, v) in targets if b == board and (variants is None or v in variants)]
            if not pairs and not (variants and any(b == board for b, _ in targets)):
                unknown.append(key)
            wanted += [(b, v, targets[(b, v)]) for b, v in pairs]
        if unknown:
            raise LibraryError(f"not in {rel.tag}: {', '.join(unknown)}")
        return wanted

    async def download(
        self, tag: str, boards: list[str], variants: list[str] | None = None, progress: Progress | None = None
    ) -> list[Build]:
        rel = self.release(tag)
        built: list[Build] = []
        for board, variant, files in self._wanted(rel, boards, variants):
            if progress:
                progress(f"{board} {variant}", 0, None)
            with self.library.scratch("download") as work:
                staged: list[tuple[Path, str, int | None, str | None]] = []
                for role in ("factory", "update", "uf2"):
                    asset = files.get(role)
                    if asset is None:
                        continue
                    if asset.size > MAX_ASSET_BYTES or not FILE_NAME_RE.match(asset.name):
                        raise LibraryError(f"refusing asset {asset.name!r}")
                    path = work / asset.name
                    await self.fetcher.download(
                        asset.url,
                        path,
                        expected_sha256=asset.sha256,
                        expected_size=asset.size,
                        progress=_stage(progress, f"downloading {asset.name}"),
                    )
                    if role == "factory" and not is_full_esp_image(path):
                        raise LibraryError(f"{asset.name} has no partition table at 0x8000")
                    staged.append(
                        (
                            path,
                            role,
                            0 if role == "factory" else UPDATE_OFFSET if role == "update" else None,
                            None,
                        )
                    )
                platform = _platform(staged)
                built.append(
                    self.library.add(
                        board=board,
                        board_name=f"{board.replace('_', ' ')}",
                        version=rel.version,
                        variant=variant,
                        platform=platform,
                        method="uf2" if staged[0][1] == "uf2" else "esptool",
                        files=staged,
                        source={
                            "kind": "official",
                            "repo": REPO,
                            "release": rel.tag,
                            "release_url": rel.url,
                            "assets": [a.name for a in files.values()],
                            "urls": [a.url for a in files.values()],
                            "verified": "every file's sha256 matches the digest GitHub publishes for it"
                            if all(a.sha256 for a in files.values())
                            else "GitHub published no digest for some files; they are not verified",
                            "downloaded_at": time.time(),
                        },
                    )
                )
        if not built:
            raise LibraryError(f"none of the picked boards are in {tag}")
        return built

    def recommended_boards(self) -> list[str]:
        return list(RECOMMENDED)

    def recommended_sets(self) -> list[tuple[str, list[str], list[str] | None]]:
        sets: list[tuple[str, list[str], list[str] | None]] = []
        for role, variants in RECOMMENDED_VARIANTS.items():
            try:
                rel = self.latest_stable(role)
            except LibraryError:
                continue  # a role with no stable release yet is left out, not an error
            have = {b for b, _ in self._targets(rel)}
            sets.append((rel.tag, [b for b in RECOMMENDED if b in have], variants))
        if not sets:
            raise LibraryError("no stable releases in the cached list; refresh the online list first")
        return sets


def _platform(staged: list[tuple[Path, str, int | None, str | None]]) -> str:
    from .images import ImageError, esp_image, uf2_image

    path, role = staged[0][0], staged[0][1]
    try:
        if role == "uf2":
            family = uf2_image(path).family
            return "nrf52840" if family in ("unknown", "nrf52") else family
        return esp_image(path).chip
    except ImageError as exc:
        raise LibraryError(str(exc)) from exc


def _stage(progress: Progress | None, stage: str) -> Callable[[int, int | None], None] | None:
    if progress is None:
        return None
    report = progress

    def on_bytes(done: int, total: int | None) -> None:
        report(stage, done, total)

    return on_bytes


def import_groups(paths: list[Path]) -> list[dict[str, Any]]:
    """Group picked files into builds by their official names; others stand alone."""
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    singles: list[dict[str, Any]] = []
    for path in sorted(paths):
        m = ASSET_RE.match(path.name)
        if not m:
            if path.suffix.lower() != ".json":
                singles.append(
                    {"files": [(path, None, None, None)], "board": "", "version": "", "variant": "imported"}
                )
            continue
        key = (m["board"], _variant(m["variant"]), m["ver"])
        g = groups.setdefault(
            key,
            {
                "board": m["board"],
                "variant": key[1],
                "version": m["ver"],
                "files": [],
                "board_name": m["board"].replace("_", " "),
                "manifest": False,
            },
        )
        role = "uf2" if m["ext"] == "uf2" else "factory" if m["merged"] else "update"
        g["files"].append(
            (path, role, 0 if role == "factory" else UPDATE_OFFSET if role == "update" else None, None)
        )
    return list(groups.values()) + singles
