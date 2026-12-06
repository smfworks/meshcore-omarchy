"""Protocol-neutral radio interface.

The daemon, web UI and AI layer depend only on these types, so a Meshtastic
backend can be added later without touching them. Every method that puts
energy on the air is listed in :data:`TRANSMITTING_METHODS`; the service
routes those through the airtime governor.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class ContactType(StrEnum):
    UNKNOWN = "unknown"
    CHAT = "chat"
    REPEATER = "repeater"
    ROOM = "room"
    SENSOR = "sensor"


@dataclass(frozen=True)
class RadioSettings:
    freq_mhz: float
    bw_khz: float
    sf: int
    cr: int
    tx_power_dbm: int


@dataclass(frozen=True)
class DeviceInfo:
    model: str
    firmware: str
    firmware_build: str
    protocol: int
    max_contacts: int
    max_channels: int


@dataclass(frozen=True)
class SelfInfo:
    name: str
    public_key: str
    lat: float
    lon: float
    radio: RadioSettings
    max_tx_power_dbm: int


@dataclass(frozen=True)
class Contact:
    public_key: str
    name: str
    type: ContactType
    lat: float
    lon: float
    last_advert: int
    out_path_len: int  # -1 means flood
    out_path: str = ""

    @property
    def prefix(self) -> str:
        return self.public_key[:12]


@dataclass(frozen=True)
class Channel:
    index: int
    name: str
    hash: str
    is_public: bool


@dataclass(frozen=True)
class SendResult:
    ok: bool
    expected_ack: str = ""
    timeout_s: float = 0.0
    flood: bool = False
    error: str = ""


class EventKind(StrEnum):
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    ADVERT = "advert"
    CONTACT_UPDATED = "contact_updated"
    PATH_UPDATED = "path_updated"
    DM = "dm"
    CHANNEL_MESSAGE = "channel_message"
    ACK = "ack"
    RX_LOG = "rx_log"
    TELEMETRY_PUSH = "telemetry_push"


@dataclass(frozen=True)
class RadioEvent:
    kind: EventKind
    data: dict[str, Any] = field(default_factory=dict)


EventHandler = Callable[[RadioEvent], Awaitable[None]]

TRANSMITTING_METHODS = frozenset(
    {
        "send_dm",
        "send_channel",
        "send_advert",
        "login",
        "logout",
        "request_status",
        "request_telemetry",
        "request_neighbours",
        "discover_path",
        "trace",
    }
)


class RadioBackend(Protocol):
    """What the daemon needs from a radio. Implementations must be safe to
    call concurrently (they serialise access to the link themselves)."""

    name: str

    def subscribe(self, handler: EventHandler) -> None: ...

    async def connect(self) -> DeviceInfo: ...

    async def disconnect(self) -> None: ...

    @property
    def connected(self) -> bool: ...

    async def self_info(self) -> SelfInfo: ...

    async def contacts(self) -> list[Contact]: ...

    async def channels(self) -> list[Channel]: ...

    async def sync_clock(self, epoch: int) -> None: ...

    async def set_radio(self, freq_mhz: float, bw_khz: float, sf: int, cr: int) -> None: ...

    async def set_tx_power(self, dbm: int) -> None: ...

    async def set_name(self, name: str) -> None: ...

    async def set_location(self, lat: float, lon: float) -> None: ...

    async def add_contact(self, record: dict[str, Any]) -> None: ...

    async def remove_contact(self, public_key: str) -> None: ...

    async def reset_path(self, public_key: str) -> None: ...

    async def stats(self) -> dict[str, Any]: ...

    # -- transmitting ------------------------------------------------------
    async def send_dm(self, public_key: str, text: str, attempt: int, timestamp: int) -> SendResult: ...

    async def send_channel(self, index: int, text: str, timestamp: int) -> SendResult: ...

    async def send_advert(self, flood: bool) -> None: ...

    async def login(self, public_key: str, password: str) -> dict[str, Any]: ...

    async def logout(self, public_key: str) -> None: ...

    async def request_status(self, public_key: str) -> dict[str, Any]: ...

    async def request_telemetry(self, public_key: str) -> dict[str, Any]: ...

    async def request_neighbours(self, public_key: str) -> dict[str, Any]: ...

    async def discover_path(self, public_key: str) -> dict[str, Any]: ...

    async def trace(self, path: str) -> dict[str, Any]: ...


class RadioError(RuntimeError):
    """A radio command failed or timed out."""
