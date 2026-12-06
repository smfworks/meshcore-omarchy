"""LoRa time-on-air estimates and the hourly airtime governor.

Time on air follows the Semtech SX126x datasheet formula (explicit header,
CRC on). MeshCore's ``cr`` setting is the denominator of the coding rate
(5 means 4/5).
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

PREAMBLE_SYMBOLS = 16  # MeshCore radios use a 16-symbol preamble
AES_BLOCK = 16


def time_on_air(
    payload_bytes: int, sf: int, bw_khz: float, cr: int, preamble: int = PREAMBLE_SYMBOLS
) -> float:
    """Seconds on air for one LoRa packet of ``payload_bytes``."""
    if not 5 <= sf <= 12:
        raise ValueError(f"spreading factor {sf} out of range")
    if not 5 <= cr <= 8:
        raise ValueError(f"coding rate 4/{cr} out of range")
    if bw_khz <= 0:
        raise ValueError("bandwidth must be positive")
    t_sym = float(1 << sf) / (bw_khz * 1000.0)
    low_dr = 1 if t_sym > 0.016 else 0
    cr_index = cr - 4
    numerator = 8 * payload_bytes - 4 * sf + 28 + 16
    denominator = 4 * (sf - 2 * low_dr)
    payload_symbols = 8 + max(math.ceil(numerator / denominator) * (cr_index + 4), 0)
    return (preamble + 4.25) * t_sym + payload_symbols * t_sym


def _padded(n: int) -> int:
    return math.ceil(n / AES_BLOCK) * AES_BLOCK


def dm_packet_bytes(text_bytes: int, path_len: int) -> int:
    """On-air size of a direct text message: header, path, hashes, MAC and
    AES-padded (timestamp + flags + text)."""
    flood_path = max(path_len, 0)
    return 1 + 1 + flood_path + 1 + 1 + 2 + _padded(4 + 1 + text_bytes)


def channel_packet_bytes(text_bytes: int, sender_name_bytes: int) -> int:
    """On-air size of a group text: the firmware prefixes "name: "."""
    return 1 + 1 + 1 + 2 + _padded(4 + 1 + sender_name_bytes + 2 + text_bytes)


@dataclass(frozen=True)
class Spend:
    at: float
    seconds: float
    source: str


class AirtimeGovernor:
    """Rolling one-hour airtime ledger.

    ``allow_bot`` refuses a bot transmission when everything this radio has
    sent in the last hour plus the new packet would exceed ``bot_fraction`` of
    the hour. Human-initiated sends are never refused here, but they count.
    Firmware ``tx_air_secs`` deltas are folded in by :meth:`reconcile`, so
    acks and path replies the firmware sends on its own are counted too.
    """

    WINDOW = 3600.0

    def __init__(self, bot_fraction: float = 0.01, clock: Callable[[], float] = time.monotonic) -> None:
        if not 0 < bot_fraction <= 0.1:
            raise ValueError("bot airtime fraction must be in (0, 0.1]")
        self.bot_fraction = bot_fraction
        self._clock = clock
        self._ledger: deque[Spend] = deque()
        self._last_fw_tx: float | None = None
        self._estimated_since_reconcile = 0.0

    @property
    def bot_budget_seconds(self) -> float:
        return self.WINDOW * self.bot_fraction

    def _trim(self) -> None:
        cutoff = self._clock() - self.WINDOW
        while self._ledger and self._ledger[0].at < cutoff:
            self._ledger.popleft()

    def used(self, source: str | None = None) -> float:
        self._trim()
        return sum(s.seconds for s in self._ledger if source is None or s.source == source)

    def allow_bot(self, seconds: float) -> bool:
        return self.used() + seconds <= self.bot_budget_seconds

    def record(self, seconds: float, source: str) -> None:
        self._ledger.append(Spend(self._clock(), seconds, source))
        self._estimated_since_reconcile += seconds

    def reconcile(self, firmware_tx_air_secs: float) -> float:
        """Fold in the firmware's cumulative TX seconds. Returns the extra
        seconds attributed to firmware-originated traffic."""
        extra = 0.0
        if self._last_fw_tx is not None:
            delta = firmware_tx_air_secs - self._last_fw_tx
            if delta < 0:  # radio rebooted; counter restarted
                delta = firmware_tx_air_secs
            extra = max(delta - self._estimated_since_reconcile, 0.0)
            if extra > 0:
                self._ledger.append(Spend(self._clock(), extra, "firmware"))
        self._last_fw_tx = firmware_tx_air_secs
        self._estimated_since_reconcile = 0.0
        return extra

    def snapshot(self) -> dict[str, float]:
        return {
            "window_s": self.WINDOW,
            "used_s": round(self.used(), 3),
            "bot_used_s": round(self.used("bot"), 3),
            "bot_budget_s": round(self.bot_budget_seconds, 3),
            "duty_pct": round(100.0 * self.used() / self.WINDOW, 3),
        }
