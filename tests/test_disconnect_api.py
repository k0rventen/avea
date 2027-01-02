"""Public behavior with a successful connection and unreliable BLE cleanup."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from bleak.exc import BleakError

from avea.avea import Bulb


@pytest.fixture
def backend():
    bulb = Bulb("test")
    bulb._device = SimpleNamespace(name="Avea")
    bulb._color_known = True
    client = SimpleNamespace(
        is_connected=True,
        start_notify=AsyncMock(),
        stop_notify=AsyncMock(),
        disconnect=AsyncMock(side_effect=BleakError("cleanup failed")),
        write_gatt_char=AsyncMock(),
        read_gatt_char=AsyncMock(return_value=b"device"),
    )
    with patch(
        "avea.avea.establish_connection", AsyncMock(return_value=client)
    ) as connect:
        yield bulb, client, connect
        client.disconnect.side_effect = None
        bulb.close()


@pytest.mark.parametrize("error", [BleakError("cleanup"), TimeoutError("cleanup")])
def test_explicit_disconnect_is_best_effort(backend, error):
    bulb, client, connect = backend
    client.disconnect.side_effect = error
    assert bulb.connect()
    bulb.set_brightness(123)
    client.disconnect.assert_not_awaited()
    assert bulb.disconnect() is None
    assert bulb.connect()
    assert connect.await_count == 2


@pytest.mark.parametrize(
    "method,args,result",
    [
        ("get_fw_version", (), "device"),
        ("get_serial_number", (), "device"),
        ("get_hardware_revision", (), "device"),
        ("get_manufacturer_name", (), "device"),
        ("get_name", (), "bulb"),
        ("get_color", (), (0, 0, 0, 0)),
        ("get_rgb", (), (0, 0, 0)),
        ("get_brightness", (), 123),
        ("set_brightness", (123,), None),
        ("set_color", (0, 16, 32, 48), None),
        ("set_rgb", (1, 2, 3), None),
        ("set_name", ("desk",), None),
        ("set_smooth_transition", (1, 2, 3), None),
    ],
)
def test_success_survives_cleanup_failure(backend, method, args, result):
    bulb, client, _ = backend

    async def notify(*args, **kwargs):
        bulb.name = "bulb"
        bulb.brightness = 123

    with patch.object(bulb, "_request_notification", notify), patch.object(
        bulb, "_smooth_transition", AsyncMock()
    ):
        assert getattr(bulb, method)(*args) == result
    if method == "set_brightness":
        assert bulb.brightness == 123
    if method in {"set_color", "set_rgb", "set_smooth_transition"}:
        assert (bulb.red, bulb.green, bulb.blue) == (16, 32, 48)
    client.disconnect.assert_awaited_once()


@pytest.mark.parametrize("method,args", [("set_brightness", (1,)), ("get_color", ())])
def test_primary_error_wins(backend, method, args):
    bulb, client, _ = backend
    primary = BleakError("operation")
    client.write_gatt_char.side_effect = primary
    with pytest.raises(BleakError) as raised:
        getattr(bulb, method)(*args)
    assert raised.value is primary


@pytest.mark.parametrize("late_failure", [False, True])
def test_pending_disconnect_does_not_poison_next_connect(
    backend, monkeypatch, late_failure
):
    bulb, client, connect = backend
    gate = asyncio.Event()
    entered = threading.Event()

    async def delayed():
        entered.set()
        await gate.wait()
        if late_failure:
            raise BleakError("late failure")

    client.disconnect.side_effect = delayed
    assert bulb.connect()
    monkeypatch.setattr("avea.avea._CLOSE_TIMEOUT", 0)
    try:
        assert bulb.disconnect() is None
        assert entered.wait(2)
        assert bulb.connect() is False
        assert connect.await_count == 1
    finally:
        bulb._loop.call_soon_threadsafe(gate.set)
        if bulb._closing is not None:
            bulb._closing.exception(timeout=2)
    assert bulb.connect()
    assert connect.await_count == 2


def test_completed_failure_does_not_escape_connect(backend, monkeypatch):
    bulb, client, connect = backend
    gate = asyncio.Event()

    async def delayed():
        await gate.wait()
        raise BleakError("previous disconnect")

    client.disconnect.side_effect = delayed
    assert bulb.connect()
    with monkeypatch.context() as m:
        m.setattr("avea.avea._CLOSE_TIMEOUT", 0)
        assert bulb.disconnect() is None
    pending = bulb._closing
    bulb._loop.call_soon_threadsafe(gate.set)
    assert isinstance(pending.exception(timeout=2), BleakError)
    assert bulb.connect()
    assert connect.await_count == 2


def test_followup_waits_for_disconnect(backend, monkeypatch):
    bulb, client, connect = backend
    gate = asyncio.Event()
    client.disconnect.side_effect = gate.wait
    assert bulb.connect()
    with monkeypatch.context() as m:
        m.setattr("avea.avea._CLOSE_TIMEOUT", 0)
        assert bulb.disconnect() is None
    pending = bulb._closing
    waiting = threading.Event()
    original = pending.exception

    def observe(*args, **kwargs):
        waiting.set()
        return original(*args, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as pool, patch.object(
        pending, "exception", observe
    ):
        job = pool.submit(bulb.connect)
        try:
            assert waiting.wait(1)
            assert connect.await_count == 1
        finally:
            bulb._loop.call_soon_threadsafe(gate.set)
        assert job.result(2)


def test_real_connection_error_uses_existing_failure_contract(backend):
    bulb, client, connect = backend
    connect.side_effect = BleakError("unreachable")
    assert not bulb.connect()
    assert bulb.get_fw_version() == ""
    client.read_gatt_char.assert_not_awaited()


def test_parallel_temporary_operations_are_serialized(backend):
    bulb, client, connect = backend
    started = threading.Event()
    release = asyncio.Event()
    events = []

    async def write(*args, **kwargs):
        events.append("write")

    async def disconnect():
        events.append("disconnect")
        started.set()
        await release.wait()
        raise BleakError("cleanup")

    client.write_gatt_char.side_effect = write
    client.disconnect.side_effect = disconnect
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(bulb.set_brightness, 123)
        assert started.wait(2)
        second = pool.submit(bulb.set_brightness, 234)
        bulb._loop.call_soon_threadsafe(release.set)
        first.result(timeout=3)
        second.result(timeout=3)
    assert events == ["write", "disconnect"] * 2
    assert connect.await_count == 2


def test_read_fallback_survives_both_failures(backend):
    bulb, client, _ = backend
    client.read_gatt_char.side_effect = BleakError("read")
    assert bulb.get_fw_version() == ""
    client.disconnect.assert_awaited_once()


def test_delayed_implicit_cleanup_preserves_write_and_followup(
    backend, monkeypatch, caplog
):
    bulb, client, connect = backend
    gate = asyncio.Event()
    client.disconnect.side_effect = gate.wait
    with monkeypatch.context() as m:
        m.setattr("avea.avea._CLOSE_TIMEOUT", 0)
        bulb.set_brightness(42)
        assert bulb.brightness == 42
        assert bulb.get_brightness() == 42
        assert connect.await_count == 1
        assert "disconnect incomplete" in caplog.text
    bulb._loop.call_soon_threadsafe(gate.set)
    assert bulb.get_hardware_revision() == "device"
    assert connect.await_count == 2
