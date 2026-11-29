"""Integration setup ownership and cleanup tests."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.exceptions import ConfigEntryError

from custom_components import amperfied_connect as integration


@pytest.mark.parametrize(
    "stage", ["connect", "identity", "capability", "first_refresh", "platforms"]
)
@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.asyncio
async def test_aborted_setup_always_closes_client(
    monkeypatch: pytest.MonkeyPatch, stage: str, cancelled: bool
) -> None:
    """Every setup stage must release its client, including on cancellation."""
    entry = MagicMock()
    entry.entry_id = "entry-1"
    entry.unique_id = "SERIAL-1"
    entry.data = {CONF_HOST: "wallbox.local", CONF_PORT: 502}
    entry.options = {}
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = []
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.fetch_device_info = AsyncMock(
        return_value={"serial_number": "SERIAL-1", "item_number": "unknown-model"}
    )
    client.probe_phase_switching = AsyncMock(return_value=False)
    client.close = AsyncMock()
    coordinator = MagicMock()
    coordinator.async_config_entry_first_refresh = AsyncMock()
    stages = {
        "connect": client.connect,
        "identity": client.fetch_device_info,
        "capability": client.probe_phase_switching,
        "first_refresh": coordinator.async_config_entry_first_refresh,
        "platforms": hass.config_entries.async_forward_entry_setups,
    }
    error = asyncio.CancelledError() if cancelled else RuntimeError("failed setup")
    stages[stage].side_effect = error
    monkeypatch.setattr(integration, "AmperfiedModbusClient", lambda *_: client)
    monkeypatch.setattr(
        integration, "AmperfiedDataUpdateCoordinator", lambda *_: coordinator
    )

    expected = asyncio.CancelledError if cancelled else Exception
    with pytest.raises(expected):
        await integration.async_setup_entry(hass, entry)
    client.close.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("solar", "options", "expected_mode"),
    [
        (False, {"control_mode": "power"}, "current"),
        (True, {}, "power"),
        (True, {"control_mode": "power"}, "power"),
        (True, {"control_mode": "current"}, "current"),
    ],
)
@pytest.mark.asyncio
async def test_successful_setup_applies_control_mode_without_writes(
    monkeypatch: pytest.MonkeyPatch,
    solar: bool,
    options: dict[str, str],
    expected_mode: str,
) -> None:
    """Setup selects the policy without changing the wallbox's charge commands."""
    entry = MagicMock()
    entry.entry_id = "entry-1"
    entry.unique_id = "SERIAL-1"
    entry.data = {CONF_HOST: "wallbox.local", CONF_PORT: 502}
    entry.options = options
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = []
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.fetch_device_info = AsyncMock(
        return_value={"serial_number": "SERIAL-1", "item_number": "unknown-model"}
    )
    client.probe_phase_switching = AsyncMock(return_value=solar)
    client.close = AsyncMock()
    coordinator = MagicMock()
    coordinator.async_config_entry_first_refresh = AsyncMock()
    monkeypatch.setattr(integration, "AmperfiedModbusClient", lambda *_: client)
    monkeypatch.setattr(
        integration, "AmperfiedDataUpdateCoordinator", lambda *_: coordinator
    )
    assert await integration.async_setup_entry(hass, entry)
    assert client.control_mode == expected_mode
    assert entry.runtime_data.client is client
    client.close.assert_not_awaited()
    client.set_max_current.assert_not_called()
    client.set_max_power_target.assert_not_called()


@pytest.mark.asyncio
async def test_malformed_identity_keeps_permanent_setup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Identity failures must close the transport without becoming retry errors."""
    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.fetch_device_info = AsyncMock(return_value={"serial_number": None})
    client.close = AsyncMock()
    monkeypatch.setattr(integration, "AmperfiedModbusClient", lambda *_: client)
    entry = MagicMock()
    entry.data = {CONF_HOST: "wallbox.local", CONF_PORT: 502}
    with pytest.raises(ConfigEntryError, match="hardware serial"):
        await integration.async_setup_entry(MagicMock(), entry)
    client.close.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("raw_min", "raw_max", "expected"),
    [
        (6, 16, (6, 16)),
        (6, 10, (6, 10)),
        (None, None, (6, 16)),
        (6, 0, (6, 16)),
        (99, 16, (6, 16)),
    ],
)
def test_current_limits_follow_registers_100_and_101(
    raw_min: int | None, raw_max: int | None, expected: tuple[int, int]
) -> None:
    """Undocumented register values fall back to the documented range."""
    assert integration._current_limits(raw_min, raw_max) == expected


@pytest.mark.asyncio
async def test_unknown_model_logs_actionable_details(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Unknown item numbers are set up and reported with what is needed."""
    entry = MagicMock()
    entry.entry_id = "entry-1"
    entry.unique_id = "SERIAL-1"
    entry.data = {CONF_HOST: "wallbox.local", CONF_PORT: 502}
    entry.options = {}
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = []
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.fetch_device_info = AsyncMock(
        return_value={
            "serial_number": "SERIAL-1",
            "item_number": "00.779.9999",
            "firmware_version": "1.2.3",
            "modbus_version": 0x201,
            "hw_min_current": 6,
            "hw_max_current": 10,
            "watchdog_timeout": 2.0,
        }
    )
    client.probe_phase_switching = AsyncMock(return_value=False)
    client.close = AsyncMock()
    coordinator = MagicMock()
    coordinator.async_config_entry_first_refresh = AsyncMock()
    monkeypatch.setattr(integration, "AmperfiedModbusClient", lambda *_: client)
    monkeypatch.setattr(
        integration, "AmperfiedDataUpdateCoordinator", lambda *_: coordinator
    )

    assert await integration.async_setup_entry(hass, entry)

    assert "Unknown Amperfied item number '00.779.9999'" in caplog.text
    assert "layout 2.0.1" in caplog.text
    assert "github.com/goggel/ha-amperfied-connect/issues" in caplog.text
    assert "watchdog timeout (register 257) is only 2.000 s" in caplog.text
    assert client.hw_max_current == 10
    assert entry.runtime_data.hw_min_current == 6
