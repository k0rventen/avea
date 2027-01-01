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
