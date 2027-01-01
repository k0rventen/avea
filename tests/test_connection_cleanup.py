from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from bleak.exc import BleakError

from avea.avea import Bulb


@pytest.mark.parametrize("already_connected", [False, True])
@pytest.mark.parametrize(
    ("method", "args", "operation"),
    [
        ("set_brightness", (100,), "_write_command"),
        ("get_color", (), "_request_notification"),
        ("get_fw_version", (), "_read_firmware_version"),
        ("set_smooth_transition", (255, 0, 0), "_smooth_transition"),
    ],
)
def test_operation_failure_releases_only_its_own_connection(
    already_connected, method, args, operation
):
    bulb = Bulb("test")
    bulb._color_known = True
    client = SimpleNamespace(
        is_connected=True,
        stop_notify=AsyncMock(),
        disconnect=AsyncMock(),
    )

    async def connect():
        bulb._client = client
        return True

    if already_connected:
        bulb._client = client

    try:
        with (
            patch.object(bulb, "_connect", side_effect=connect),
            patch.object(bulb, operation, side_effect=BleakError("transfer failed")),
            pytest.raises(BleakError, match="transfer failed"),
        ):
            getattr(bulb, method)(*args)

        assert client.disconnect.await_count == (0 if already_connected else 1)
        assert bulb._is_connected() is already_connected
    finally:
        bulb.close()
