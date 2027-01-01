from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from avea.avea import AVEA_SERVICE_UUID, discover_avea_bulbs


@pytest.mark.parametrize(
    ("local_name", "manufacturer_data", "service_uuids", "expected_name"),
    [
        ("Avea", {}, [], "Avea"),
        (None, {1: b"Elgato Avea"}, [], "bedroom"),
        (None, {}, [AVEA_SERVICE_UUID.upper()], "bedroom"),
        (None, {}, [AVEA_SERVICE_UUID[:-1] + "0"], None),
    ],
)
def test_discovery_uses_advertising_data(
    local_name, manufacturer_data, service_uuids, expected_name
):
    device = BLEDevice("AA:BB:CC:DD:EE:FF", "bedroom", None)
    advertisement = AdvertisementData(
        local_name, manufacturer_data, {}, service_uuids, None, -55, ()
    )

    async def scan(*, timeout, return_adv=False):
        if return_adv:
            return {device.address: (device, advertisement)}
        return [device]

    with patch("avea.avea.BleakScanner.discover", side_effect=scan):
        bulbs = discover_avea_bulbs(0)

    if expected_name is None:
        assert bulbs == []
    else:
        assert [(bulb.addr, bulb.name) for bulb in bulbs] == [
            (device.address, expected_name)
        ]
