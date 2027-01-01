import gc
import weakref
from unittest.mock import AsyncMock

from avea.avea import Bulb


def test_abandoned_bulb_does_not_retain_its_thread():
    bulb = Bulb("test")
    bulb._connect = AsyncMock(return_value=False)
    assert not bulb.connect()
    thread = bulb._loop_thread
    loop = bulb._loop
    ref = weakref.ref(bulb)

    try:
        del bulb
        gc.collect()
        assert ref() is None
        assert not thread.is_alive()
        assert loop.is_closed()
    finally:
        remaining = ref()
        if remaining is not None:
            remaining.close()


def test_connected_bulb_is_not_retained_by_ble_backend():
    from types import SimpleNamespace
    from unittest.mock import patch

    client = SimpleNamespace(
        is_connected=True,
        services=SimpleNamespace(
            get_characteristic=lambda _: SimpleNamespace(properties=["write"])
        ),
        start_notify=AsyncMock(),
        stop_notify=AsyncMock(),
        disconnect=AsyncMock(),
    )
    bulb = Bulb("test")
    bulb._device = SimpleNamespace(name="Avea")
    with patch("avea.avea.establish_connection", AsyncMock(return_value=client)):
        assert bulb.connect()
    notify = client.start_notify.await_args.args[1]
    notify(None, bytearray(b"\x57\x42\x00"))
    assert bulb.brightness == 66
    thread, loop = bulb._loop_thread, bulb._loop
    ref = weakref.ref(bulb)
    del bulb
    gc.collect()
    thread.join(timeout=2)
    assert ref() is None
    assert not thread.is_alive()
    assert loop.is_closed()
    client.stop_notify.assert_awaited_once()
    client.disconnect.assert_awaited_once()
    notify(None, bytearray(b"\x57\x01\x00"))


def test_collect_client_cycle_on_worker():
    from types import SimpleNamespace

    disconnected = AsyncMock()
    bulb = Bulb("test")
    bulb._ensure_loop()
    thread, loop = bulb._loop_thread, bulb._loop
    bulb._client = SimpleNamespace(
        owner=bulb, stop_notify=AsyncMock(), disconnect=disconnected
    )
    ref = weakref.ref(bulb)
    holder = [bulb]
    del bulb

    def collect():
        holder.clear()
        gc.collect()

    loop.call_soon_threadsafe(collect)
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert loop.is_closed()
    disconnected.assert_awaited_once()
    assert ref() is None


def test_close_waits_for_slow_disconnect():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import patch

    bulb = Bulb("test")
    bulb._ensure_loop()
    thread, loop = bulb._loop_thread, bulb._loop
    release = asyncio.Event()

    async def disconnect():
        await release.wait()

    bulb._client = SimpleNamespace(stop_notify=AsyncMock(), disconnect=disconnect)
    join = thread.join

    def simulate_slow_disconnect(timeout=None):
        # A timed wait expires before BLE teardown. An unbounded wait
        # lets the backend finish without spending ten seconds in CI.
        if timeout is None:
            loop.call_soon_threadsafe(release.set)
            join(timeout=3)

    try:
        with patch.object(thread, "join", simulate_slow_disconnect):
            bulb.close()
        assert not thread.is_alive()
        assert loop.is_closed()
        bulb.close()
    finally:
        if thread.is_alive():
            loop.call_soon_threadsafe(release.set)
            join(timeout=3)
