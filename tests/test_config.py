from pathlib import Path

import pytest

from mcx import config as cfg


def test_defaults_are_safe() -> None:
    c = cfg.Config().validate()
    assert c.bot.enabled is False
    assert c.web.host == "127.0.0.1"
    assert c.ai.endpoint.startswith("http://127.0.0.1:")
    assert c.bot.airtime_fraction == 0.01


@pytest.mark.parametrize("name", ["Public", "public", " PUBLIC "])
def test_public_channel_cannot_be_allowlisted(name: str) -> None:
    with pytest.raises(cfg.ConfigError, match="Public"):
        cfg.from_dict({"bot": {"allow_channels": [name]}})


@pytest.mark.parametrize(
    "endpoint", ["https://127.0.0.1:8080/v1", "http://example.com/v1", "http://203.0.113.5:8080/v1"]
)
def test_model_endpoint_must_be_local_http(endpoint: str) -> None:
    with pytest.raises(cfg.ConfigError):
        cfg.from_dict({"ai": {"endpoint": endpoint}})


def test_web_must_bind_loopback() -> None:
    with pytest.raises(cfg.ConfigError):
        cfg.from_dict({"web": {"host": "0.0.0.0"}})


def test_unknown_keys_rejected() -> None:
    with pytest.raises(cfg.ConfigError, match="unknown"):
        cfg.from_dict({"bot": {"enabeld": True}})


def test_bot_airtime_share_capped_at_one_percent() -> None:
    with pytest.raises(cfg.ConfigError):
        cfg.from_dict({"bot": {"airtime_fraction": 0.05}})


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    original = cfg.with_bot(cfg.Config(), allow_channels=("friends",), allow_contacts=("a1a1a1a1a1a1",))
    cfg.save(path, original)
    assert path.stat().st_mode & 0o777 == 0o600
    assert cfg.load(path) == original


def test_with_bot_validates() -> None:
    with pytest.raises(cfg.ConfigError):
        cfg.with_bot(cfg.Config(), allow_channels=("Public",))


def test_resolve_port_auto_with_no_device(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfg, "list_candidate_ports", lambda: [])
    with pytest.raises(cfg.ConfigError, match="radio offline"):
        cfg.resolve_port("auto")


def test_resolve_port_auto_picks_first_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfg, "list_candidate_ports", lambda: ["/dev/serial/by-id/usb-CP210-if00"])
    assert cfg.resolve_port("auto").endswith("usb-CP210-if00")
