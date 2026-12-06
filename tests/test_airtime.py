import pytest

from mcx.airtime import AirtimeGovernor, channel_packet_bytes, dm_packet_bytes, time_on_air


def test_time_on_air_matches_semtech_reference() -> None:
    # Semtech LoRa calculator: SF7, 125 kHz, CR 4/5, 8-symbol preamble, explicit header, CRC on,
    # 10-byte payload -> 41.216 ms.
    assert time_on_air(10, 7, 125.0, 5, preamble=8) == pytest.approx(0.041216, abs=1e-6)


def test_low_data_rate_optimisation_kicks_in_at_sf12_125k() -> None:
    # SF12/125 kHz has 32.8 ms symbols, so LDRO applies; reference 1318.912 ms for 20 bytes.
    assert time_on_air(20, 12, 125.0, 5, preamble=8) == pytest.approx(1.318912, abs=1e-6)


def test_meshcore_us_preset_packet() -> None:
    toa = time_on_air(dm_packet_bytes(100, 1), 7, 62.5, 5)
    assert 0.35 < toa < 0.5


def test_packet_sizes_pad_to_aes_blocks() -> None:
    assert dm_packet_bytes(1, 0) == 6 + 16
    assert dm_packet_bytes(12, 0) == 6 + 32
    assert channel_packet_bytes(10, 6) > channel_packet_bytes(1, 6)


@pytest.mark.parametrize("args", [(10, 4, 125.0, 5), (10, 7, 125.0, 9), (10, 7, 0.0, 5)])
def test_time_on_air_rejects_bad_parameters(args: tuple[int, int, float, int]) -> None:
    with pytest.raises(ValueError):
        time_on_air(*args)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_governor_budget_and_window() -> None:
    clock = Clock()
    gov = AirtimeGovernor(0.01, clock=clock)
    assert gov.bot_budget_seconds == pytest.approx(36.0)
    gov.record(30.0, "user")
    assert gov.allow_bot(5.0)
    assert not gov.allow_bot(7.0)  # human traffic counts against the bot's share
    clock.t += 3601
    assert gov.allow_bot(30.0)


def test_governor_reconcile_counts_firmware_traffic() -> None:
    gov = AirtimeGovernor(0.01, clock=Clock())
    assert gov.reconcile(100.0) == 0.0  # first reading is the baseline
    gov.record(1.0, "bot")
    assert gov.reconcile(104.0) == pytest.approx(3.0)
    assert gov.used() == pytest.approx(4.0)
    assert gov.reconcile(2.0) == pytest.approx(2.0)  # counter reset after reboot


def test_governor_refuses_more_than_ten_percent() -> None:
    with pytest.raises(ValueError):
        AirtimeGovernor(0.5)
