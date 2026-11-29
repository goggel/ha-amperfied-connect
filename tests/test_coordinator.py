"""Coordinator failure handling tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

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
