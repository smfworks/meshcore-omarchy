from __future__ import annotations

import asyncio

import pytest

from mcx import config as cfg
from mcx.paths import Paths
from mcx.radio.base import EventKind, RadioError
from mcx.service import SendError, Service
from tests.fakes import ALICE, FakeModel, FakeRadio


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0.01)


async def test_connect_syncs_clock_and_reads_radio(service: Service, radio: FakeRadio) -> None:
    assert len(radio.clock_set) == 1
    assert {c["name"] for c in service.store.contacts()} == {"alice", "bob"}
    public = [c for c in service.store.channels() if c["is_public"]]
    assert {c["name"] for c in public} == {"Public", "Shared"}
    assert radio.sent == []  # connecting transmits nothing


async def test_inbound_dm_is_stored_once(service: Service, radio: FakeRadio) -> None:
    payload = {"pubkey_prefix": ALICE[:12], "text": "hi", "sender_timestamp": 5, "SNR": 7.5}
    await radio.emit(EventKind.DM, **payload)
    await radio.emit(EventKind.DM, **payload)  # duplicate delivery
    msgs = service.store.messages("dm", ALICE)
    assert len(msgs) == 1
    assert msgs[0]["sender"] == "alice" and msgs[0]["snr"] == 7.5


async def test_dm_send_is_acked_and_counted(service: Service, radio: FakeRadio) -> None:
    msg = await service.send_text("dm", ALICE[:12], "hello alice")
    await settle()
    stored = service.store.message(msg["id"])
    assert stored is not None and stored["status"] == "acked"
    assert radio.sent[0] == ("dm", (ALICE, "hello alice", 0))
    assert service.governor.used("user") > 0


async def test_dm_retries_then_floods_then_fails(service: Service, radio: FakeRadio) -> None:
    radio.ack_next = False
    service.min_ack_wait_s = 0.05
    msg = await service.send_text("dm", ALICE, "anyone?")
    for _ in range(200):
        await asyncio.sleep(0.05)
        if (service.store.message(msg["id"]) or {}).get("status") == "failed":
            break
    attempts = [s for s in radio.sent if s[0] == "dm"]
    assert [a[1][2] for a in attempts] == [0, 1, 2]
    assert ("reset_path", ALICE) in radio.sent
    assert (service.store.message(msg["id"]) or {})["status"] == "failed"


async def test_bot_can_never_send_on_public_channel(service: Service, radio: FakeRadio) -> None:
    for idx in ("0", "2"):
        with pytest.raises(SendError, match="Public"):
            await service.send_text("channel", idx, "[ai] hi", source="bot")
    assert radio.sent == []


async def test_bot_messages_must_carry_tag(service: Service) -> None:
    with pytest.raises(SendError, match="tag"):
        await service.send_text("channel", "1", "untagged", source="bot")


async def test_length_and_shape_limits(service: Service) -> None:
    with pytest.raises(SendError, match="longer"):
        await service.send_text("dm", ALICE, "x" * 151)
    with pytest.raises(SendError, match="single line"):
        await service.send_text("dm", ALICE, "a\nb")
    with pytest.raises(SendError, match="unknown contact"):
        await service.send_text("dm", "0000000000000000", "hi")


async def test_channel_send_records_outgoing(service: Service, radio: FakeRadio) -> None:
    msg = await service.send_text("channel", "1", "hello friends")
    assert radio.sent == [("channel", (1, "hello friends"))]
    assert msg["text"] == "tester: hello friends"


async def test_end_to_end_bot_reply_on_private_channel(service: Service, radio: FakeRadio) -> None:
    service.update_bot(enabled=True, allow_channels=("friends",))
    await radio.emit(EventKind.CHANNEL_MESSAGE, channel_idx=1, text="carol: @ai status?", sender_timestamp=9)
    await settle()
    sent = [s for s in radio.sent if s[0] == "channel"]
    assert len(sent) == 1 and sent[0][1][1].startswith("[ai] ")
    assert service.governor.used("bot") > 0


async def test_end_to_end_public_channel_stays_silent(service: Service, radio: FakeRadio) -> None:
    service.update_bot(enabled=True, allow_channels=("friends",))
    await radio.emit(EventKind.CHANNEL_MESSAGE, channel_idx=0, text="carol: @ai hello?", sender_timestamp=9)
    await settle()
    assert radio.sent == []


async def test_status_hides_full_public_key(service: Service) -> None:
    st = service.status()
    assert "public_key" not in st["self"]
    assert st["self"]["public_key_prefix"] == "ff" * 6


async def test_unknown_advert_lands_in_heard_and_can_be_added(service: Service, radio: FakeRadio) -> None:
    key = "d4" * 32
    await radio.emit(EventKind.CONTACT_UPDATED, public_key=key, adv_name="dave", adv_lat=1.0, adv_lon=2.0)
    assert [n["name"] for n in service.heard_nodes()] == ["dave"]
    await service.add_heard(key)
    assert service.heard_nodes() == []
    assert any(c["name"] == "dave" for c in service.store.contacts())


async def test_admin_requests_go_through_airtime_ledger(service: Service, radio: FakeRadio) -> None:
    before = service.governor.used()
    assert (await service.login(ALICE, "right"))["ok"]
    await service.node_request("status", ALICE)
    assert service.governor.used() > before
    with pytest.raises(SendError):
        await service.node_request("reboot", ALICE)


class _MissingRadio(FakeRadio):
    """Connect always fails, as when no USB companion is present."""

    def __init__(self) -> None:
        super().__init__()
        self.connect_calls = 0

    async def connect(self):  # type: ignore[override]
        self.connect_calls += 1
        raise RadioError("no MeshCore USB companion answered on the serial port")


async def test_service_stays_up_when_radio_is_missing(paths: Paths, model: FakeModel) -> None:
    radio = _MissingRadio()
    service = Service(cfg.Config().validate(), paths, radio, model)
    task = asyncio.create_task(service.run())
    try:
        for _ in range(30):
            await asyncio.sleep(0.02)
            if radio.connect_calls and service.last_error:
                break
        assert radio.connect_calls == 1  # backoff is 2s; must not busy-loop
        assert service.backend.connected is False
        assert "radio offline" in service.last_error
        assert service.status()["connected"] is False
        with pytest.raises(SendError, match="radio offline"):
            await service.send_text("channel", "1", "hi")
        draft = await service.assistant.draft([], "say we are packing up", 140)
        assert "packing" in draft.lower() or len(draft) > 0
    finally:
        await service.stop()
        await asyncio.wait_for(task, timeout=2)
        # A second connect must not have been issued in a tight loop after stop.
        assert radio.connect_calls <= 2
