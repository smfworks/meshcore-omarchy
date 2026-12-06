from mcx.radio.base import ContactType
from mcx.radio.meshcore_backend import PUBLIC_CHANNEL_SECRET, contact_from_payload, is_public_channel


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
