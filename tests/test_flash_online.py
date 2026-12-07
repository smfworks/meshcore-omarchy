"""Official MeshCore release downloads: host allowlist, redirects, digests, the catalog. Fake HTTP only."""

from __future__ import annotations

from pathlib import Path

import pytest

from mcx.flash.catalog import Catalog, import_groups
from mcx.flash.fetch import Fetcher, FetchError, check_url
from mcx.flash.library import Library, LibraryError
from tests.fake_flash import COMMIT, TAG, VERSION, FakeTransport, dl, meshcore_files, meshcore_routes, sha256


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/meshcore-dev/MeshCore/releases",
        "https://evil.example.com/firmware.bin",
        "https://github.com.evil.example/x",
        "https://user:pw@github.com/x",
        "https://github.com:8443/x",
        "file:///etc/passwd",
    ],
)
def test_only_official_hosts_over_https(url: str) -> None:
    with pytest.raises(FetchError, match="refusing"):
        check_url(url)


async def test_every_redirect_hop_is_checked(tmp_path: Path) -> None:
    start = f"{dl(TAG)}/x.bin"
    transport = FakeTransport({start: (302, b"", {"Location": "https://evil.example.com/x.bin"})})
    with pytest.raises(FetchError, match=r"evil\.example\.com is not an official release host"):
        await Fetcher(transport).download(start, tmp_path / "x.bin", expected_sha256=None)
    assert transport.requested == [start] and not (tmp_path / "x.bin").exists()


async def test_checksum_mismatch_removes_only_the_new_file(tmp_path: Path) -> None:
    url = f"{dl(TAG)}/x.bin"
    transport = FakeTransport({url: (200, b"payload", {})})
    with pytest.raises(FetchError, match="sha256"):
        await Fetcher(transport).download(url, tmp_path / "x.bin", expected_sha256=sha256(b"other"))
    assert not (tmp_path / "x.bin").exists()
    keep = tmp_path / "keep.bin"
    keep.write_bytes(b"already here")
    with pytest.raises(FileExistsError):
        await Fetcher(transport).download(url, keep, expected_sha256=None)
    assert keep.read_bytes() == b"already here"


@pytest.fixture
def lib(tmp_path: Path) -> Library:
    library = Library(tmp_path / "firmware", "mcx")
    library.ensure()
    return library


async def test_release_list_keeps_only_firmware_roles(lib: Library) -> None:
    cat = Catalog(lib, Fetcher(FakeTransport(meshcore_routes())))
    releases = await cat.refresh()
    assert [r.tag for r in releases] == [TAG, f"repeater-v{VERSION}"]
    assert cat.latest_stable("companion").tag == TAG and cat.latest_stable("repeater").role == "repeater"
    with pytest.raises(LibraryError, match="room-server"):
        cat.latest_stable("room-server")


async def test_boards_are_parsed_from_official_names(lib: Library) -> None:
    cat = Catalog(lib, Fetcher(FakeTransport(meshcore_routes())))
    await cat.refresh()
    keys = {b["key"]: b["platform"] for b in await cat.boards(TAG)}
    assert keys == {
        "Heltec_v3:companion_radio_ble": "esp32",
        "Heltec_v3:companion_radio_usb": "esp32",
        "RAK_4631:companion_radio_ble": "uf2 (nRF52/RP2040)",
        "RAK_4631:companion_radio_usb": "uf2 (nRF52/RP2040)",
        "Heltec_t114_without_display:companion_radio_ble": "uf2 (nRF52/RP2040)",
        "Station_G2:companion_radio_usb": "esp32",
    }
    rep = {b["key"] for b in await cat.boards(f"repeater-v{VERSION}")}
    assert "Tbeam_SX1262:repeater" in rep, "a capital-R Repeater asset is the same role"


