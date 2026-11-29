"""Entity metadata and action tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.sensor import SensorStateClass
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo

from custom_components.amperfied_connect.button import (
    AmperfiedDisconnectSimulationButton,
)
from custom_components.amperfied_connect.number import (
    AmperfiedMaxCurrentNumber,
    AmperfiedMaxPowerNumber,
    AmperfiedWatchdogTimeoutNumber,
)
from custom_components.amperfied_connect.sensor import (
    AmperfiedChargingStateSensor,
    AmperfiedEnergySensor,
    AmperfiedPhaseSwitchStateSensor,
)


@pytest.mark.asyncio
async def test_disconnect_simulation_button_writes_documented_value() -> None:
    """A press should write command value 1 and refresh status."""
    coordinator = MagicMock()
    coordinator.async_request_refresh = AsyncMock()
    client = MagicMock()
    client.set_disconnect_simulation = AsyncMock(return_value=True)
    entity = AmperfiedDisconnectSimulationButton(
        coordinator, client, DeviceInfo(), "SERIAL-1"
    )

    await entity.async_press()

    client.set_disconnect_simulation.assert_awaited_once_with(True)
    coordinator.async_request_refresh.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_disconnect_simulation_button_reports_write_failure() -> None:
    """Failed commands should be visible to Home Assistant callers."""
    coordinator = MagicMock()
    client = MagicMock()
    client.set_disconnect_simulation = AsyncMock(return_value=False)
    entity = AmperfiedDisconnectSimulationButton(
        coordinator, client, DeviceInfo(), "SERIAL-1"
    )

    with pytest.raises(
        HomeAssistantError, match="Failed to trigger disconnect simulation"
    ):
        await entity.async_press()


@pytest.mark.parametrize(
    ("sensor_type", "key", "value", "expected"),
    [
        (AmperfiedChargingStateSensor, "charging_state", 1, None),
        (AmperfiedChargingStateSensor, "charging_state", None, None),
        (AmperfiedChargingStateSensor, "charging_state", 7, "charging"),
        (AmperfiedPhaseSwitchStateSensor, "phase_switch_state", 2, None),
        (AmperfiedPhaseSwitchStateSensor, "phase_switch_state", 3, "3_phases"),
    ],
)
def test_enum_states_are_valid_home_assistant_values(
    sensor_type: type, key: str, value: int | None, expected: str | None
) -> None:
    """Exercise HA's real enum validation, including unknown device values."""
    coordinator = MagicMock()
    coordinator.data = {key: value}
    entity = sensor_type(coordinator, DeviceInfo(), "SERIAL-1")
    entity.entity_id = "sensor.wallbox"
    # Unit translation requires a registered platform, unrelated to enum checks.
    entity._attr_translation_key = None
    assert entity.state == expected


@pytest.mark.parametrize("mode", ["current", "power"])
def test_number_availability_follows_control_mode(mode: str) -> None:
    """Keep both entity IDs, but enable commands only for the selected mode."""
    coordinator = MagicMock()
    coordinator.last_update_success = True
    client = MagicMock()
    client.control_mode = mode
    current = AmperfiedMaxCurrentNumber(
        coordinator, client, DeviceInfo(), "SERIAL-1", 16
    )
    power = AmperfiedMaxPowerNumber(coordinator, client, DeviceInfo(), "SERIAL-1", 16)
    assert current.available is (mode == "current")
    assert power.available is (mode == "power")
    coordinator.last_update_success = False
    assert not current.available
    assert not power.available


def _number(entity_type: type, *args) -> object:
    coordinator = MagicMock()
    coordinator.async_request_refresh = AsyncMock()
    client = MagicMock()
    client.control_mode = "current"
    client.set_max_current = AsyncMock(return_value=True)
    client.set_watchdog_timeout = AsyncMock(return_value=True)
    entity = entity_type(coordinator, client, DeviceInfo(), "SERIAL-1", *args)
    entity.async_write_ha_state = MagicMock()
    return entity


