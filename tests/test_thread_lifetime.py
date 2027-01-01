import asyncio
import gc
import threading
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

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
        thread.join(timeout=3)
        assert ref() is None
        assert not thread.is_alive()
        assert loop.is_closed()
    finally:
        remaining = ref()
        if remaining is not None:
            remaining.close()


def test_connected_bulb_is_not_retained_by_ble_backend():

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


def test_close_timeout_is_reported_and_retry_waits(monkeypatch):
    bulb = Bulb("test")
    bulb._ensure_loop()
    thread, loop = bulb._loop_thread, bulb._loop
    release = asyncio.Event()
    entered = threading.Event()
    finished = threading.Event()

    async def disconnect():
        entered.set()
        await release.wait()
        finished.set()

    bulb._client = SimpleNamespace(stop_notify=AsyncMock(), disconnect=disconnect)
    try:
        with monkeypatch.context() as m:
            m.setattr("avea.avea._BLE_CLOSE_TIMEOUT", 0.005)
            m.setattr("avea.avea._WORKER_CLOSE_TIMEOUT", 0.05)
            with pytest.raises(TimeoutError):
                bulb.close()
            assert entered.wait(2)
            with pytest.raises(TimeoutError):
                bulb.disconnect()
            with pytest.raises(TimeoutError):
                bulb.close()
            with pytest.raises(RuntimeError, match="shutdown"):
                bulb.connect()
    finally:
        loop.call_soon_threadsafe(release.set)
        bulb.disconnect()
    assert finished.is_set()
    assert not thread.is_alive()
    assert loop.is_closed()


def test_worker_and_external_close_share_shutdown():
    bulb = Bulb("test")
    bulb._ensure_loop()
    thread, loop = bulb._loop_thread, bulb._loop
    entered = threading.Event()
    resumed = threading.Event()

    async def disconnect():
        entered.set()
        await asyncio.sleep(0.05)
        bulb.close()
        resumed.set()

    bulb._client = SimpleNamespace(stop_notify=AsyncMock(), disconnect=disconnect)
    loop.call_soon_threadsafe(bulb.close)
    assert entered.wait(2)
    bulb.close()
    assert resumed.is_set()
    assert not thread.is_alive()
    assert loop.is_closed()


def test_stalled_finalizer_cleanup_is_bounded(monkeypatch, caplog):
    monkeypatch.setattr("avea.avea._BLE_CLOSE_TIMEOUT", 0.02)
    bulb = Bulb("test")
    bulb._ensure_loop()
    thread, loop = bulb._loop_thread, bulb._loop

    async def stall(*args):
        await asyncio.Event().wait()

    bulb._client = SimpleNamespace(stop_notify=stall, disconnect=stall)
    del bulb
    thread.join(timeout=3)
    assert "Timed out disconnecting Avea client" in caplog.text
    assert not thread.is_alive()
    assert loop.is_closed()


def test_finalizer_does_not_wait_for_disconnect():
    bulb = Bulb("test")
    bulb._ensure_loop()
    thread, loop = bulb._loop_thread, bulb._loop
    release = asyncio.Event()
    entered = threading.Event()

    async def disconnect():
        entered.set()
        await release.wait()

    bulb._client = SimpleNamespace(stop_notify=AsyncMock(), disconnect=disconnect)
    with patch.object(thread, "join") as join:
        del bulb
        gc.collect()
        try:
            assert entered.wait(2)
            join.assert_not_called()
        finally:
            loop.call_soon_threadsafe(release.set)
    thread.join(timeout=3)
    assert loop.is_closed()


def test_close_deadline_includes_concurrent_disconnect(monkeypatch):
    monkeypatch.setattr("avea.avea._WORKER_CLOSE_TIMEOUT", 0.05)
    bulb = Bulb("test")
    bulb._ensure_loop()
    loop = bulb._loop
    entered = threading.Event()
    release = asyncio.Event()

    async def disconnect():
        entered.set()
        await asyncio.wait_for(release.wait(), 3)

    bulb._client = SimpleNamespace(stop_notify=AsyncMock(), disconnect=disconnect)
    caller = threading.Thread(target=bulb.disconnect)
    caller.start()
    try:
        assert entered.wait(2)
        with pytest.raises(TimeoutError, match="operation"):
            bulb.close()
    finally:
        loop.call_soon_threadsafe(release.set)
        caller.join(timeout=3)
        bulb.close()
    assert loop.is_closed()


def test_collection_after_close_timeout_stops_worker(monkeypatch):
    monkeypatch.setattr("avea.avea._WORKER_CLOSE_TIMEOUT", 0.05)
    monkeypatch.setattr("avea.avea._BLE_CLOSE_TIMEOUT", 0.02)
    bulb = Bulb("test")
    bulb._ensure_loop()
    thread, loop = bulb._loop_thread, bulb._loop
    cancelled = threading.Event()

    async def disconnect():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    bulb._client = SimpleNamespace(stop_notify=AsyncMock(), disconnect=disconnect)
    with pytest.raises(TimeoutError):
        bulb.close()
    assert not cancelled.is_set()
    del bulb
    gc.collect()
    thread.join(timeout=3)
    assert cancelled.is_set()
    assert not thread.is_alive()
    assert loop.is_closed()


def test_notify_timeout_still_disconnects(monkeypatch, caplog):
    monkeypatch.setattr("avea.avea._BLE_CLOSE_TIMEOUT", 0.01)

    async def stall(*args):
        await asyncio.Event().wait()

    client = SimpleNamespace(stop_notify=stall, disconnect=AsyncMock())
    asyncio.run(Bulb._disconnect_client(client))
    assert "Failed to stop Avea notifications" in caplog.text
    client.disconnect.assert_awaited_once()


def test_shutdown_expires_even_when_client_retains_bulb(monkeypatch):
    monkeypatch.setattr("avea.avea._WORKER_CLOSE_TIMEOUT", 0.02)
    monkeypatch.setattr("avea.avea._TEARDOWN_LIMIT", 0.2)
    bulb = Bulb("test")
    bulb._ensure_loop()
    thread, loop = bulb._loop_thread, bulb._loop
    release = asyncio.Event()
    client = SimpleNamespace(
        owner=bulb, stop_notify=AsyncMock(), disconnect=release.wait
    )
    bulb._client = client
    with pytest.raises(TimeoutError):
        bulb.close()
    del bulb
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert loop.is_closed()
    with pytest.raises(TimeoutError, match="teardown"):
        client.owner.close()
