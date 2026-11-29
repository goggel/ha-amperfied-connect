"""Sensor platform for Amperfied Wallbox Connect."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import AmperfiedDataUpdateCoordinator
from .const import (
    CHARGING_STATES,
    PHASE_SWITCH_STATES,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Amperfied sensors from a config entry."""
    runtime_data = config_entry.runtime_data
    coordinator: AmperfiedDataUpdateCoordinator = runtime_data.coordinator
    device_info: DeviceInfo = runtime_data.device_info
    serial_number: str = runtime_data.serial_number

    entities: list[SensorEntity] = [
        AmperfiedChargingStateSensor(coordinator, device_info, serial_number),
        AmperfiedCurrentSensor(coordinator, device_info, serial_number, "l1"),
        AmperfiedCurrentSensor(coordinator, device_info, serial_number, "l2"),
        AmperfiedCurrentSensor(coordinator, device_info, serial_number, "l3"),
        AmperfiedVoltageSensor(coordinator, device_info, serial_number, "l1"),
        AmperfiedVoltageSensor(coordinator, device_info, serial_number, "l2"),
        AmperfiedVoltageSensor(coordinator, device_info, serial_number, "l3"),
        AmperfiedPowerSensor(coordinator, device_info, serial_number, "total"),
        AmperfiedPowerSensor(coordinator, device_info, serial_number, "l1"),
        AmperfiedPowerSensor(coordinator, device_info, serial_number, "l2"),
        AmperfiedPowerSensor(coordinator, device_info, serial_number, "l3"),
        AmperfiedTemperatureSensor(coordinator, device_info, serial_number),
        AmperfiedEnergySensor(coordinator, device_info, serial_number, "poweron"),
        AmperfiedEnergySensor(coordinator, device_info, serial_number, "installation"),
        AmperfiedEnergySensor(coordinator, device_info, serial_number, "cycle"),
        AmperfiedHardwareMaxCurrentSensor(coordinator, device_info, serial_number),
    ]

    if runtime_data.supports_mid_meter:
        entities.extend(
            AmperfiedMidSensor(coordinator, device_info, serial_number, description)
            for description in MID_SENSORS
        )

    # Add phase switch state sensor if available (solar/solar pro models)
    if runtime_data.supports_phase_switching:
        entities.append(
            AmperfiedPhaseSwitchStateSensor(coordinator, device_info, serial_number)
        )
        entities.append(
            AmperfiedMaxPowerSetSensor(coordinator, device_info, serial_number)
        )

    async_add_entities(entities)


@dataclass(frozen=True)
class AmperfiedMidSensorDescription:
    """Description of a sensor backed by the internal MID meter."""

    key: str
    device_class: SensorDeviceClass
    unit: str
    state_class: SensorStateClass
    divisor: float = 1.0
    enabled_default: bool = True


MID_SENSORS: tuple[AmperfiedMidSensorDescription, ...] = (
    AmperfiedMidSensorDescription(
        "mid_power",
        SensorDeviceClass.POWER,
        UnitOfPower.WATT,
        SensorStateClass.MEASUREMENT,
    ),
    AmperfiedMidSensorDescription(
        "mid_energy_forward",
        SensorDeviceClass.ENERGY,
        UnitOfEnergy.KILO_WATT_HOUR,
        SensorStateClass.TOTAL_INCREASING,
        divisor=1000.0,
    ),
    AmperfiedMidSensorDescription(
        "mid_energy_reverse",
        SensorDeviceClass.ENERGY,
        UnitOfEnergy.KILO_WATT_HOUR,
        SensorStateClass.TOTAL_INCREASING,
        divisor=1000.0,
        enabled_default=False,
    ),
    *(
        AmperfiedMidSensorDescription(
            f"mid_current_{phase}",
            SensorDeviceClass.CURRENT,
            UnitOfElectricCurrent.AMPERE,
            SensorStateClass.MEASUREMENT,
            enabled_default=False,
        )
        for phase in ("l1", "l2", "l3")
    ),
    *(
        AmperfiedMidSensorDescription(
            f"mid_voltage_{phase}",
            SensorDeviceClass.VOLTAGE,
            UnitOfElectricPotential.VOLT,
            SensorStateClass.MEASUREMENT,
            enabled_default=False,
        )
        for phase in ("l1", "l2", "l3")
    ),
)


class AmperfiedSensorBase(CoordinatorEntity, SensorEntity):
    """Base class for Amperfied sensors."""

    _attr_has_entity_name = True
    _required_data_keys: list[str] = []
    coordinator: AmperfiedDataUpdateCoordinator

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_device_info = device_info
        self._serial_number = serial_number

    def _unique_id(self, suffix: str) -> str:
        """Build a stable unique_id based on serial number."""
        return f"{self._serial_number}_{suffix}"

    async def async_added_to_hass(self) -> None:
        """Register data subscriptions when entity is added."""
        await super().async_added_to_hass()
        if self._required_data_keys:
            self.coordinator.subscribe(self.entity_id, self._required_data_keys)

    async def async_will_remove_from_hass(self) -> None:
        """Unregister subscriptions when entity is removed."""
        self.coordinator.unsubscribe(self.entity_id)
        await super().async_will_remove_from_hass()


class AmperfiedChargingStateSensor(AmperfiedSensorBase):
    """Charging state sensor."""

    _attr_translation_key = "charging_state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(CHARGING_STATES.values())
    _required_data_keys = ["charging_state"]

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self._attr_unique_id = self._unique_id("charging_state")

    @property
    def native_value(self) -> str | None:
        """Return the state of the sensor."""
        state = self.coordinator.data.get("charging_state")
        if state is None:
            return None
        return CHARGING_STATES.get(state)


