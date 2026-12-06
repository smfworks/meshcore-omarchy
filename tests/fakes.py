"""Test doubles. Only tests import this module; nothing in src/ does."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mcx.radio.base import (
    Channel,
    Contact,
    ContactType,
    DeviceInfo,
    EventHandler,
    EventKind,
    RadioEvent,
    RadioSettings,
    SelfInfo,
    SendResult,
)

ALICE = "a1" * 32
BOB = "b2" * 32
REPEATER = "c3" * 32


def contact(key: str, name: str, type_: ContactType = ContactType.CHAT, hops: int = 1) -> Contact:
    return Contact(key, name, type_, 40.0, -75.0, 1_700_000_000, hops)


@dataclass
class FakeRadio:
    """Records every call; transmitting calls land in ``sent``."""

    name: str = "fake"
    contacts_list: list[Contact] = field(
        default_factory=lambda: [contact(ALICE, "alice"), contact(BOB, "bob")]
    )
    channel_list: list[Channel] = field(
        default_factory=lambda: [
            Channel(0, "Public", "11", True),
            Channel(1, "friends", "42", False),
            Channel(2, "Shared", "99", True),  # public key under a different name
        ]
    )
    sent: list[tuple[str, Any]] = field(default_factory=list)
    clock_set: list[int] = field(default_factory=list)
    is_connected: bool = False
    handlers: list[EventHandler] = field(default_factory=list)
    ack_next: bool = True

    def subscribe(self, handler: EventHandler) -> None:
        self.handlers.append(handler)

    async def emit(self, kind: EventKind, **data: Any) -> None:
        for h in self.handlers:
            await h(RadioEvent(kind, data))

    async def connect(self) -> DeviceInfo:
        self.is_connected = True
        return DeviceInfo("Fake V3", "v0", "today", 14, 350, 40)

    async def disconnect(self) -> None:
        self.is_connected = False

    @property
    def connected(self) -> bool:
        return self.is_connected

    async def self_info(self) -> SelfInfo:
        return SelfInfo("tester", "ff" * 32, 0.0, 0.0, RadioSettings(910.525, 62.5, 7, 5, 22), 22)

    async def contacts(self) -> list[Contact]:
        return list(self.contacts_list)

    async def channels(self) -> list[Channel]:
        return list(self.channel_list)

    async def sync_clock(self, epoch: int) -> None:
        self.clock_set.append(epoch)

    async def set_radio(self, freq_mhz: float, bw_khz: float, sf: int, cr: int) -> None:
        self.sent.append(("set_radio", (freq_mhz, bw_khz, sf, cr)))

    async def set_tx_power(self, dbm: int) -> None: ...

    async def set_name(self, name: str) -> None: ...

    async def set_location(self, lat: float, lon: float) -> None: ...

    async def add_contact(self, record: dict[str, Any]) -> None:
        self.contacts_list.append(contact(record["public_key"], record.get("adv_name", "")))

    async def remove_contact(self, public_key: str) -> None: ...

    async def reset_path(self, public_key: str) -> None:
        self.sent.append(("reset_path", public_key))

    async def stats(self) -> dict[str, Any]:
        return {"battery": {"level": 3700}, "radio": {"noise_floor": -118, "tx_air_secs": 0}}

    async def send_dm(self, public_key: str, text: str, attempt: int, timestamp: int) -> SendResult:
        self.sent.append(("dm", (public_key, text, attempt)))
        code = f"{len(self.sent):08x}"
        if self.ack_next:
            await self.emit(EventKind.ACK, code=code)
        return SendResult(ok=True, expected_ack=code, timeout_s=0.01)

    async def send_channel(self, index: int, text: str, timestamp: int) -> SendResult:
        self.sent.append(("channel", (index, text)))
        return SendResult(ok=True, flood=True)

    async def send_advert(self, flood: bool) -> None:
        self.sent.append(("advert", flood))

    async def login(self, public_key: str, password: str) -> dict[str, Any]:
        self.sent.append(("login", public_key))
        return {"ok": password == "right", "is_admin": password == "right"}

    async def logout(self, public_key: str) -> None:
        self.sent.append(("logout", public_key))

    async def request_status(self, public_key: str) -> dict[str, Any]:
        self.sent.append(("status", public_key))
        return {"uptime": 10}

    async def request_telemetry(self, public_key: str) -> dict[str, Any]:
        return {"lpp": []}

    async def request_neighbours(self, public_key: str) -> dict[str, Any]:
        return {"neighbours": []}

    async def discover_path(self, public_key: str) -> dict[str, Any]:
        return {"out_path": "c3"}

    async def trace(self, path: str) -> dict[str, Any]:
        self.sent.append(("trace", path))
        return {"path": path}


@dataclass
class FakeModel:
    reply: str = "Sunny and 20 C."
    calls: list[tuple[str, str]] = field(default_factory=list)
    fail: Exception | None = None

    async def complete(self, system: str, user: str, max_tokens: int | None = None) -> str:
        self.calls.append((system, user))
        if self.fail:
            raise self.fail
        return self.reply
