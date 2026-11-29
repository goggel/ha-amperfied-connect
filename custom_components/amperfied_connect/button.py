"""Button platform for Amperfied Wallbox Connect."""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import AmperfiedDataUpdateCoordinator
from .const import CONTROL_MODE_CURRENT, DOMAIN
from .modbus_client import AmperfiedModbusClient

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Amperfied button entities from a config entry."""
    runtime_data = config_entry.runtime_data
    async_add_entities(
        [
            AmperfiedStopChargingButton(
                runtime_data.coordinator,
                runtime_data.client,
                runtime_data.device_info,
                runtime_data.serial_number,
            )
        ]
    )
    if not runtime_data.supports_phase_switching:
        return

    unique_id = f"{runtime_data.serial_number}_disconnect_simulation"

    # The command used to be exposed as a switch. A platform cannot migrate an
    # entity between domains, so remove the obsolete registry entry before the
    # replacement button is added.
    registry = er.async_get(hass)
    old_entity_id = registry.async_get_entity_id("switch", DOMAIN, unique_id)
    if old_entity_id is not None:
        registry.async_remove(old_entity_id)

    async_add_entities(
        [
            AmperfiedDisconnectSimulationButton(
                runtime_data.coordinator,
                runtime_data.client,
                runtime_data.device_info,
                runtime_data.serial_number,
            )
        ]
    )


class AmperfiedDisconnectSimulationButton(CoordinatorEntity, ButtonEntity):
    """Trigger a momentary disconnect simulation; it is not a persistent setting."""

    _attr_has_entity_name = True
    _attr_translation_key = "disconnect_simulation"
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        client: AmperfiedModbusClient,
        device_info: DeviceInfo,
        serial_number: str,
    ) -> None:
        """Initialize the button."""
        super().__init__(coordinator)
        self.client = client
        self._attr_device_info = device_info
        self._attr_unique_id = f"{serial_number}_disconnect_simulation"

    async def async_press(self) -> None:
        """Send the documented disconnect simulation command value."""
        _LOGGER.debug("Triggering disconnect simulation")
        if not await self.client.set_disconnect_simulation(True):
            raise HomeAssistantError("Failed to trigger disconnect simulation")
        await self.coordinator.async_request_refresh()


class AmperfiedStopChargingButton(CoordinatorEntity, ButtonEntity):
    """Stop the running session by setting the charging current to 0 A.

    The previous current limit is put back after the vehicle is unplugged (see
    the "Restore charging current after unplugging" option), so the next
    session can start without touching any setting. This is separate from the
    remote lock, which blocks the wallbox as a whole.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "stop_charging"
    _required_data_keys = ["max_current", "charging_state"]
    coordinator: AmperfiedDataUpdateCoordinator

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        client: AmperfiedModbusClient,
        device_info: DeviceInfo,
        serial_number: str,
    ) -> None:
        """Initialize the button."""
        super().__init__(coordinator)
        self.client = client
        self._attr_device_info = device_info
        self._attr_unique_id = f"{serial_number}_stop_charging"

    async def async_added_to_hass(self) -> None:
        """Register data subscriptions when entity is added."""
        await super().async_added_to_hass()
        self.coordinator.subscribe(self.entity_id, self._required_data_keys)

    async def async_will_remove_from_hass(self) -> None:
        """Unregister subscriptions when entity is removed."""
        self.coordinator.unsubscribe(self.entity_id)
        await super().async_will_remove_from_hass()

    @property
    def available(self) -> bool:
        """The current command is only allowed in current control mode."""
        return super().available and self.client.control_mode == CONTROL_MODE_CURRENT

    async def async_press(self) -> None:
        """Set the charging current to 0 A and remember the previous limit."""
        _LOGGER.debug("Stopping charging")
        await self.coordinator.async_stop_charging()
