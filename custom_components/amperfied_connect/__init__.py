"""The Amperfied Wallbox Connect integration."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from homeassistant.components.modbus import async_get_unit
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_CONTROL_MODE,
    CONF_RESTORE_AFTER_UNPLUG,
    CONTROL_MODE_CURRENT,
    DEFAULT_CONTROL_MODE,
    DEFAULT_HW_MAX_CURRENT,
    DEFAULT_HW_MIN_CURRENT,
    DEFAULT_RESTORE_AFTER_UNPLUG,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    ISSUE_TRACKER_URL,
    MID_METER_MIN_LAYOUT,
    MIN_WATCHDOG_TIMEOUT,
    MODEL_MAPPING,
    PHASE_SWITCHING_ITEM_NUMBERS,
    SOCKET_RELEASE_DELAY,
    STANDBY_MIN_LAYOUT,
)
from .modbus_client import (
    UNIT_ID,
    AmperfiedModbusClient,
    connection_params,
    format_layout_version,
)

type AmperfiedConfigEntry = ConfigEntry[AmperfiedRuntimeData]

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.BUTTON,
]

PARALLEL_UPDATES = 1

# Charging states A1/A2: no vehicle connected (EN 61851-1).
UNPLUGGED_CHARGING_STATES = frozenset({2, 3})


@dataclass
class AmperfiedRuntimeData:
    """Runtime data stored on the config entry."""

    client: AmperfiedModbusClient
    coordinator: AmperfiedDataUpdateCoordinator
    device_info: DeviceInfo
    serial_number: str
    hw_max_current: int
    supports_phase_switching: bool
    hw_min_current: int = DEFAULT_HW_MIN_CURRENT
    supports_mid_meter: bool = False
    supports_standby: bool = False
    # Raw identification data read at setup, used by the diagnostics download.
    device_data: dict[str, Any] = field(default_factory=dict)


def _current_limits(raw_min: Any, raw_max: Any) -> tuple[int, int]:
    """Return sane hardware current limits from registers 101 and 100."""
    hw_min = DEFAULT_HW_MIN_CURRENT
    if isinstance(raw_min, int) and DEFAULT_HW_MIN_CURRENT <= raw_min <= (
        DEFAULT_HW_MAX_CURRENT
    ):
        hw_min = raw_min
    elif raw_min is not None:
        _LOGGER.warning(
            "Ignoring undocumented hardware minimum current %r A; using %d A",
            raw_min,
            DEFAULT_HW_MIN_CURRENT,
        )

    hw_max = DEFAULT_HW_MAX_CURRENT
    if isinstance(raw_max, int) and hw_min <= raw_max <= DEFAULT_HW_MAX_CURRENT:
        hw_max = raw_max
    elif raw_max is not None:
        _LOGGER.warning(
            "Ignoring hardware maximum current %r A (below the minimum of %d A or "
            "out of range; check the wallbox rotary switch); using %d A",
            raw_max,
            hw_min,
            DEFAULT_HW_MAX_CURRENT,
        )
    return hw_min, hw_max


class AmperfiedDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching Amperfied data with smart entity subscription tracking."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: AmperfiedConfigEntry,
        client: AmperfiedModbusClient,
        scan_interval: int,
        supports_phase_switching: bool,
        features: frozenset[str] = frozenset(),
    ) -> None:
        """Initialize."""
        self.client = client
        self.supports_phase_switching = supports_phase_switching
        self.features = features
        # Whether to put the charging current back after an unplugged stop.
        self.restore_after_unplug = DEFAULT_RESTORE_AFTER_UNPLUG
        # Current (A) to restore once the vehicle is unplugged, set by
        # async_stop_charging(). None means no stop is pending.
        self.pending_restore_current: float | None = None
        self._restore_failure_logged = False
        self._subscriptions: dict[str, set[str]] = {}  # {data_key: {entity_id, ...}}
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=timedelta(seconds=scan_interval),
            always_update=False,
        )

    def subscribe(self, entity_id: str, data_keys: list[str]) -> None:
        """Register entity's data requirements."""
        for key in data_keys:
            self._subscriptions.setdefault(key, set()).add(entity_id)
        _LOGGER.debug(
            "Entity %s subscribed to %d data keys: %s (total subscribers: %d)",
            entity_id,
            len(data_keys),
            data_keys,
            sum(len(subs) for subs in self._subscriptions.values()),
        )

    def unsubscribe(self, entity_id: str) -> None:
        """Remove entity's subscriptions."""
        removed_count = 0
        for subscribers in self._subscriptions.values():
            if entity_id in subscribers:
                subscribers.discard(entity_id)
                removed_count += 1
        _LOGGER.debug(
            "Entity %s unsubscribed from %d data keys (remaining subscribers: %d)",
            entity_id,
            removed_count,
            sum(len(subs) for subs in self._subscriptions.values()),
        )

    def _get_required_data_keys(self) -> set[str]:
        """Return data keys that have active subscribers."""
        return {key for key, subs in self._subscriptions.items() if subs}

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from Modbus.

        Only fetches data for keys that have active entity subscriptions.
        Falls back to full fetch if no subscriptions exist yet.
        """
        try:
            required_keys = self._get_required_data_keys()

            if not required_keys:
                _LOGGER.debug(
                    "No entity subscriptions yet, using legacy fetch_all_data()"
                )
                data = await self.client.fetch_all_data(
                    supports_phase_switching=self.supports_phase_switching,
                    features=self.features,
                )
            else:
                data = await self.client.fetch_selected_data(required_keys)

            await self._async_restore_after_unplug(data)
            return data
        except Exception as err:
            _LOGGER.warning("Coordinator update failed: %s", err)
            raise UpdateFailed(f"Error communicating with device: {err}") from err

    async def async_stop_charging(self) -> None:
        """Stop charging by writing 0 A and remember the limit for later.

        The previous limit is put back by _async_restore_after_unplug() once
        the vehicle is disconnected, so the next session can start normally.
        """
        current = (self.data or {}).get("max_current")
        if not await self.client.set_max_current(0):
            raise HomeAssistantError("Failed to stop charging")
        if isinstance(current, (int, float)) and current > 0:
            self.pending_restore_current = float(current)
        self._restore_failure_logged = False
        await self.async_request_refresh()

    async def _async_restore_after_unplug(self, data: dict[str, Any]) -> None:
        """Restore the charging limit once a stopped session has ended."""
        pending = self.pending_restore_current
        if pending is None:
            return

        # Someone (user or automation) changed the limit on purpose: forget the
        # remembered value instead of overriding that choice.
        current = data.get("max_current")
        if isinstance(current, (int, float)) and current > 0:
            self.pending_restore_current = None
            return

        if not self.restore_after_unplug:
            return
        if data.get("charging_state") not in UNPLUGGED_CHARGING_STATES:
            return

        if await self.client.set_max_current(pending):
            _LOGGER.info(
                "Vehicle unplugged: restored charging current to %.1f A", pending
            )
            self.pending_restore_current = None
            data["max_current"] = pending
        elif not self._restore_failure_logged:
            self._restore_failure_logged = True
            _LOGGER.warning(
                "Could not restore the charging current to %.1f A; retrying on the "
                "next update",
                pending,
            )


async def async_reload_entry(hass: HomeAssistant, entry: AmperfiedConfigEntry) -> None:
    """Reload the config entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: AmperfiedConfigEntry) -> bool:
    """Set up Amperfied Wallbox Connect from a config entry."""
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]

    _LOGGER.debug("Setting up Amperfied Wallbox at %s:%s", host, port)
    try:
        # Home Assistant releases the unit when the entry unloads or setup fails.
        unit = async_get_unit(hass, entry, connection_params(host, port), UNIT_ID)
    except HomeAssistantError as err:
        # Another integration uses this host and port with other link settings.
        raise ConfigEntryNotReady(str(err)) from err
    client = AmperfiedModbusClient(unit, f"{host}:{port}")

    try:
        return await _async_setup_entry(hass, entry, client)
    except BaseException:
        # Cancellation and platform setup failures must also stop the heartbeat
        # and drop the only TCP connection before Home Assistant retries.
        await client.close()
        raise


