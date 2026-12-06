import pytest

from mcx.radio.base import ContactType, RadioError
from mcx.radio.meshcore_backend import (
    PUBLIC_CHANNEL_SECRET,
    MeshCoreSerialBackend,
    contact_from_payload,
    is_public_channel,
)


def test_public_channel_detected_by_key_or_name() -> None:
    assert PUBLIC_CHANNEL_SECRET.hex() == "8b3387e9c5cdea6ac9e5edbaa115cd72"
    assert is_public_channel("Anything", PUBLIC_CHANNEL_SECRET)
    assert is_public_channel(" public ", bytes(16))
    assert not is_public_channel("friends", bytes(range(16)))


def test_contact_from_payload() -> None:
    c = contact_from_payload(
        {
            "public_key": "ab" * 32,
            "adv_name": "rpt",
            "type": 2,
            "adv_lat": 40.1,
            "adv_lon": -75.2,
            "last_advert": 5,
            "out_path_len": -1,
            "out_path": "",
        }
    )
    assert c.type is ContactType.REPEATER and c.prefix == "ab" * 6 and c.out_path_len == -1


@pytest.mark.asyncio
async def test_connect_does_not_toggle_dtr(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: dict[str, object] = {}

    class FakeCX:
        def __init__(self, port, baudrate, cx_dly=0.2, rts=None, dtr=None):
            recorded["port"] = port
            recorded["rts"] = rts
            recorded["dtr"] = dtr

    class FakeMC:
        is_connected = False

        def __init__(self, cx, **kwargs):
            recorded["kwargs"] = kwargs

        async def connect(self):
            recorded["connect_calls"] = int(recorded.get("connect_calls", 0)) + 1
            return None

        async def disconnect(self):
            recorded["disconnected"] = True

        @classmethod
        async def create_serial(cls, *args, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("MeshCore.create_serial toggles DTR and must not be used")

    monkeypatch.setattr("mcx.radio.meshcore_backend.SerialConnection", FakeCX)
    monkeypatch.setattr("mcx.radio.meshcore_backend.MeshCore", FakeMC)
    backend = MeshCoreSerialBackend("/dev/ttyUSB0")
    with pytest.raises(RadioError, match="radio offline"):
        await backend.connect()
    assert recorded["dtr"] is False
    assert recorded["rts"] is False
    assert recorded["connect_calls"] == 1
    assert recorded.get("disconnected") is True
