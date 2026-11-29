"""Coordinator failure handling tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.amperfied_connect import AmperfiedDataUpdateCoordinator
from custom_components.amperfied_connect.modbus_client import (
    AmperfiedConnectionError,
)


@pytest.mark.asyncio
async def test_transport_failure_marks_coordinator_update_failed() -> None:
    """A transport failure must drive CoordinatorEntity availability."""
    coordinator = object.__new__(AmperfiedDataUpdateCoordinator)
    coordinator.client = MagicMock()
    coordinator.client.fetch_selected_data = AsyncMock(
        side_effect=AmperfiedConnectionError("offline")
    )
    coordinator._subscriptions = {"charging_state": {"sensor.wallbox_state"}}

    with pytest.raises(UpdateFailed, match="Error communicating with device"):
        await coordinator._async_update_data()


def _stop_coordinator(
    data: dict, *, restore: bool = True, set_ok: bool = True
) -> AmperfiedDataUpdateCoordinator:
    coordinator = object.__new__(AmperfiedDataUpdateCoordinator)
    coordinator.client = MagicMock()
    coordinator.client.set_max_current = AsyncMock(return_value=set_ok)
    coordinator.data = data
    coordinator.restore_after_unplug = restore
    coordinator.pending_restore_current = None
    coordinator._restore_failure_logged = False
    coordinator.async_request_refresh = AsyncMock()
    return coordinator


@pytest.mark.asyncio
async def test_stop_charging_writes_zero_and_remembers_limit() -> None:
    """Stopping keeps the previous limit so it can be restored later."""
    coordinator = _stop_coordinator({"max_current": 10.5})
    await coordinator.async_stop_charging()
    coordinator.client.set_max_current.assert_awaited_once_with(0)
    assert coordinator.pending_restore_current == 10.5


@pytest.mark.asyncio
async def test_stop_charging_failure_is_reported_and_not_remembered() -> None:
    coordinator = _stop_coordinator({"max_current": 10}, set_ok=False)
    with pytest.raises(HomeAssistantError, match="Failed to stop charging"):
        await coordinator.async_stop_charging()
    assert coordinator.pending_restore_current is None


@pytest.mark.asyncio
async def test_stop_when_already_stopped_keeps_pending_limit() -> None:
    coordinator = _stop_coordinator({"max_current": 0.0})
    coordinator.pending_restore_current = 12.0
    await coordinator.async_stop_charging()
    assert coordinator.pending_restore_current == 12.0


@pytest.mark.parametrize(
    ("data", "restore", "expect_write"),
    [
        ({"max_current": 0.0, "charging_state": 2}, True, True),  # A1 unplugged
        ({"max_current": 0.0, "charging_state": 3}, True, True),  # A2 unplugged
        ({"max_current": 0.0, "charging_state": 4}, True, False),  # still plugged
        ({"max_current": 0.0, "charging_state": 6}, True, False),
        ({"max_current": 0.0, "charging_state": 2}, False, False),  # option off
    ],
)
@pytest.mark.asyncio
async def test_limit_is_restored_only_after_unplugging(
    data: dict, restore: bool, expect_write: bool
) -> None:
    coordinator = _stop_coordinator({}, restore=restore)
    coordinator.pending_restore_current = 10.0
    await coordinator._async_restore_after_unplug(data)
    if expect_write:
        coordinator.client.set_max_current.assert_awaited_once_with(10.0)
        assert coordinator.pending_restore_current is None
        assert data["max_current"] == 10.0
    else:
        coordinator.client.set_max_current.assert_not_awaited()
        assert coordinator.pending_restore_current == 10.0


@pytest.mark.asyncio
async def test_manual_limit_change_cancels_restore() -> None:
    """A deliberate change to a non-zero limit must not be overwritten."""
    coordinator = _stop_coordinator({})
    coordinator.pending_restore_current = 10.0
    await coordinator._async_restore_after_unplug(
        {"max_current": 8.0, "charging_state": 2}
    )
    coordinator.client.set_max_current.assert_not_awaited()
    assert coordinator.pending_restore_current is None


@pytest.mark.asyncio
async def test_failed_restore_is_retried_on_next_update() -> None:
    coordinator = _stop_coordinator({}, set_ok=False)
    coordinator.pending_restore_current = 10.0
    data = {"max_current": 0.0, "charging_state": 2}
    await coordinator._async_restore_after_unplug(data)
    await coordinator._async_restore_after_unplug(data)
    assert coordinator.client.set_max_current.await_count == 2
    assert coordinator.pending_restore_current == 10.0