async def test_downloads_are_verified_and_placed_at_the_right_offsets(lib: Library) -> None:
    transport = FakeTransport(meshcore_routes())
    cat = Catalog(lib, Fetcher(transport))
    await cat.refresh()
    builds = await cat.download(TAG, ["Heltec_v3:companion_radio_ble", "RAK_4631:companion_radio_usb"])
    heltec, rak = builds
    assert (heltec.board, heltec.variant, heltec.method, heltec.platform) == (
        "Heltec_v3",
        "companion_radio_ble",
        "esptool",
        "esp32s3",
    )
    assert {f.role: f.offset for f in heltec.files} == {"factory": 0, "update": 0x10000}
    assert (rak.method, rak.platform, [f.role for f in rak.files]) == ("uf2", "nrf52840", ["uf2"])
    assert heltec.source["kind"] == "official" and "sha256 matches" in heltec.source["verified"]
    assert not any(u.endswith(".zip") for u in transport.requested), "DFU packages are never fetched"
    for b in builds:
        assert lib.verify(b) == []
    assert not any(lib.tmp_dir.iterdir()), "scratch space must be cleaned up"
    assert all(u.startswith("https://") for u in transport.requested)


async def test_a_board_without_a_variant_downloads_every_matching_variant(lib: Library) -> None:
    cat = Catalog(lib, Fetcher(FakeTransport(meshcore_routes())))
    await cat.refresh()
    builds = await cat.download(TAG, ["RAK_4631"], ["companion_radio_ble"])
    assert [(b.board, b.variant) for b in builds] == [("RAK_4631", "companion_radio_ble")]
    with pytest.raises(LibraryError, match="none of the picked boards"):
        await cat.download(TAG, ["Station_G2"], ["companion_radio_ble"])  # a USB-only board


async def test_catalog_works_offline_from_its_cache(lib: Library) -> None:
    await Catalog(lib, Fetcher(FakeTransport(meshcore_routes()))).refresh()
    offline = Catalog(lib, Fetcher(FakeTransport({})))
    assert offline.latest_stable().tag == TAG
    assert "Heltec_v3:companion_radio_ble" in {b["key"] for b in await offline.boards(TAG)}
    assert [t for t, _, _ in offline.recommended_sets()] == [TAG, f"repeater-v{VERSION}"]


async def test_tampered_asset_is_refused_and_nothing_is_added(lib: Library) -> None:
    bad = f"Heltec_v3_companion_radio_ble-v{VERSION}-{COMMIT}-merged.bin"
    cat = Catalog(lib, Fetcher(FakeTransport(meshcore_routes(tamper=bad))))
    await cat.refresh()
    with pytest.raises(FetchError, match="sha256"):
        await cat.download(TAG, ["Heltec_v3:companion_radio_ble"])
    assert lib.builds() == [] and not any(lib.tmp_dir.iterdir())


async def test_unknown_board_or_release_is_refused(lib: Library) -> None:
    cat = Catalog(lib, Fetcher(FakeTransport(meshcore_routes())))
    with pytest.raises(LibraryError, match="refresh"):
        await cat.download(TAG, ["Heltec_v3"])
    await cat.refresh()
    with pytest.raises(LibraryError, match="not in"):
        await cat.download(TAG, ["Not_A_Board:companion_radio_ble"])
    with pytest.raises(LibraryError, match="not in"):
        await cat.download(TAG, ["Station_G2:companion_radio_ble"])


def test_import_groups_official_files_by_board_and_role(tmp_path: Path) -> None:
    for name, data in meshcore_files().items():
        (tmp_path / name).write_bytes(data)
    groups = import_groups(sorted(tmp_path.iterdir()))
    (g,) = [g for g in groups if (g["board"], g["variant"]) == ("Heltec_v3", "companion_radio_ble")]
    assert {role: offset for _, role, offset, _ in g["files"]} == {"factory": 0, "update": 0x10000}
    assert g["version"] == VERSION
    t114 = [g for g in groups if g["board"] == "Heltec_t114_without_display"]
    assert len(t114) == 1 and t114[0]["files"][0][1] == "uf2"
    loose = [g for g in groups if g["variant"] == "imported"]
    assert sorted(f[0].name for g in loose for f in g["files"]) == sorted(
        n for n in meshcore_files() if n.endswith((".zip", ".md"))
    ), "files the catalog does not know stay as single files for the content check"
