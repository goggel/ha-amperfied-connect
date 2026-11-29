"""Config flow for Amperfied Wallbox Connect integration."""

from __future__ import annotations

import ipaddress
import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CONF_CONTROL_MODE,
    CONF_MAC_SUFFIX,
    CONF_RESTORE_AFTER_UNPLUG,
    CONTROL_MODE_CURRENT,
    CONTROL_MODE_POWER,
    DEFAULT_CONTROL_MODE,
    DEFAULT_PORT,
    DEFAULT_RESTORE_AFTER_UNPLUG,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .modbus_client import (
    AmperfiedModbusClient,
    AmperfiedModbusError,
    normalize_host,
)

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL_SELECTOR = vol.All(vol.Coerce(int), vol.Range(min=5, max=86400))

# The wallbox host name is "HDM-SMART-CONNECT-" + the last six MAC characters.
_HOSTNAME_PREFIX = "hdm-smart-connect-"
_MAC_SUFFIX_RE = re.compile(rf"{_HOSTNAME_PREFIX}([0-9a-f]{{6}})", re.IGNORECASE)


def _connection_schema(
    host: str | None = None,
    port: int = DEFAULT_PORT,
    scan_interval: int = DEFAULT_SCAN_INTERVAL,
) -> vol.Schema:
    """Build the host/port/interval form.

    Only validators Home Assistant can serialize for the frontend may be used
    here; the host itself is validated in the step (see ``_normalize_input``).
    """
    host_key = (
        vol.Required(CONF_HOST)
        if host is None
        else vol.Required(CONF_HOST, default=host)
    )
    return vol.Schema(
        {
            host_key: cv.string,
            vol.Required(CONF_PORT, default=port): cv.port,
            vol.Optional(
                CONF_SCAN_INTERVAL, default=scan_interval
            ): SCAN_INTERVAL_SELECTOR,
        }
    )


STEP_USER_DATA_SCHEMA = _connection_schema()


def _normalize_input(
    user_input: dict[str, Any], errors: dict[str, str]
) -> dict[str, Any] | None:
    """Return input with a normalized host, or record a host error."""
    try:
        host = normalize_host(user_input[CONF_HOST])
    except ValueError:
        errors[CONF_HOST] = "invalid_host"
        return None
    return {**user_input, CONF_HOST: host}