async def _async_setup_entry(
    hass: HomeAssistant,
    entry: AmperfiedConfigEntry,
    client: AmperfiedModbusClient,
) -> bool:
    """Set up the entry while the caller owns failure cleanup."""
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]

    try:
        _LOGGER.debug("Fetching device info from wallbox")
        device_data = await client.fetch_device_info()
    except Exception as err:
        raise ConfigEntryNotReady(f"Cannot connect to {host}:{port}: {err}") from err
    client.start_heartbeat()

    try:
        serial_number = device_data.get("serial_number")
        firmware_version = device_data.get("firmware_version")
        item_number = device_data.get("item_number")
        layout_version = format_layout_version(device_data.get("modbus_version"))
        hw_min_current, hw_max_current = _current_limits(
            device_data.get("hw_min_current"), device_data.get("hw_max_current")
        )
        client.hw_min_current = hw_min_current
        client.hw_max_current = hw_max_current

        if not serial_number or "\N{REPLACEMENT CHARACTER}" in serial_number:
            raise ConfigEntryError("Wallbox did not return a hardware serial number")

        duplicate = next(
            (
                candidate
                for candidate in hass.config_entries.async_entries(DOMAIN)
                if candidate.entry_id != entry.entry_id
                and candidate.unique_id == serial_number
            ),
            None,
        )
        if duplicate is not None:
            raise ConfigEntryError(
                f"Wallbox {serial_number} is already configured by another entry"
            )
        if entry.unique_id != serial_number:
            hass.config_entries.async_update_entry(entry, unique_id=serial_number)

        if item_number in MODEL_MAPPING:
            supports_phase_switching = item_number in PHASE_SWITCHING_ITEM_NUMBERS
        else:
            supports_phase_switching = await client.probe_phase_switching()
            _LOGGER.warning(
                "Unknown Amperfied item number %r (serial %s, firmware %s, Modbus "
                "register layout %s). Phase switching was %s by probing register "
                "5001, so the solar/phase-switching entities are %s. If this does "
                "not match your wallbox, please report these details at %s",
                item_number,
                serial_number,
                firmware_version,
                layout_version,
                "detected" if supports_phase_switching else "not detected",
                "enabled" if supports_phase_switching else "not created",
                ISSUE_TRACKER_URL,
            )

        # Optional features are gated by the layout version and then probed,
        # because units report a layout without implementing every register.
        layout_raw = device_data.get("modbus_version")
        layout_int = layout_raw if isinstance(layout_raw, int) else 0
        supports_mid_meter = (
            layout_int >= MID_METER_MIN_LAYOUT and await client.probe_mid_meter()
        )
        supports_standby = (
            layout_int >= STANDBY_MIN_LAYOUT and await client.probe_standby()
        )
        features = frozenset(
            name
            for name, enabled in (
                ("mid_meter", supports_mid_meter),
                ("standby", supports_standby),
            )
            if enabled
        )

        watchdog_timeout = device_data.get("watchdog_timeout")
        if watchdog_timeout is not None and 0 < watchdog_timeout < (
            MIN_WATCHDOG_TIMEOUT
        ):
            _LOGGER.warning(
                "The wallbox watchdog timeout (register 257) is only %.3f s. That "
                "is too short to keep alive reliably, so the wallbox may fall back "
                "to its FailSafe current. Set it to 0 (off) or at least %.0f s with "
                "the 'Watchdog timeout' entity",
                watchdog_timeout,
                MIN_WATCHDOG_TIMEOUT,
            )

        client.control_mode = (
            entry.options.get(CONF_CONTROL_MODE, DEFAULT_CONTROL_MODE)
            if supports_phase_switching
            else CONTROL_MODE_CURRENT
        )

        model_name = (
            MODEL_MAPPING.get(item_number, f"Unknown ({item_number})")
            if item_number
            else "Unknown"
        )

        _LOGGER.info(
            "Found Amperfied Wallbox: serial=%s, model=%s, firmware=%s, "
            "layout=%s, current=%d-%dA, watchdog=%ss",
            serial_number,
            model_name,
            firmware_version,
            layout_version,
            hw_min_current,
            hw_max_current,
            watchdog_timeout,
        )

        configuration_host = host
        try:
            host_ip = ipaddress.ip_address(host)
        except ValueError:
            host_ip = None
        if host_ip is not None and host_ip.version == 6:
            configuration_host = f"[{host.replace('%', '%25')}]"

        device_info = DeviceInfo(
            identifiers={(DOMAIN, serial_number)},
            name=f"Wallbox {serial_number}",
            manufacturer="Amperfied",
            model=model_name,
            sw_version=firmware_version,
            serial_number=serial_number,
            configuration_url=f"http://{configuration_host}",
        )

        # Read scan_interval from options first (set via OptionsFlow), fall back to entry.data
        scan_interval = entry.options.get(
            CONF_SCAN_INTERVAL,
            entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
        _LOGGER.debug("Creating data coordinator with %ds scan interval", scan_interval)
        coordinator = AmperfiedDataUpdateCoordinator(
            hass,
            entry,
            client,
            scan_interval,
            supports_phase_switching,
            features,
        )
        coordinator.restore_after_unplug = entry.options.get(
            CONF_RESTORE_AFTER_UNPLUG, DEFAULT_RESTORE_AFTER_UNPLUG
        )
        await coordinator.async_config_entry_first_refresh()

    except ConfigEntryError:
        raise
    except Exception as err:
        raise ConfigEntryNotReady(f"Failed to set up device: {err}") from err

    entry.runtime_data = AmperfiedRuntimeData(
        client=client,
        coordinator=coordinator,
        device_info=device_info,
        serial_number=serial_number,
        hw_max_current=hw_max_current,
        supports_phase_switching=supports_phase_switching,
        hw_min_current=hw_min_current,
        supports_mid_meter=supports_mid_meter,
        supports_standby=supports_standby,
        device_data=device_data,
    )

    _LOGGER.debug("Setting up platforms: %s", PLATFORMS)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    _LOGGER.info("Amperfied Wallbox integration setup complete for %s", serial_number)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AmperfiedConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.debug("Unloading Amperfied Wallbox integration")
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.client.close()
        # Give the wallbox time to release the TCP socket before a reload opens a
        # new one (it only accepts one connection).
        await asyncio.sleep(SOCKET_RELEASE_DELAY)
        _LOGGER.info("Amperfied Wallbox integration unloaded")

    return unload_ok
