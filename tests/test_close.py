import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from bleak.exc import BleakError

from avea.avea import Bulb


def connected(disconnect):
    bulb = Bulb("test")
    bulb._ensure_loop()
    bulb._client = SimpleNamespace(stop_notify=AsyncMock(), disconnect=disconnect)
    return bulb, bulb._loop, bulb._loop_thread


def test_close_timeout_retry_and_concurrent_waiters(monkeypatch):
    entered = threading.Event()
    release = asyncio.Event()

    async def disconnect():
        entered.set()
        await release.wait()

    backend = AsyncMock(side_effect=disconnect)
    bulb, loop, thread = connected(backend)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(bulb.close)
        try:
            assert entered.wait(2)
            with monkeypatch.context() as m:
                m.setattr("avea.avea._CLOSE_TIMEOUT", 0)
                for call in (bulb.close, bulb.disconnect):
                    with pytest.raises(TimeoutError):
                        call()
                with pytest.raises(RuntimeError, match="shutdown"):
                    bulb.connect()
            others = [pool.submit(bulb.close) for _ in range(2)]
        finally:
            loop.call_soon_threadsafe(release.set)
        for job in [first, *others]:
            job.result(timeout=3)
    bulb.close()
    backend.assert_awaited_once()
    assert not thread.is_alive() and loop.is_closed()


def test_worker_close_during_locked_operation():
    bulb, loop, thread = connected(AsyncMock())
    returned = threading.Event()

    def callback():
        bulb.close()
        returned.set()

    with bulb._op_lock:
        loop.call_soon_threadsafe(callback)
        assert returned.wait(2)
    thread.join(timeout=3)
    assert loop.is_closed()


def test_finalizer_does_not_join():
    bulb, loop, thread = connected(AsyncMock())
    with patch.object(thread, "join") as join:
        del bulb
        join.assert_not_called()
    thread.join(timeout=3)
    assert loop.is_closed()


def test_stalled_backend_stops_worker(monkeypatch):
    monkeypatch.setattr("avea.avea._BLE_TIMEOUT", 0.01)
    bulb, loop, thread = connected(asyncio.Event().wait)
    with pytest.raises(BleakError, match="not confirmed"):
        bulb.close()
    assert not thread.is_alive() and loop.is_closed()


def test_notify_failure_does_not_hide_disconnect_failure():
    bulb, loop, thread = connected(AsyncMock(side_effect=BleakError("disconnect")))
    bulb._client.stop_notify.side_effect = BleakError("notify")
    with pytest.raises(BleakError, match="disconnect"):
        bulb.close()
    assert loop.is_closed()
    bulb.close()
    bulb.disconnect()


def test_normal_disconnect_reuses_worker_until_close():
    bulb, loop, thread = connected(AsyncMock())
    bulb.disconnect()
    assert thread.is_alive() and not loop.is_closed()
    bulb.close()
    assert loop.is_closed()
    bulb._ensure_loop()
    try:
        assert bulb._loop is not loop
    finally:
        bulb.close()


def test_lock_contention_does_not_consume_unbounded_time(monkeypatch):
    bulb, loop, thread = connected(AsyncMock())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with bulb._op_lock, monkeypatch.context() as m:
            m.setattr("avea.avea._CLOSE_TIMEOUT", 0)
            with pytest.raises(TimeoutError, match="operation"):
                pool.submit(bulb.close).result(timeout=2)
    bulb.close()
    assert loop.is_closed()


def test_timeout_followed_by_collection_still_stops_worker(monkeypatch):
    monkeypatch.setattr("avea.avea._BLE_TIMEOUT", 0.05)
    monkeypatch.setattr("avea.avea._CLOSE_TIMEOUT", 0)
    bulb, loop, thread = connected(asyncio.Event().wait)
    client = bulb._client
    client.owner = bulb
    with pytest.raises(TimeoutError):
        bulb.close()
    del bulb
    thread.join(timeout=3)
    assert loop.is_closed() and not thread.is_alive()


def test_pending_disconnect_is_shared_with_close(monkeypatch):
    release = asyncio.Event()
    disconnect = AsyncMock(side_effect=release.wait)
    bulb, loop, thread = connected(disconnect)
    with monkeypatch.context() as m:
        m.setattr("avea.avea._CLOSE_TIMEOUT", 0)
        with pytest.raises(TimeoutError):
            bulb.disconnect()
        with pytest.raises(RuntimeError, match="shutdown"):
            bulb.connect()
        with pytest.raises(TimeoutError):
            bulb.close()
    loop.call_soon_threadsafe(release.set)
    bulb.close()
    disconnect.assert_awaited_once()
    assert loop.is_closed()


def test_failed_disconnect_is_reported_once():
    bulb, loop, thread = connected(AsyncMock(side_effect=BleakError("failed")))
    with pytest.raises(BleakError, match="failed"):
        bulb.disconnect()
    bulb.close()
    assert loop.is_closed()


def test_failed_subscription_bounds_cleanup(monkeypatch):
    monkeypatch.setattr("avea.avea._BLE_TIMEOUT", 0.01)
    bulb = Bulb("test")
    bulb._device = SimpleNamespace(name="Avea")
    client = SimpleNamespace(
        services=SimpleNamespace(
            get_characteristic=lambda _: SimpleNamespace(properties=["write"])
        ),
        start_notify=AsyncMock(side_effect=BleakError("subscribe")),
        disconnect=AsyncMock(side_effect=asyncio.Event().wait),
    )
    try:
        with patch("avea.avea.establish_connection", AsyncMock(return_value=client)):
            assert not bulb.connect()
        client.disconnect.assert_awaited_once()
    finally:
        bulb.close()