def _is_ip_address(host: Any) -> bool:
    """Return whether a configured host is a literal IP address."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _mac_suffix_from(*candidates: str | None) -> str | None:
    """Extract the six-character MAC suffix from host names or MAC addresses."""
    for candidate in candidates:
        if candidate and (match := _MAC_SUFFIX_RE.search(candidate)):
            return match.group(1).lower()
    return None


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    Raises CannotConnect if connection or basic communication fails.
    Any other exception propagates as-is to be caught as 'unknown' by the flow.
    """
    _LOGGER.debug("Validating connection to %s:%s", data[CONF_HOST], data[CONF_PORT])
    client = AmperfiedModbusClient(data[CONF_HOST], data[CONF_PORT])

    try:
        if not await client.connect(start_heartbeat=False):
            _LOGGER.debug(
                "Connection test failed for %s:%s", data[CONF_HOST], data[CONF_PORT]
            )
            raise CannotConnect

        # Verify communication by reading the Modbus version register
        _LOGGER.debug("Reading Modbus version to verify communication")
        version = await client.get_modbus_version()
        if version is None:
            _LOGGER.debug("Failed to read Modbus version")
            raise CannotConnect
        _LOGGER.debug("Modbus version: %s", version)

        serial_number = await client.get_serial_number()
        if not serial_number or "\N{REPLACEMENT CHARACTER}" in serial_number:
            _LOGGER.debug("Wallbox did not return a serial number")
            raise CannotConnect
        _LOGGER.debug("Serial number: %s", serial_number)
    except AmperfiedModbusError as err:
        raise CannotConnect from err
    finally:
        await client.close()

    _LOGGER.info("Successfully validated connection to wallbox %s", serial_number)
    return {
        "title": f"Amperfied Wallbox {serial_number}",
        "unique_id": serial_number,
    }


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Amperfied Wallbox Connect."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize discovery state."""
        self._discovered_host: str | None = None
        self._discovered_mac_suffix: str | None = None
        self._discovered_name: str | None = None

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle discovery through the wallbox's mDNS service."""
        return await self._async_handle_discovery(
            str(discovery_info.host),
            _mac_suffix_from(discovery_info.hostname, discovery_info.name),
        )

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle discovery through the wallbox's DHCP hostname."""
        mac_suffix = _mac_suffix_from(discovery_info.hostname)
        if mac_suffix is None and discovery_info.macaddress:
            mac = re.sub(r"[^0-9a-f]", "", discovery_info.macaddress.lower())
            mac_suffix = mac[-6:] if len(mac) >= 6 else None
        return await self._async_handle_discovery(discovery_info.ip, mac_suffix)

    async def _async_handle_discovery(
        self, host: str, mac_suffix: str | None
    ) -> ConfigFlowResult:
        """Offer a discovered wallbox without connecting to it.

        The wallbox accepts a single Modbus connection, so discovery must never
        probe it: that would interrupt this integration or another controller
        (e.g. evcc) that is using the connection. The device is identified by
        its MAC suffix instead and only contacted after the user confirms.
        """
        try:
            host = normalize_host(host)
        except ValueError:
            return self.async_abort(reason="cannot_connect")

        for entry in self._async_current_entries(include_ignore=False):
            if self._entry_matches_discovery(entry, host, mac_suffix):
                return self._async_update_existing_and_abort(entry, host, mac_suffix)

        # Abort for ignored devices and deduplicate parallel zeroconf/DHCP flows.
        await self.async_set_unique_id(
            f"{_HOSTNAME_PREFIX}{mac_suffix}" if mac_suffix else host
        )
        self._abort_if_unique_id_configured()

        self._discovered_host = host
        self._discovered_mac_suffix = mac_suffix
        self._discovered_name = (
            f"{_HOSTNAME_PREFIX}{mac_suffix}".upper() if mac_suffix else host
        )
        self.context["title_placeholders"] = {"name": self._discovered_name}
        return await self.async_step_discovery_confirm()

    @staticmethod
    def _entry_matches_discovery(
        entry: ConfigEntry, host: str, mac_suffix: str | None
    ) -> bool:
        """Return whether a configured entry is the discovered wallbox."""
        entry_host = str(entry.data.get(CONF_HOST, ""))
        if entry_host == host:
            return True
        if mac_suffix is None:
            return False
        return (
            entry.data.get(CONF_MAC_SUFFIX) == mac_suffix
            or _mac_suffix_from(entry_host) == mac_suffix
        )

    def _async_update_existing_and_abort(
        self, entry: ConfigEntry, host: str, mac_suffix: str | None
    ) -> ConfigFlowResult:
        """Remember the MAC suffix and follow IP changes, then abort."""
        updates: dict[str, Any] = {}
        if mac_suffix and entry.data.get(CONF_MAC_SUFFIX) != mac_suffix:
            updates[CONF_MAC_SUFFIX] = mac_suffix
        current_host = entry.data.get(CONF_HOST)
        # Only replace literal IPs: a configured host name is more stable.
        host_changed = current_host != host and _is_ip_address(current_host)
        if host_changed:
            updates[CONF_HOST] = host
        if updates:
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, **updates}
            )
            if host_changed:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason="already_configured")

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm setting up a discovered wallbox, then connect to it."""
        assert self._discovered_host is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            host = self._discovered_host
            try:
                info = await validate_input(
                    self.hass, {CONF_HOST: host, CONF_PORT: DEFAULT_PORT}
                )
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception during discovery")
                errors["base"] = "unknown"
            else:
                mac_data = (
                    {CONF_MAC_SUFFIX: self._discovered_mac_suffix}
                    if self._discovered_mac_suffix
                    else {}
                )
                for entry in self._async_current_entries(include_ignore=False):
                    if entry.unique_id == info["unique_id"]:
                        return self._async_update_existing_and_abort(
                            entry, host, self._discovered_mac_suffix
                        )
                await self.async_set_unique_id(
                    info["unique_id"], raise_on_progress=False
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=info["title"],
                    data={
                        CONF_HOST: host,
                        CONF_PORT: DEFAULT_PORT,
                        CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                        **mac_data,
                    },
                )
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={
                "name": self._discovered_name or self._discovered_host,
                "host": self._discovered_host,
            },
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> AmperfiedOptionsFlow:
        """Return the options flow handler."""
        return AmperfiedOptionsFlow()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of an existing entry."""
        _LOGGER.debug("Starting reconfigure flow")
        reconfigure_entry = self._get_reconfigure_entry()
        scan_interval = reconfigure_entry.options.get(
            CONF_SCAN_INTERVAL,
            reconfigure_entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )

        if user_input is None:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=_connection_schema(
                    reconfigure_entry.data.get(CONF_HOST),
                    reconfigure_entry.data.get(CONF_PORT, DEFAULT_PORT),
                    scan_interval,
                ),
            )

        errors: dict[str, str] = {}
        normalized = _normalize_input(user_input, errors)

        if normalized is not None:
            runtime_client = getattr(
                getattr(reconfigure_entry, "runtime_data", None), "client", None
            )
            try:
                if runtime_client is not None:
                    _LOGGER.debug(
                        "Suspending existing connection for reconfigure validation"
                    )
                    await runtime_client.suspend()
                info = await validate_input(self.hass, normalized)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception during reconfigure")
                errors["base"] = "unknown"
            finally:
                current_client = getattr(
                    getattr(reconfigure_entry, "runtime_data", None), "client", None
                )
                if runtime_client is not None and current_client is runtime_client:
                    restored = await runtime_client.resume()
                    if not restored:
                        _LOGGER.warning(
                            "Could not immediately restore the existing connection"
                        )

            if not errors:
                await self.async_set_unique_id(info["unique_id"])
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data_updates=normalized,
                    options={
                        **reconfigure_entry.options,
                        CONF_SCAN_INTERVAL: normalized.get(
                            CONF_SCAN_INTERVAL, scan_interval
                        ),
                    },
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_connection_schema(
                user_input.get(CONF_HOST),
                user_input.get(CONF_PORT, DEFAULT_PORT),
                user_input.get(CONF_SCAN_INTERVAL, scan_interval),
            ),
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        _LOGGER.debug("Starting user config flow")
        if user_input is None:
            return self.async_show_form(
                step_id="user", data_schema=STEP_USER_DATA_SCHEMA
            )

        errors: dict[str, str] = {}
        normalized = _normalize_input(user_input, errors)

        if normalized is not None:
            try:
                info = await validate_input(self.hass, normalized)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception during config flow")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(info["unique_id"])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=info["title"], data=normalized)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )


class AmperfiedOptionsFlow(config_entries.OptionsFlow):
    """Handle options for Amperfied Wallbox Connect."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(
                title="", data={**self.config_entry.options, **user_input}
            )

        current_scan_interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL,
            self.config_entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )

        schema = {
            vol.Optional(
                CONF_SCAN_INTERVAL, default=current_scan_interval
            ): SCAN_INTERVAL_SELECTOR,
            vol.Optional(
                CONF_RESTORE_AFTER_UNPLUG,
                default=self.config_entry.options.get(
                    CONF_RESTORE_AFTER_UNPLUG, DEFAULT_RESTORE_AFTER_UNPLUG
                ),
            ): bool,
        }
        runtime_data = getattr(self.config_entry, "runtime_data", None)
        if getattr(runtime_data, "supports_phase_switching", False):
            schema[
                vol.Optional(
                    CONF_CONTROL_MODE,
                    default=self.config_entry.options.get(
                        CONF_CONTROL_MODE, DEFAULT_CONTROL_MODE
                    ),
                )
            ] = SelectSelector(
                SelectSelectorConfig(
                    options=[CONTROL_MODE_POWER, CONTROL_MODE_CURRENT],
                    translation_key=CONF_CONTROL_MODE,
                )
            )

        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""
