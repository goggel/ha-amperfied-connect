"""Diagnostics for Amperfied Wallbox Connect."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_MAC_SUFFIX
from .modbus_client import format_layout_version

# Values that identify the installation or the device.
TO_REDACT = {
    CONF_HOST,
    CONF_MAC_SUFFIX,
    "serial_number",
    "unique_id",
    "production_date",
    "configuration_url",
    "identifiers",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics without contacting the wallbox again.

    The wallbox accepts a single Modbus connection, so this only reports what
    the coordinator and the setup already read.
    """
    runtime_data = entry.runtime_data
    coordinator = runtime_data.coordinator
    client = runtime_data.client
    device_data = dict(runtime_data.device_data)

    return async_redact_data(
        {
            "entry": {
                "data": dict(entry.data),
                "options": dict(entry.options),
                "unique_id": entry.unique_id,
            },
            "device": {
                **device_data,
                "layout_version": format_layout_version(
                    device_data.get("modbus_version")
                ),
                "supports_phase_switching": runtime_data.supports_phase_switching,
                "supports_mid_meter": runtime_data.supports_mid_meter,
                "supports_standby": runtime_data.supports_standby,
                "control_mode": client.control_mode,
                "hw_min_current": runtime_data.hw_min_current,
                "hw_max_current": runtime_data.hw_max_current,
            },
            "coordinator": {
                "last_update_success": coordinator.last_update_success,
                "update_interval_s": (
                    coordinator.update_interval.total_seconds()
                    if coordinator.update_interval
                    else None
                ),
                "pending_restore_current": coordinator.pending_restore_current,
                "restore_after_unplug": coordinator.restore_after_unplug,
                "data": coordinator.data,
            },
            "watchdog": {
                "timeout_s": client.watchdog_timeout,
                "heartbeat_interval_s": client.heartbeat_interval,
            },
        },
        TO_REDACT,
    )
