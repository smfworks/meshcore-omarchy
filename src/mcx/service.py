"""The mcx daemon core: owns the radio link, the store and the AI layer."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict
from typing import Any

from mcx import config as cfg
from mcx.ai.assist import Assistant
from mcx.ai.bot import Bot, Inbound
from mcx.ai.llm import ChatModel
from mcx.airtime import AirtimeGovernor, channel_packet_bytes, dm_packet_bytes, time_on_air
from mcx.config import list_candidate_ports
from mcx.db import Store
from mcx.paths import Paths
from mcx.radio.base import DeviceInfo, EventKind, RadioBackend, RadioError, RadioEvent, SelfInfo

log = logging.getLogger("mcx.service")

DM_MAX_BYTES = 150
CHANNEL_MAX_BYTES = 150
REQUEST_PACKET_BYTES = 48  # login/status/telemetry/path requests are small
DM_ATTEMPTS = 3
DIRECT_ATTEMPTS_BEFORE_FLOOD = 2


class SendError(ValueError):
    pass


class Service:
    min_ack_wait_s = 5.0

    def __init__(
        self,
        config: cfg.Config,
        paths: Paths,
        backend: RadioBackend,
        model: ChatModel,
        store: Store | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.paths = paths
        self.backend = backend
        self.store = store or Store(paths.db_file)
        self.clock = clock
        self.governor = AirtimeGovernor(config.bot.airtime_fraction)
        self.assistant = Assistant(model)
        self.bot = Bot(config.bot, model, self, self.governor, paths.state_dir / "bot-killed")
        self.device: DeviceInfo | None = None
        self.me: SelfInfo | None = None
        self.last_error = ""
        self.connected_at: float | None = None
        self.last_stats: dict[str, Any] = {}
        self.heard: dict[str, dict[str, Any]] = {}
        self._early_acks: dict[
            str, float
        ] = {}  # acks that beat their MSG_SENT reply  # adverts from nodes not yet in contacts
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stop = asyncio.Event()
        self._link_down = asyncio.Event()
        self.released_for = ""  # why the radio port is handed over (a flash job), "" when it is not
        self._resume = asyncio.Event()
        self._parked = asyncio.Event()
        backend.subscribe(self._on_event)

    # -- pub/sub for the web UI -------------------------------------------
    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def publish(self, kind: str, data: Any) -> None:
        event = {"type": kind, "data": data, "at": self.clock()}
        for q in list(self._subscribers):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            q.put_nowait(event)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- lifecycle ---------------------------------------------------------
    async def run(self) -> None:
        """Keep the daemon alive: if no USB companion is present, idle and retry."""
        backoff = 2.0
        attempts = 0
        last_log = ""
        last_ports = tuple(list_candidate_ports())
        while not self._stop.is_set():
            if self.released_for:
                await self._park()
                last_ports = ()
                continue
            try:
                await self._connect()
                backoff = 2.0
                attempts = 0
                last_log = ""
                stats_task = asyncio.create_task(self._stats_loop())
                stop_wait = asyncio.create_task(self._stop.wait())
                down_wait = asyncio.create_task(self._link_down.wait())
                await asyncio.wait({stop_wait, down_wait}, return_when=asyncio.FIRST_COMPLETED)
                for task in (stats_task, stop_wait, down_wait):
                    task.cancel()
            except (RadioError, cfg.ConfigError, OSError) as exc:
                self.last_error = self._radio_error_message(exc)
                attempts += 1
                if self.last_error != last_log or attempts == 1 or attempts % 10 == 0:
                    log.warning("radio offline: %s (retrying in %.0fs)", self.last_error, backoff)
                    last_log = self.last_error
                else:
                    log.debug("radio still offline: %s (retrying in %.0fs)", self.last_error, backoff)
                self.publish("status", self.status())
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                log.exception("radio link failed")
                self.publish("status", self.status())
            with contextlib.suppress(Exception):
                await self.backend.disconnect()
            self.connected_at = None
            if self._stop.is_set():
                break
            if self.released_for:
                continue
            woken = await self._wait_for_retry(backoff, last_ports)
            if woken is not None:
                last_ports = woken
                backoff = 2.0
                attempts = 0
            else:
                last_ports = tuple(list_candidate_ports())
                backoff = min(backoff * 2, 60.0)

    def _radio_error_message(self, exc: BaseException) -> str:
        text = str(exc)
        if "Errno 13" in text or isinstance(exc, PermissionError):
            return (
                "permission denied opening the radio: add yourself to the serial group "
                "(uucp or dialout) and log in again, or run ./install.sh --with-udev"
            )
        if text.startswith("radio offline"):
            return text
        return f"radio offline: {text}"

    async def _wait_for_retry(self, backoff: float, last_ports: tuple[str, ...]) -> tuple[str, ...] | None:
        """Wait up to backoff seconds, but return early if a serial device appears or changes."""
        deadline = self.clock() + backoff
        while not self._stop.is_set():
            remaining = deadline - self.clock()
            if remaining <= 0:
                return None
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=min(2.0, remaining))
            if self.released_for:
                return None
            ports = tuple(list_candidate_ports())
            if ports != last_ports:
                log.info("serial devices changed: %s -> %s", last_ports or "none", ports or "none")
                return ports
        return None

    async def _park(self) -> None:
        """Hold the radio closed while another tool (the flasher) uses the serial port."""
        self.connected_at = None
        self._parked.set()
        log.info("radio released: %s", self.released_for)
        self.publish("status", self.status())
        stop_wait = asyncio.create_task(self._stop.wait())
        resume_wait = asyncio.create_task(self._resume.wait())
        await asyncio.wait({stop_wait, resume_wait}, return_when=asyncio.FIRST_COMPLETED)
        for task in (stop_wait, resume_wait):
            task.cancel()
        self._parked.clear()
        log.info("radio resumed")

    @contextlib.asynccontextmanager
    async def radio_released(self, reason: str, timeout_s: float = 30.0) -> AsyncIterator[None]:
        """Close the radio link and keep it closed for the duration (used by flash jobs)."""
        if self.released_for:
            raise RuntimeError(f"the radio is already released ({self.released_for})")
        self.released_for = reason
        self._resume.clear()
        self._link_down.set()
        try:
            await asyncio.wait_for(self._parked.wait(), timeout_s)
        except TimeoutError:
            self.released_for = ""
            self._resume.set()
            raise RuntimeError("the radio connection did not let go of the serial port in time") from None
        try:
            yield
        finally:
            self.released_for = ""
            self._resume.set()
            self.publish("status", self.status())

    async def stop(self) -> None:
        self._stop.set()
        for task in list(self._tasks):
            task.cancel()
        with contextlib.suppress(Exception):
            await self.backend.disconnect()

    async def _connect(self) -> None:
        self._link_down.clear()
        self.device = await self.backend.connect()
        self.connected_at = self.clock()
        self.last_error = ""
        if self.config.radio.sync_clock:
            await self.backend.sync_clock(int(self.clock()))
        await self.refresh()
        log.info("connected: %s firmware %s", self.device.model, self.device.firmware)
        self.publish("status", self.status())

    async def refresh(self) -> None:
        self.me = await self.backend.self_info()
        self.bot.self_name = self.me.name
        self.store.sync_contacts(await self.backend.contacts())
        self.store.sync_channels(await self.backend.channels())
        self.publish("contacts", self.store.contacts())
        self.publish("channels", self.store.channels())

    async def _stats_loop(self) -> None:
        while True:
            try:
                stats = await self.backend.stats()
                self.last_stats = stats
                tx = stats.get("radio", {}).get("tx_air_secs")
                if tx is not None:
                    extra = self.governor.reconcile(float(tx))
                    if extra > 0:
                        self.store.add_airtime(extra, "firmware", "acks/path/adverts sent by firmware")
                self.store.add_stats(stats)
                self.publish("stats", self.status())
            except RadioError as exc:
                log.warning("stats poll failed: %s", exc)
            await asyncio.sleep(self.config.radio.stats_interval_s)

    # -- inbound -------------------------------------------------------------
    async def _on_event(self, event: RadioEvent) -> None:
        d = event.data
        if event.kind == EventKind.DISCONNECTED:
            self.last_error = "radio disconnected"
            self._link_down.set()
        elif event.kind == EventKind.DM:
            await self._on_dm(d)
        elif event.kind == EventKind.CHANNEL_MESSAGE:
            await self._on_channel(d)
        elif event.kind == EventKind.ACK:
            code = str(d.get("code", ""))
            msg_id = self.store.ack(code)
            if msg_id is not None:
                self.publish("message", self.store.message(msg_id))
            else:
                cutoff = time.monotonic() - 120
                self._early_acks = {c: t for c, t in self._early_acks.items() if t > cutoff}
                self._early_acks[code] = time.monotonic()
        elif event.kind in (EventKind.ADVERT, EventKind.PATH_UPDATED):
            self._spawn(self._after_advert(str(d.get("public_key", "")), event.kind))
        elif event.kind == EventKind.CONTACT_UPDATED:
            key = str(d.get("public_key", ""))
            self.heard[key] = d
            self.store.add_advert(
                key,
                str(d.get("adv_name", "")),
                str(d.get("type", "")),
                float(d.get("adv_lat", 0.0)),
                float(d.get("adv_lon", 0.0)),
            )
            self.publish("heard", self.heard_nodes())
        elif event.kind == EventKind.RX_LOG:
            snr, rssi = d.get("snr", d.get("SNR")), d.get("rssi", d.get("RSSI"))
            size = len(str(d.get("payload", ""))) // 2
            self.store.add_rx(_num(snr), _num(rssi), size)
        elif event.kind == EventKind.TELEMETRY_PUSH:
            self.store.add_telemetry(str(d.get("pubkey_prefix", "")), "push", d)

    async def _after_advert(self, key: str, kind: EventKind) -> None:
        try:
            self.store.sync_contacts(await self.backend.contacts())
        except RadioError as exc:
            log.warning("contact refresh failed: %s", exc)
            return
        if kind == EventKind.ADVERT:
            row = next((c for c in self.store.contacts() if c["public_key"] == key), None)
            if row:
                self.store.add_advert(key, row["name"], row["type"], row["lat"], row["lon"])
        self.publish("contacts", self.store.contacts())

    async def _on_dm(self, d: dict[str, Any]) -> None:
        prefix = str(d.get("pubkey_prefix", ""))
        text = str(d.get("text", ""))
        sender_ts = int(d.get("sender_timestamp", 0))
        contact = self.store.contact_by_prefix(prefix) if prefix else None
        peer = contact["public_key"] if contact else prefix
        msg_id = self.store.add_message(
            kind="dm",
            direction="in",
            peer=peer,
            sender=contact["name"] if contact else prefix,
            text=text,
            sender_ts=sender_ts,
            snr=_num(d.get("SNR")),
            rssi=_num(d.get("RSSI")),
            path_len=d.get("path_len"),
            status="received",
            dedupe=_dedupe("dm", prefix, sender_ts, text),
        )
        if msg_id is None:
            return
        self.publish("message", self.store.message(msg_id))
        self._spawn(self.bot.handle(Inbound("dm", peer, text, contact["name"] if contact else prefix)))

    async def _on_channel(self, d: dict[str, Any]) -> None:
        idx = int(d.get("channel_idx", 0))
        text = str(d.get("text", ""))
        sender_ts = int(d.get("sender_timestamp", 0))
        sender, sep, _ = text.partition(": ")
        msg_id = self.store.add_message(
            kind="channel",
            direction="in",
            peer=str(idx),
            sender=sender if sep else "",
            text=text,
            sender_ts=sender_ts,
            snr=_num(d.get("SNR")),
            rssi=_num(d.get("RSSI")),
            path_len=d.get("path_len"),
            status="received",
            dedupe=_dedupe("ch", str(idx), sender_ts, text),
        )
        if msg_id is None:
            return
        self.publish("message", self.store.message(msg_id))
        self._spawn(self.bot.handle(Inbound("channel", str(idx), text, sender if sep else "")))

    # -- outbound ----------------------------------------------------------
    def _radio_params(self) -> tuple[int, float, int]:
        if self.me is None:
            raise SendError("radio not connected")
        r = self.me.radio
        return r.sf, r.bw_khz, r.cr

    def _toa(self, size: int) -> float:
        sf, bw, cr = self._radio_params()
        return time_on_air(size, sf, bw, cr)

    def channel_info(self, index: int) -> dict[str, Any] | None:
        return self.store.channel(index)

    def audit(self, action: str, outcome: str, peer: str = "", detail: str = "") -> None:
        self.store.audit(action, outcome, peer, detail)
        self.publish("audit", {"action": action, "outcome": outcome, "peer": peer})

    def max_text_bytes(self, kind: str) -> int:
        if kind == "dm":
            return DM_MAX_BYTES
        name_len = len((self.me.name if self.me else "").encode("utf-8"))
        return min(CHANNEL_MAX_BYTES, 160 - name_len - 2)

    def estimate_airtime(self, kind: str, peer: str, text: str) -> float:
        size = len(text.encode("utf-8"))
        if kind == "dm":
            contact = self.store.contact_by_prefix(peer)
            path_len = int(contact["out_path_len"]) if contact else -1
            return self._toa(dm_packet_bytes(size, path_len))
        name_len = len((self.me.name if self.me else "").encode("utf-8"))
        return self._toa(channel_packet_bytes(size, name_len))

    def _spend(self, seconds: float, source: str, what: str) -> None:
        self.governor.record(seconds, source)
        self.store.add_airtime(seconds, source, what)

    async def send_text(self, kind: str, peer: str, text: str, source: str = "user") -> dict[str, Any]:
        text = text.strip()
        if not text:
            raise SendError("message is empty")
        if "\n" in text:
            raise SendError("messages are a single line")
        limit = self.max_text_bytes(kind)
        if len(text.encode("utf-8")) > limit:
            raise SendError(f"message is longer than {limit} bytes")
        if source == "bot" and not text.startswith(self.config.bot.tag):
            raise SendError("bot messages must carry the ai tag")
        if not self.backend.connected:
            raise SendError("radio offline: no USB companion is connected")
        now = int(self.clock())
        if kind == "dm":
            contact = self.store.contact_by_prefix(peer)
            if contact is None:
                raise SendError("unknown contact")
            key = contact["public_key"]
            seconds = self.estimate_airtime("dm", key, text)
            msg_id = self.store.add_message(
                kind="dm",
                direction="out",
                peer=key,
                sender=self.me.name if self.me else "",
                text=text,
                sender_ts=now,
                status="pending",
                ai=int(source == "bot"),
            )
            assert msg_id is not None
            self._spawn(self._deliver_dm(msg_id, key, text, now, seconds, source))
            return self.store.message(msg_id) or {}
        if kind == "channel":
            idx = int(peer)
            info = self.store.channel(idx)
            if info is None:
                raise SendError("unknown channel")
            if source == "bot" and info["is_public"]:
                raise SendError("the bot never transmits on the Public channel")
            seconds = self.estimate_airtime("channel", peer, text)
            result = await self.backend.send_channel(idx, text, now)
            if not result.ok:
                raise SendError(f"radio refused: {result.error}")
            self._spend(seconds, source, f"channel {idx}")
            msg_id = self.store.add_message(
                kind="channel",
                direction="out",
                peer=str(idx),
                sender=self.me.name if self.me else "",
                text=f"{self.me.name if self.me else ''}: {text}",
                sender_ts=now,
                status="sent",
                ai=int(source == "bot"),
            )
            msg = self.store.message(msg_id) if msg_id else None
            self.publish("message", msg)
            return msg or {}
        raise SendError(f"unknown message kind {kind!r}")

    async def _deliver_dm(
        self, msg_id: int, key: str, text: str, ts: int, seconds: float, source: str
    ) -> None:
        for attempt in range(DM_ATTEMPTS):
            if attempt == DIRECT_ATTEMPTS_BEFORE_FLOOD:
                with contextlib.suppress(RadioError):
                    await self.backend.reset_path(key)
            try:
                result = await self.backend.send_dm(key, text, attempt, ts)
            except RadioError as exc:
                result = None
                self.last_error = str(exc)
            if result is None or not result.ok:
                break
            self._spend(seconds, source, f"dm attempt {attempt + 1}")
            self.store.set_message_status(msg_id, "sent", result.expected_ack)
            if self._early_acks.pop(result.expected_ack, None) is not None:
                self.store.set_message_status(msg_id, "acked")
            self.publish("message", self.store.message(msg_id))
            deadline = time.monotonic() + max(result.timeout_s * 1.2, self.min_ack_wait_s)
            while time.monotonic() < deadline:
                msg = self.store.message(msg_id)
                if msg and msg["status"] == "acked":
                    return
                await asyncio.sleep(0.5)
        self.store.set_message_status(msg_id, "failed")
        self.publish("message", self.store.message(msg_id))

    async def _request(self, what: str, call: Any, *args: Any) -> Any:
        if not self.backend.connected:
            raise SendError("radio offline: no USB companion is connected")
        self._spend(self._toa(REQUEST_PACKET_BYTES), "user", what)
        return await call(*args)

    async def login(self, key: str, password: str) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("login", self.backend.login, key, password)
        return result

    async def logout(self, key: str) -> None:
        await self._request("logout", self.backend.logout, key)

    async def node_request(self, kind: str, key: str) -> dict[str, Any]:
        calls = {
            "status": self.backend.request_status,
            "telemetry": self.backend.request_telemetry,
            "neighbours": self.backend.request_neighbours,
            "path": self.backend.discover_path,
        }
        if kind not in calls:
            raise SendError(f"unknown request {kind!r}")
        result: dict[str, Any] = await self._request(kind, calls[kind], key)
        self.store.add_telemetry(key, kind, result)
        if kind == "path":
            self._spawn(self._after_advert(key, EventKind.PATH_UPDATED))
        return result

    async def trace(self, path: str) -> dict[str, Any]:
        result: dict[str, Any] = await self._request("trace", self.backend.trace, path)
        return result

    async def advert(self, flood: bool) -> None:
        await self._request("advert", self.backend.send_advert, flood)

    async def add_heard(self, key: str) -> None:
        record = self.heard.get(key)
        if record is None:
            raise SendError("no recent advert from that node")
        await self.backend.add_contact(record)
        self.heard.pop(key, None)
        self.store.sync_contacts(await self.backend.contacts())
        self.publish("contacts", self.store.contacts())

    def heard_nodes(self) -> list[dict[str, Any]]:
        return [
            {
                "public_key": k,
                "name": v.get("adv_name", ""),
                "type": v.get("type", 0),
                "lat": v.get("adv_lat", 0.0),
                "lon": v.get("adv_lon", 0.0),
                "last_advert": v.get("last_advert", 0),
            }
            for k, v in self.heard.items()
        ]

    # -- config ----------------------------------------------------------------
    def update_bot(self, **changes: Any) -> cfg.BotConfig:
        new = cfg.with_bot(self.config, **changes)
        cfg.save(self.paths.config_file, new)
        self.config = new
        self.bot.update_config(new.bot)
        self.audit("config", "bot updated", detail=", ".join(sorted(changes)))
        return new.bot

    # -- status ----------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        radio = self.last_stats.get("radio", {})
        battery = self.last_stats.get("battery", {})
        since = self.clock() - 3600
        return {
            "connected": self.backend.connected,
            "connected_at": self.connected_at,
            "last_error": self.last_error,
            "released_for": self.released_for,
            "device": asdict(self.device) if self.device else None,
            "self": _public_self(self.me),
            "battery_mv": battery.get("level"),
            "radio_clock": self.last_stats.get("clock", {}).get("time"),
            "noise_floor": radio.get("noise_floor"),
            "last_rssi": radio.get("last_rssi"),
            "last_snr": radio.get("last_snr"),
            "airtime": self.governor.snapshot(),
            "rx_last_hour": self.store.rx_summary(since),
            "contacts": len(self.store.contacts()),
            "unread_hint": len(self.store.recent_inbound(since)),
            "bot": {
                "enabled": self.config.bot.enabled,
                "active": self.bot.active,
                "killed": self.bot.kill_file.exists(),
                "allow_contacts": list(self.config.bot.allow_contacts),
                "allow_channels": list(self.config.bot.allow_channels),
                "trigger": self.config.bot.trigger,
                "tag": self.config.bot.tag,
            },
        }


def _public_self(me: SelfInfo | None) -> dict[str, Any] | None:
    if me is None:
        return None
    data = asdict(me)
    data["public_key_prefix"] = me.public_key[:12]
    data.pop("public_key")
    return data


def _num(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _dedupe(kind: str, peer: str, ts: int, text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return f"{kind}:{peer}:{ts}:{digest}"