@pytest.mark.parametrize(("value", "allowed"), [(0, True), (7.9, False), (8, True)])
@pytest.mark.asyncio
async def test_max_current_uses_hardware_minimum(value: float, allowed: bool) -> None:
    """Register 101 defines the lowest charging current besides 0 A (off)."""
    entity = _number(AmperfiedMaxCurrentNumber, 16, 8)
    if allowed:
        await entity.async_set_native_value(value)
        entity.client.set_max_current.assert_awaited_once_with(value)
    else:
        with pytest.raises(HomeAssistantError, match="between 8.0 A and 16.0 A"):
            await entity.async_set_native_value(value)
        entity.client.set_max_current.assert_not_awaited()


@pytest.mark.parametrize(("value", "allowed"), [(0, True), (3, False), (30, True)])
@pytest.mark.asyncio
async def test_watchdog_number_validates_and_writes(
    value: float, allowed: bool
) -> None:
    """The watchdog can be disabled or set to a value the heartbeat can keep."""
    entity = _number(AmperfiedWatchdogTimeoutNumber)
    assert entity.unique_id == "SERIAL-1_watchdog_timeout"
    if allowed:
        await entity.async_set_native_value(value)
        entity.client.set_watchdog_timeout.assert_awaited_once_with(value)
    else:
        with pytest.raises(HomeAssistantError, match="Watchdog timeout"):
            await entity.async_set_native_value(value)
        entity.client.set_watchdog_timeout.assert_not_awaited()


def test_charge_cycle_energy_resets_are_not_negative_consumption() -> None:
    """The per-cycle counter restarts at 0 and must be TOTAL_INCREASING."""
    entity = AmperfiedEnergySensor(MagicMock(), DeviceInfo(), "SERIAL-1", "cycle")
    assert entity.state_class is SensorStateClass.TOTAL_INCREASING


def test_mid_sensors_convert_units() -> None:
    from custom_components.amperfied_connect.sensor import (
        MID_SENSORS,
        AmperfiedMidSensor,
    )

    coordinator = MagicMock()
    coordinator.data = {"mid_energy_forward": 12345, "mid_power": 3300}
    by_key = {d.key: d for d in MID_SENSORS}
    energy = AmperfiedMidSensor(
        coordinator, DeviceInfo(), "SERIAL-1", by_key["mid_energy_forward"]
    )
    power = AmperfiedMidSensor(
        coordinator, DeviceInfo(), "SERIAL-1", by_key["mid_power"]
    )
    assert energy.native_value == 12.345
    assert energy.unique_id == "SERIAL-1_mid_energy_forward"
    assert energy.state_class is SensorStateClass.TOTAL_INCREASING
    assert power.native_value == 3300
    coordinator.data = {}
    assert energy.native_value is None


@pytest.mark.parametrize(("raw", "expected"), [(0, True), (4, False), (None, None)])
def test_standby_switch_state(raw: int | None, expected: bool | None) -> None:
    from custom_components.amperfied_connect.switch import AmperfiedStandbySwitch

    coordinator = MagicMock()
    coordinator.data = {"standby_control": raw}
    entity = AmperfiedStandbySwitch(coordinator, MagicMock(), DeviceInfo(), "S")
    assert entity.is_on is expected


@pytest.mark.asyncio
async def test_standby_switch_reports_write_failure() -> None:
    from custom_components.amperfied_connect.switch import AmperfiedStandbySwitch

    coordinator = MagicMock()
    coordinator.data = {"standby_control": 0}
    client = MagicMock()
    client.set_standby_enabled = AsyncMock(return_value=False)
    entity = AmperfiedStandbySwitch(coordinator, client, DeviceInfo(), "S")
    entity.async_write_ha_state = MagicMock()
    with pytest.raises(HomeAssistantError, match="standby"):
        await entity.async_turn_off()
    assert entity.is_on is True


@pytest.mark.asyncio
async def test_stop_charging_button_delegates_and_follows_control_mode() -> None:
    from custom_components.amperfied_connect.button import AmperfiedStopChargingButton

    coordinator = MagicMock()
    coordinator.last_update_success = True
    coordinator.async_stop_charging = AsyncMock()
    client = MagicMock()
    client.control_mode = "current"
    entity = AmperfiedStopChargingButton(coordinator, client, DeviceInfo(), "S")
    assert entity.available is True
    await entity.async_press()
    coordinator.async_stop_charging.assert_awaited_once_with()
    client.control_mode = "power"
    assert entity.available is False