class AmperfiedCurrentSensor(AmperfiedSensorBase):
    """Current sensor for a specific phase."""

    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
        phase: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self.phase = phase
        self._attr_translation_key = f"current_{phase}"
        self._attr_unique_id = self._unique_id(f"current_{phase}")
        self._required_data_keys = [f"current_{phase}"]

    @property
    def native_value(self) -> float | None:
        """Return the current value."""
        return self.coordinator.data.get(f"current_{self.phase}")


class AmperfiedVoltageSensor(AmperfiedSensorBase):
    """Voltage sensor for a specific phase."""

    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
        phase: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self.phase = phase
        self._attr_translation_key = f"voltage_{phase}"
        self._attr_unique_id = self._unique_id(f"voltage_{phase}")
        self._required_data_keys = [f"voltage_{phase}"]

    @property
    def native_value(self) -> int | None:
        """Return the voltage value."""
        return self.coordinator.data.get(f"voltage_{self.phase}")


class AmperfiedPowerSensor(AmperfiedSensorBase):
    """Power sensor."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
        phase: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self.phase = phase
        if phase == "total":
            self._attr_translation_key = "power"
            self._attr_unique_id = self._unique_id("power")
            self._required_data_keys = ["power"]
        else:
            self._attr_translation_key = f"power_{phase}"
            self._attr_unique_id = self._unique_id(f"power_{phase}")
            self._attr_entity_registry_enabled_default = False
            self._required_data_keys = [f"power_{phase}"]

    @property
    def native_value(self) -> int | None:
        """Return the power value."""
        if self.phase == "total":
            return self.coordinator.data.get("power")
        return self.coordinator.data.get(f"power_{self.phase}")


class AmperfiedTemperatureSensor(AmperfiedSensorBase):
    """Temperature sensor."""

    _attr_translation_key = "temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_entity_registry_enabled_default = False
    _required_data_keys = ["temperature"]

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self._attr_unique_id = self._unique_id("temperature")

    @property
    def native_value(self) -> float | None:
        """Return the temperature value."""
        return self.coordinator.data.get("temperature")


class AmperfiedHardwareMaxCurrentSensor(AmperfiedSensorBase):
    """Hardware maximum current sensor (configured via hardware switch)."""

    _attr_translation_key = "hw_max_current"
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _required_data_keys = ["hw_max_current"]

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self._attr_unique_id = self._unique_id("hw_max_current")

    @property
    def native_value(self) -> int | None:
        """Return the hardware max current value."""
        return self.coordinator.data.get("hw_max_current")


class AmperfiedEnergySensor(AmperfiedSensorBase):
    """Energy sensor."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
        energy_type: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self.energy_type = energy_type
        self._required_data_keys = [f"energy_{energy_type}"]
        if energy_type == "poweron":
            self._attr_translation_key = "energy_poweron"
            self._attr_unique_id = self._unique_id("energy_poweron")
            self._attr_entity_registry_enabled_default = False
        elif energy_type == "installation":
            self._attr_translation_key = "energy_installation"
            self._attr_unique_id = self._unique_id("energy_installation")
            self._attr_entity_registry_enabled_default = False
        else:  # cycle
            # Restarts at 0 for every charging cycle; TOTAL_INCREASING treats
            # that drop as a meter reset instead of negative consumption.
            self._attr_translation_key = "energy_cycle"
            self._attr_unique_id = self._unique_id("energy_cycle")

    @property
    def native_value(self) -> float | None:
        """Return the energy value in kWh."""
        value = self.coordinator.data.get(f"energy_{self.energy_type}")
        if value is None:
            return None
        return float(value) / 1000


class AmperfiedPhaseSwitchStateSensor(AmperfiedSensorBase):
    """Phase switch state sensor."""

    _attr_translation_key = "phase_switch_state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(PHASE_SWITCH_STATES.values())
    _required_data_keys = ["phase_switch_state"]

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self._attr_unique_id = self._unique_id("phase_switch_state")

    @property
    def native_value(self) -> str | None:
        """Return the phase switch state."""
        state = self.coordinator.data.get("phase_switch_state")
        if state is None:
            return None
        return PHASE_SWITCH_STATES.get(state)


class AmperfiedMaxPowerSetSensor(AmperfiedSensorBase):
    """Maximum power set sensor (read-back of register 500)."""

    _attr_translation_key = "max_power_set"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_entity_registry_enabled_default = False
    _required_data_keys = ["max_power_set"]

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self._attr_unique_id = self._unique_id("max_power_set")

    @property
    def native_value(self) -> int | None:
        """Return the maximum power set value."""
        return self.coordinator.data.get("max_power_set")


class AmperfiedMidSensor(AmperfiedSensorBase):
    """Measurement of the optional internal MID meter (billing grade)."""

    def __init__(
        self,
        coordinator: AmperfiedDataUpdateCoordinator,
        device_info: DeviceInfo,
        serial_number: str | None,
        description: AmperfiedMidSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_info, serial_number)
        self._description = description
        self._attr_translation_key = description.key
        self._attr_unique_id = self._unique_id(description.key)
        self._attr_device_class = description.device_class
        self._attr_state_class = description.state_class
        self._attr_native_unit_of_measurement = description.unit
        self._attr_entity_registry_enabled_default = description.enabled_default
        self._required_data_keys = [description.key]

    @property
    def native_value(self) -> float | int | None:
        """Return the measured value in the sensor's unit."""
        value = self.coordinator.data.get(self._description.key)
        if value is None:
            return None
        if self._description.divisor != 1.0:
            return float(value) / self._description.divisor
        return value
