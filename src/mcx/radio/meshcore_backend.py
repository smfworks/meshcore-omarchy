"""MeshCore companion radio over USB serial, using the official ``meshcore`` library."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
from typing import Any

from meshcore import EventType, MeshCore, SerialConnection

from mcx.config import ConfigError, list_candidate_ports, resolve_port
from mcx.radio.base import (
    Channel,
    Contact,
    ContactType,
    DeviceInfo,
    EventHandler,
    EventKind,
    RadioError,
    RadioEvent,
    RadioSettings,
    SelfInfo,
    SendResult,
)

log = logging.getLogger("mcx.radio")

# The firmware pre-configures channel 0 as "Public" with this well-known key
# (examples/companion_radio/MyMesh.cpp, PUBLIC_GROUP_PSK).
PUBLIC_CHANNEL_SECRET = base64.b64decode("izOH6cXN6mrJ5e26oRXNcg==")

_CONTACT_TYPES = {
    1: ContactType.CHAT,
    2: ContactType.REPEATER,
    3: ContactType.ROOM,
    4: ContactType.SENSOR,
}


def is_public_channel(name: str, secret: bytes) -> bool:
    """True for the mesh-wide Public channel, by key or by name."""
    return secret == PUBLIC_CHANNEL_SECRET or name.strip().lower() == "public"


def contact_from_payload(raw: dict[str, Any]) -> Contact:
    return Contact(
        public_key=str(raw["public_key"]),
        name=str(raw.get("adv_name", "")),
        type=_CONTACT_TYPES.get(int(raw.get("type", 0)), ContactType.UNKNOWN),
        lat=float(raw.get("adv_lat", 0.0)),
        lon=float(raw.get("adv_lon", 0.0)),
        last_advert=int(raw.get("last_advert", 0)),
        out_path_len=int(raw.get("out_path_len", -1)),
        out_path=str(raw.get("out_path", "")),
    )


def _ok(event: Any, what: str) -> Any:
    if event is None:
        raise RadioError(f"{what}: no response from radio")
    if getattr(event, "type", None) == EventType.ERROR:
        raise RadioError(f"{what}: radio returned an error ({event.payload})")
    return event


class MeshCoreSerialBackend:
    name = "meshcore"

    def __init__(self, port: str, baudrate: int = 115200, command_timeout: float = 10.0) -> None:
        self.port = port
        self.baudrate = baudrate
        self.command_timeout = command_timeout
        self._mc: MeshCore | None = None
        self._handlers: list[EventHandler] = []
        self._lock = asyncio.Lock()
        self._subs: list[Any] = []

    # -- plumbing ----------------------------------------------------------
    def subscribe(self, handler: EventHandler) -> None:
        self._handlers.append(handler)

    async def _emit(self, kind: EventKind, data: dict[str, Any]) -> None:
        event = RadioEvent(kind, data)
        for handler in list(self._handlers):
            try:
                await handler(event)
            except Exception:
                log.exception("radio event handler failed for %s", kind)

    @property
    def connected(self) -> bool:
        return self._mc is not None and bool(self._mc.is_connected)

    def _client(self) -> MeshCore:
        if self._mc is None or not self._mc.is_connected:
            raise RadioError("radio is not connected")
        return self._mc

    async def connect(self) -> DeviceInfo:
        # Probe without toggling DTR/RTS. MeshCore.create_serial inverts DTR when
        # a port does not answer, which would reset a BLE companion on the same UART.
        ports = list_candidate_ports() if self.port == "auto" else [resolve_port(self.port)]
        if not ports:
            raise ConfigError("radio offline: no USB serial device found (waiting for a companion radio)")
        for port in ports:
            try:
                return await self._connect_port(port)
            except (RadioError, TimeoutError, OSError) as exc:
                log.debug("no USB companion on %s: %s", port, exc)
        if len(ports) == 1:
            raise RadioError(
                "radio offline: no MeshCore USB companion answered on the serial port "
                "(BLE companion firmware has no USB protocol; waiting)"
            )
        raise RadioError(
            "radio offline: no MeshCore USB companion answered on any serial port "
            "(BLE companion firmware has no USB protocol; waiting)"
        )

    async def _connect_port(self, port: str) -> DeviceInfo:
        connection = SerialConnection(port, self.baudrate, cx_dly=0.1, rts=False, dtr=False)
        mc = MeshCore(
            connection,
            only_error=True,
            default_timeout=min(self.command_timeout, 3.0),
            auto_reconnect=False,
        )
        try:
            res = await mc.connect()
            if res is None:
                raise RadioError("no companion protocol")
            info = _ok(await mc.commands.send_device_query(), "device query").payload
            mc.default_timeout = self.command_timeout
            self._mc = mc
            self._wire_events(mc)
            await mc.ensure_contacts()
            await mc.start_auto_message_fetching()
            await self._emit(EventKind.CONNECTED, {"port": port})
            return DeviceInfo(
                model=str(info.get("model", "")),
                firmware=str(info.get("ver", "")),
                firmware_build=str(info.get("fw_build", "")),
                protocol=int(info.get("fw ver", 0)),
                max_contacts=int(info.get("max_contacts", 0)),
                max_channels=int(info.get("max_channels", 0)),
            )
        except BaseException:
            self._mc = None
            with contextlib.suppress(Exception):
                await mc.disconnect()
            raise

    def _wire_events(self, mc: MeshCore) -> None:
        async def on_dm(event: Any) -> None:
            await self._emit(EventKind.DM, dict(event.payload))

        async def on_channel(event: Any) -> None:
            await self._emit(EventKind.CHANNEL_MESSAGE, dict(event.payload))

        async def on_advert(event: Any) -> None:
            await self._emit(EventKind.ADVERT, {"public_key": event.payload.get("public_key", "")})

        async def on_new_contact(event: Any) -> None:
            await self._emit(EventKind.CONTACT_UPDATED, dict(event.payload))

        async def on_path(event: Any) -> None:
            await self._emit(EventKind.PATH_UPDATED, {"public_key": event.payload.get("public_key", "")})

        async def on_ack(event: Any) -> None:
            await self._emit(EventKind.ACK, dict(event.payload))

        async def on_rx_log(event: Any) -> None:
            payload = dict(event.payload)
            await self._emit(EventKind.RX_LOG, payload)

        async def on_push_telemetry(event: Any) -> None:
            await self._emit(EventKind.TELEMETRY_PUSH, dict(event.payload))

        async def on_disconnect(event: Any) -> None:
            await self._emit(EventKind.DISCONNECTED, {"reason": str(event.payload)})

        pairs = [
            (EventType.CONTACT_MSG_RECV, on_dm),
            (EventType.CHANNEL_MSG_RECV, on_channel),
            (EventType.ADVERTISEMENT, on_advert),
            (EventType.NEW_CONTACT, on_new_contact),
            (EventType.PATH_UPDATE, on_path),
            (EventType.ACK, on_ack),
            (EventType.RX_LOG_DATA, on_rx_log),
            (EventType.PUSHED_TELEMETRY, on_push_telemetry),
            (EventType.DISCONNECTED, on_disconnect),
        ]
        self._subs = [mc.subscribe(et, cb) for et, cb in pairs]

    async def disconnect(self) -> None:
        mc, self._mc = self._mc, None
        if mc is None:
            return
        for sub in self._subs:
            try:
                mc.unsubscribe(sub)
            except Exception:  # noqa: S110 - best effort on teardown
                pass
        self._subs = []
        try:
            await mc.stop_auto_message_fetching()
        except Exception:
            log.debug("stop_auto_message_fetching failed", exc_info=True)
        await mc.disconnect()

    # -- local (no RF) -----------------------------------------------------
    async def self_info(self) -> SelfInfo:
        async with self._lock:
            mc = self._client()
            _ok(await mc.commands.send_appstart(), "app start")
            si = mc.self_info or {}
        return SelfInfo(
            name=str(si.get("name", "")),
            public_key=str(si.get("public_key", "")),
            lat=float(si.get("adv_lat", 0.0)),
            lon=float(si.get("adv_lon", 0.0)),
            radio=RadioSettings(
                freq_mhz=float(si.get("radio_freq", 0.0)),
                bw_khz=float(si.get("radio_bw", 0.0)),
                sf=int(si.get("radio_sf", 0)),
                cr=int(si.get("radio_cr", 0)),
                tx_power_dbm=int(si.get("tx_power", 0)),
            ),
            max_tx_power_dbm=int(si.get("max_tx_power", 0)),
        )

    async def contacts(self) -> list[Contact]:
        async with self._lock:
            mc = self._client()
            event = _ok(await mc.commands.get_contacts(), "get contacts")
        raw = event.payload if isinstance(event.payload, dict) else {}
        return [contact_from_payload(c) for c in raw.values()]

    async def channels(self) -> list[Channel]:
        result: list[Channel] = []
        async with self._lock:
            mc = self._client()
            info = _ok(await mc.commands.send_device_query(), "device query").payload
            count = int(info.get("max_channels", 8)) or 8
            for index in range(count):
                event = await mc.commands.get_channel(index)
                if event is None or event.type == EventType.ERROR:
                    break
                payload = event.payload
                name = str(payload.get("channel_name", ""))
                secret = bytes(payload.get("channel_secret", b""))
                if not name and not any(secret):
                    continue
                if not name:
                    continue
                result.append(
                    Channel(
                        index=index,
                        name=name,
                        hash=str(payload.get("channel_hash", "")),
                        is_public=is_public_channel(name, secret),
                    )
                )
        return result

    async def sync_clock(self, epoch: int) -> None:
        async with self._lock:
            _ok(await self._client().commands.set_time(epoch), "set time")

    async def set_radio(self, freq_mhz: float, bw_khz: float, sf: int, cr: int) -> None:
        async with self._lock:
            _ok(await self._client().commands.set_radio(freq_mhz, bw_khz, sf, cr), "set radio")

    async def set_tx_power(self, dbm: int) -> None:
        async with self._lock:
            _ok(await self._client().commands.set_tx_power(dbm), "set tx power")

    async def set_name(self, name: str) -> None:
        async with self._lock:
            _ok(await self._client().commands.set_name(name), "set name")

    async def set_location(self, lat: float, lon: float) -> None:
        async with self._lock:
            _ok(await self._client().commands.set_coords(lat, lon), "set location")

    async def add_contact(self, record: dict[str, Any]) -> None:
        async with self._lock:
            _ok(await self._client().commands.add_contact(record), "add contact")

    async def remove_contact(self, public_key: str) -> None:
        async with self._lock:
            _ok(await self._client().commands.remove_contact(public_key), "remove contact")

    async def reset_path(self, public_key: str) -> None:
        async with self._lock:
            _ok(await self._client().commands.reset_path(public_key), "reset path")

    async def stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        async with self._lock:
            mc = self._client()
            for key, call in (
                ("battery", mc.commands.get_bat),
                ("radio", mc.commands.get_stats_radio),
                ("core", mc.commands.get_stats_core),
                ("packets", mc.commands.get_stats_packets),
                ("clock", mc.commands.get_time),
            ):
                event = await call()
                if event is not None and event.type != EventType.ERROR:
                    out[key] = dict(event.payload)
        return out

    # -- transmitting --------------------------------------------------------
    async def send_dm(self, public_key: str, text: str, attempt: int, timestamp: int) -> SendResult:
        async with self._lock:
            mc = self._client()
            event = await mc.commands.send_msg(public_key, text, timestamp=timestamp, attempt=attempt)
        if event is None or event.type == EventType.ERROR:
            return SendResult(ok=False, error=str(getattr(event, "payload", "no response")))
        payload = event.payload
        return SendResult(
            ok=True,
            expected_ack=bytes(payload["expected_ack"]).hex(),
            timeout_s=float(payload.get("suggested_timeout", 0)) / 1000.0,
            flood=int(payload.get("type", 0)) == 1,
        )

    async def send_channel(self, index: int, text: str, timestamp: int) -> SendResult:
        async with self._lock:
            event = await self._client().commands.send_chan_msg(index, text, timestamp=timestamp)
        if event is None or event.type == EventType.ERROR:
            return SendResult(ok=False, error=str(getattr(event, "payload", "no response")))
        return SendResult(ok=True, flood=True)

    async def send_advert(self, flood: bool) -> None:
        async with self._lock:
            _ok(await self._client().commands.send_advert(flood=flood), "send advert")

    async def login(self, public_key: str, password: str) -> dict[str, Any]:
        async with self._lock:
            event = await self._client().commands.send_login_sync(public_key, password)
        if event is None:
            return {"ok": False, "reason": "no reply"}
        if event.type == EventType.LOGIN_SUCCESS:
            payload = dict(event.payload)
            return {"ok": True, "is_admin": bool(payload.get("is_admin", False))}
        return {"ok": False, "reason": "rejected"}

    async def logout(self, public_key: str) -> None:
        async with self._lock:
            _ok(await self._client().commands.send_logout(public_key), "logout")

    async def _sync_request(self, what: str, call: Any, public_key: str) -> dict[str, Any]:
        async with self._lock:
            result = await call(public_key)
        if result is None:
            raise RadioError(f"{what}: no reply from node")
        if hasattr(result, "type"):
            if result.type == EventType.ERROR:
                raise RadioError(f"{what}: radio returned an error")
            result = result.payload
        return dict(result) if isinstance(result, dict) else {"value": result}

    async def request_status(self, public_key: str) -> dict[str, Any]:
        return await self._sync_request("status", self._client().commands.req_status_sync, public_key)

    async def request_telemetry(self, public_key: str) -> dict[str, Any]:
        return await self._sync_request("telemetry", self._client().commands.req_telemetry_sync, public_key)

    async def request_neighbours(self, public_key: str) -> dict[str, Any]:
        return await self._sync_request("neighbours", self._client().commands.req_neighbours_sync, public_key)

    async def discover_path(self, public_key: str) -> dict[str, Any]:
        return await self._sync_request(
            "path discovery", self._client().commands.send_path_discovery_sync, public_key
        )

    async def trace(self, path: str) -> dict[str, Any]:
        async with self._lock:
            mc = self._client()
            sent = _ok(await mc.commands.send_trace(path=path), "trace")
            tag = sent.payload.get("expected_ack")
            timeout = float(sent.payload.get("suggested_timeout", 8000)) / 800.0
            attrs = {"tag": int.from_bytes(tag, "little")} if isinstance(tag, (bytes, bytearray)) else None
            event = await mc.dispatcher.wait_for_event(
                EventType.TRACE_DATA, attribute_filters=attrs, timeout=max(timeout, 5.0)
            )
        if event is None:
            raise RadioError("trace: no reply")
        return dict(event.payload)
