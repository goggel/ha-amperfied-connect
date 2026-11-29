"""Diagnostics download tests."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from custom_components.amperfied_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)


@pytest.mark.asyncio
async def test_diagnostics_redact_identifying_values() -> None:
    entry = MagicMock()
    entry.data = {"host": "192.168.1.50", "port": 502, "mac_suffix": "ABCDEF"}
    entry.options = {"scan_interval": 10}
    entry.unique_id = "SERIAL-1"
    runtime = entry.runtime_data
    runtime.device_data = {
        "serial_number": "SERIAL-1",
        "item_number": "00.779.3056",
        "firmware_version": "1.2.3",
        "modbus_version": 0x204,
    }
    runtime.supports_phase_switching = True
    runtime.supports_mid_meter = True
    runtime.supports_standby = False
    runtime.hw_min_current = 6
    runtime.hw_max_current = 16
    runtime.client.control_mode = "power"
    runtime.client.watchdog_timeout = 15.0
    runtime.client.heartbeat_interval = 9.0
    coordinator = runtime.coordinator
    coordinator.last_update_success = True
    coordinator.update_interval = timedelta(seconds=10)
    coordinator.pending_restore_current = None
    coordinator.restore_after_unplug = True
    coordinator.data = {"charging_state": 7, "power": 3400}

    result = await async_get_config_entry_diagnostics(MagicMock(), entry)

    assert result["entry"]["data"]["host"] == "**REDACTED**"
    assert result["entry"]["unique_id"] == "**REDACTED**"
    assert result["device"]["serial_number"] == "**REDACTED**"
    assert result["device"]["layout_version"] == "2.0.4"
    assert result["device"]["supports_mid_meter"] is True
    assert result["coordinator"]["data"]["power"] == 3400
    assert "SERIAL-1" not in str(result)
    assert "192.168.1.50" not in str(result)
