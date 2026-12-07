"""mcx configuration (TOML at ``$XDG_CONFIG_HOME/mcx/config.toml``)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import tomli_w

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RadioConfig:
    port: str = "auto"
    baudrate: int = 115200
    command_timeout_s: float = 10.0
    sync_clock: bool = True
    stats_interval_s: int = 60


@dataclass(frozen=True)
class WebConfig:
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass(frozen=True)
class AIConfig:
    assist_enabled: bool = True
    endpoint: str = "http://127.0.0.1:8080/v1/chat/completions"
    model: str = "local"
    timeout_s: float = 25.0
    max_tokens: int = 256
    gpu_temp_limit_c: float = 85.0
    min_mem_available_gb: float = 12.4


@dataclass(frozen=True)
class BotConfig:
    enabled: bool = False
    trigger: str = "@ai"
    tag: str = "[ai]"
    allow_contacts: tuple[str, ...] = ()  # public-key prefixes (hex)
    allow_channels: tuple[str, ...] = ()  # channel names; never "Public"
    per_sender_limit: int = 3
    per_sender_window_s: int = 600
    per_channel_limit: int = 6
    per_channel_window_s: int = 3600
    global_limit: int = 12
    global_window_s: int = 3600
    airtime_fraction: float = 0.01
    max_reply_bytes: int = 120
    auto_disable_after_errors: int = 3


FLASH_BAUDS = (115200, 230400, 460800, 921600)


@dataclass(frozen=True)
class FlashConfig:
    # Firmware library; "" means $XDG_DATA_HOME/mcx/firmware. "~" is expanded.
    library_dir: str = ""
    baud: int = 460800
    # Serial devices the Flash page will never open (detect, back up or flash), e.g. a
    # companion radio you rely on. Use the /dev/serial/by-id/ path.
    protected_ports: tuple[str, ...] = ()

    def library_path(self, default: Path) -> Path:
        return Path(os.path.expanduser(self.library_dir)) if self.library_dir else default


@dataclass(frozen=True)
class Config:
    radio: RadioConfig = field(default_factory=RadioConfig)
    web: WebConfig = field(default_factory=WebConfig)
    ai: AIConfig = field(default_factory=AIConfig)
    bot: BotConfig = field(default_factory=BotConfig)
    flash: FlashConfig = field(default_factory=FlashConfig)

    def validate(self) -> Config:
        if self.web.host not in LOOPBACK_HOSTS:
            raise ConfigError("web.host must be a loopback address; mcx never listens on the network")
        parts = urlsplit(self.ai.endpoint)
        if parts.scheme != "http" or parts.hostname not in LOOPBACK_HOSTS:
            raise ConfigError("ai.endpoint must be plain http on 127.0.0.1 (local model only)")
        for name in self.bot.allow_channels:
            if name.strip().lower() == "public":
                raise ConfigError("the Public channel can never be on the bot allowlist")
        for prefix in self.bot.allow_contacts:
            if len(prefix) < 12 or any(c not in "0123456789abcdef" for c in prefix.lower()):
                raise ConfigError(f"bot.allow_contacts entry {prefix!r} must be >= 12 hex chars")
        if not self.bot.tag:
            raise ConfigError("bot.tag cannot be empty")
        if not 0 < self.bot.airtime_fraction <= 0.01:
            raise ConfigError("bot.airtime_fraction must be in (0, 0.01]")
        if not 16 <= self.bot.max_reply_bytes <= 140:
            raise ConfigError("bot.max_reply_bytes must be between 16 and 140")
        if self.flash.library_dir and not os.path.isabs(os.path.expanduser(self.flash.library_dir)):
            raise ConfigError("flash.library_dir must be an absolute path (or start with ~/)")
        if self.flash.baud not in FLASH_BAUDS:
            raise ConfigError(f"flash.baud must be one of {', '.join(map(str, FLASH_BAUDS))}")
        for port in self.flash.protected_ports:
            if not port.startswith("/dev/"):
                raise ConfigError(f"flash.protected_ports entry {port!r} must be a /dev/ path")
        return self

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["bot"]["allow_contacts"] = list(self.bot.allow_contacts)
        raw["bot"]["allow_channels"] = list(self.bot.allow_channels)
        raw["flash"]["protected_ports"] = list(self.flash.protected_ports)
        return raw


def _section(cls: type, raw: dict[str, Any], name: str) -> Any:
    known = {f.name for f in fields(cls)}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"unknown keys in [{name}]: {', '.join(sorted(unknown))}")
    values = {k: tuple(v) if isinstance(v, list) else v for k, v in raw.items()}
    return cls(**values)


def from_dict(raw: dict[str, Any]) -> Config:
    unknown = set(raw) - {"radio", "web", "ai", "bot", "flash"}
    if unknown:
        raise ConfigError(f"unknown sections: {', '.join(sorted(unknown))}")
    return Config(
        radio=_section(RadioConfig, raw.get("radio", {}), "radio"),
        web=_section(WebConfig, raw.get("web", {}), "web"),
        ai=_section(AIConfig, raw.get("ai", {}), "ai"),
        bot=_section(BotConfig, raw.get("bot", {}), "bot"),
        flash=_section(FlashConfig, raw.get("flash", {}), "flash"),
    ).validate()


def load(path: Path) -> Config:
    if not path.exists():
        return Config().validate()
    with path.open("rb") as fh:
        return from_dict(tomllib.load(fh))


def save(path: Path, config: Config) -> None:
    config.validate()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as fh:
        tomli_w.dump(config.to_dict(), fh)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def with_bot(config: Config, **changes: Any) -> Config:
    return replace(config, bot=replace(config.bot, **changes)).validate()


UART_TAGS = ("CP210", "CH34", "CH9102", "USB_JTAG", "Heltec", "RAK", "Silicon_Labs")


def list_candidate_ports() -> list[str]:
    """USB-UART device paths that might be a MeshCore companion, preferred first."""
    found: list[str] = []
    by_id = Path("/dev/serial/by-id")
    if by_id.is_dir():
        links = sorted(by_id.iterdir())
        preferred = [link for link in links if any(tag in link.name for tag in UART_TAGS)]
        found.extend(str(link) for link in (preferred or links))
    if not found:
        for pattern in ("ttyUSB*", "ttyACM*"):
            found.extend(str(path) for path in sorted(Path("/dev").glob(pattern)))
    seen: set[str] = set()
    unique: list[str] = []
    for path in found:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def resolve_port(port: str) -> str:
    """Return a serial device path. ``auto`` picks a stable /dev/serial/by-id
    link for a USB-UART bridge, falling back to ttyUSB*/ttyACM*. A port another app is
    flashing (the shared flash lock, see ``mcx.flash.portlock``) is skipped."""
    if port != "auto":
        return port
    from mcx.flash.portlock import is_flashing

    found = [p for p in list_candidate_ports() if not is_flashing(os.path.realpath(p))]
    if not found:
        raise ConfigError("radio offline: no USB serial device found (waiting for a companion radio)")
    return found[0]
