import asyncio
import gc
import warnings
from unittest.mock import patch

import pytest

from avea.avea import discover_avea_bulbs


def test_discovery_from_running_loop_does_not_leak_a_coroutine():
    async def run():
        assert discover_avea_bulbs(0) == []

    with (
        patch("avea.avea._discover", return_value=[]) as discover,
        warnings.catch_warnings(record=True) as caught,
    ):
        warnings.simplefilter("always", RuntimeWarning)
        asyncio.run(run())
        gc.collect()

    discover.assert_called_once_with(0)
    discover.assert_awaited_once_with(0)
    assert not [warning for warning in caught if warning.category is RuntimeWarning]


def test_discovery_does_not_retry_runtime_errors_from_scanner():
    with (
        patch(
            "avea.avea._discover", side_effect=RuntimeError("scan failed")
        ) as discover,
        pytest.raises(RuntimeError, match="scan failed"),
    ):
        discover_avea_bulbs(0)

    discover.assert_awaited_once_with(0)
