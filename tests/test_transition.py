from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bleak.exc import BleakError

from avea.avea import Bulb


@pytest.mark.parametrize("writes_before_disconnect", [0, 1])
def test_transition_reconnect_failure_preserves_cache(writes_before_disconnect):
    bulb = Bulb("test")
    bulb._color_known = True
    bulb.red = 32
    error = BleakError("connection lost")
    client = SimpleNamespace(
        is_connected=True,
        write_gatt_char=AsyncMock(
            side_effect=[None] * writes_before_disconnect + [error]
        ),
        stop_notify=AsyncMock(),
        disconnect=AsyncMock(),
    )
    bulb._client = client
    bulb._connect = AsyncMock(return_value=False)

    try:
        with pytest.raises(BleakError, match="connection lost") as raised:
            bulb.set_smooth_transition(255, 0, 0, duration=0.4)
        assert raised.value is error
        assert bulb.red == 32
        assert client.write_gatt_char.await_count == writes_before_disconnect + 1
        bulb._connect.assert_awaited_once()
    finally:
        bulb.close()
