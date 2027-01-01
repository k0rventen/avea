from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from avea.avea import Bulb


@pytest.mark.parametrize("getter, channels", [("get_color", 4), ("get_rgb", 3)])
@pytest.mark.parametrize("notification", [None, b"\x35\x00"])
def test_incomplete_color_read_does_not_mark_color_known(
    getter, channels, notification
):
    bulb = Bulb("test")

    async def write(*args, **kwargs):
        if notification is not None:
            bulb._notification_handler(None, bytearray(notification))

    bulb._client = SimpleNamespace(
        is_connected=True,
        write_gatt_char=AsyncMock(side_effect=write),
        stop_notify=AsyncMock(),
        disconnect=AsyncMock(),
    )
    request = bulb._request_notification

    async def fast_request(command, expected_cmd, **kwargs):
        await request(command, expected_cmd, timeout=0.01)

    try:
        with patch.object(bulb, "_request_notification", side_effect=fast_request):
            assert getattr(bulb, getter)() == (0,) * channels
        assert bulb._color_known is False
        bulb.process_notification(b"\x35\x00\x00\x00\x10\x00\x20\x01\x30")
        assert bulb._color_known is True
        assert bulb.red == 1
    finally:
        bulb.close()
