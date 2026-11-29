"""Config-flow identity tests."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.helpers import config_validation as cv

from custom_components.amperfied_connect import config_flow
from custom_components.amperfied_connect.const import (
    CONF_CONTROL_MODE,
    CONF_MAC_SUFFIX,
)
from custom_components.amperfied_connect.modbus_client import (
    AmperfiedConnectionError,
)


@pytest.mark.asyncio
async def test_validate_input_requires_hardware_serial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mutable host must never become the config-entry unique ID."""
    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.get_modbus_version = AsyncMock(return_value=1)
    client.get_serial_number = AsyncMock(return_value=None)
    client.close = AsyncMock()
    monkeypatch.setattr(config_flow, "AmperfiedModbusClient", lambda *_: client)

    with pytest.raises(config_flow.CannotConnect):
        await config_flow.validate_input(
            MagicMock(), {CONF_HOST: "192.0.2.10", CONF_PORT: 502}
        )
    client.close.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_validate_input_uses_serial_as_unique_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hardware serial should identify both flow and entities."""
    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.get_modbus_version = AsyncMock(return_value=1)
    client.get_serial_number = AsyncMock(return_value="SERIAL-1")
    client.close = AsyncMock()
    monkeypatch.setattr(config_flow, "AmperfiedModbusClient", lambda *_: client)

    result = await config_flow.validate_input(
        MagicMock(), {CONF_HOST: "192.0.2.10", CONF_PORT: 502}
    )

    assert result["unique_id"] == "SERIAL-1"
    client.connect.assert_awaited_once_with(start_heartbeat=False)


@pytest.mark.asyncio
async def test_validate_input_maps_modbus_failure_to_cannot_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transport errors should use the actionable cannot-connect flow error."""
    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.get_modbus_version = AsyncMock(
        side_effect=AmperfiedConnectionError("offline")
    )
    client.close = AsyncMock()
    monkeypatch.setattr(config_flow, "AmperfiedModbusClient", lambda *_: client)

    with pytest.raises(config_flow.CannotConnect):
        await config_flow.validate_input(
            MagicMock(), {CONF_HOST: "192.0.2.10", CONF_PORT: 502}
        )
    client.close.assert_awaited_once_with()


@pytest.mark.parametrize("port", [0, 65536])
def test_config_schema_rejects_invalid_ports(port: int) -> None:
    """Malformed ports must be rejected before connection attempts."""
    with pytest.raises(vol.Invalid):
        config_flow.STEP_USER_DATA_SCHEMA({CONF_HOST: "wallbox.local", CONF_PORT: port})


@pytest.mark.parametrize("host", ["http://wallbox.local", "wallbox.local\nforged"])
@pytest.mark.asyncio
async def test_user_step_rejects_unsafe_hosts_without_connecting(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """URLs and log-control payloads become a host field error."""
    validate = AsyncMock()
    monkeypatch.setattr(config_flow, "validate_input", validate)
    flow = config_flow.ConfigFlow()
    flow.async_show_form = MagicMock(return_value={"type": "form"})

    await flow.async_step_user({CONF_HOST: host, CONF_PORT: 502})

    validate.assert_not_awaited()
    assert flow.async_show_form.call_args.kwargs["errors"] == {
        CONF_HOST: "invalid_host"
    }


@pytest.mark.asyncio
async def test_user_step_stores_normalized_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whitespace around the host must not end up in the entry."""
    monkeypatch.setattr(
        config_flow,
        "validate_input",
        AsyncMock(return_value={"title": "Wallbox", "unique_id": "S1"}),
    )
    flow = config_flow.ConfigFlow()
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()
    flow.async_create_entry = MagicMock(return_value={"type": "create_entry"})

    await flow.async_step_user({CONF_HOST: " 192.0.2.10 ", CONF_PORT: 502})

    assert flow.async_create_entry.call_args.kwargs["data"][CONF_HOST] == ("192.0.2.10")


def _serialize(schema: vol.Schema) -> list:
    """Serialize a form schema exactly like Home Assistant's flow API does."""
    try:  # newer Home Assistant releases
        import probatio

        return probatio.to_field_list(schema, custom_serializer=cv.custom_serializer)
    except ImportError:  # older releases
        import voluptuous_serialize

        return voluptuous_serialize.convert(
            schema, custom_serializer=cv.custom_serializer
        )


@pytest.mark.asyncio
async def test_all_flow_forms_can_be_serialized_for_the_frontend() -> None:
    """Custom validators in a form schema break the UI with a 500 error."""
    _serialize(config_flow.STEP_USER_DATA_SCHEMA)

    flow = MagicMock()
    entry = flow._get_reconfigure_entry.return_value
    entry.data = {CONF_HOST: "wallbox.local", CONF_PORT: 502}
    entry.options = {}
    await config_flow.ConfigFlow.async_step_reconfigure(flow)
    _serialize(flow.async_show_form.call_args.kwargs["data_schema"])

    options_flow = MagicMock()
    options_flow.config_entry.data = {}
    options_flow.config_entry.options = {}
    options_flow.config_entry.runtime_data.supports_phase_switching = True
    await config_flow.AmperfiedOptionsFlow.async_step_init(options_flow)
    _serialize(options_flow.async_show_form.call_args.kwargs["data_schema"])


@pytest.mark.asyncio
async def test_validate_input_rejects_malformed_device_serial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Untrusted device identity must not flow into logs or entity identifiers."""
    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.get_modbus_version = AsyncMock(return_value=1)
    client.get_serial_number = AsyncMock(
        return_value="SERIAL\N{REPLACEMENT CHARACTER}FORGED"
    )
    client.close = AsyncMock()
    monkeypatch.setattr(config_flow, "AmperfiedModbusClient", lambda *_: client)

    with pytest.raises(config_flow.CannotConnect):
        await config_flow.validate_input(
            MagicMock(), {CONF_HOST: "192.0.2.10", CONF_PORT: 502}
        )


@pytest.mark.asyncio
async def test_failed_reconfigure_restores_runtime_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rejected endpoint must not leave the existing integration suspended."""
    runtime_client = MagicMock()
    runtime_client.suspend = AsyncMock()
    runtime_client.resume = AsyncMock(return_value=True)
    entry = MagicMock()
    entry.data = {CONF_HOST: "192.0.2.10", CONF_PORT: 502}
    entry.options = {}
    entry.runtime_data.client = runtime_client

    flow = MagicMock()
    flow.hass = MagicMock()
    flow._get_reconfigure_entry.return_value = entry
    flow.async_show_form.return_value = {"type": "form"}
    monkeypatch.setattr(
        config_flow,
        "validate_input",
        AsyncMock(side_effect=config_flow.CannotConnect),
    )

    result = await config_flow.ConfigFlow.async_step_reconfigure(
        flow, {CONF_HOST: "192.0.2.20", CONF_PORT: 502}
    )

    assert result == {"type": "form"}
    runtime_client.suspend.assert_awaited_once_with()
    runtime_client.resume.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_reconfigure_default_uses_active_options_interval() -> None:
    """Host edits must start from the effective polling interval."""
    flow = MagicMock()
    entry = flow._get_reconfigure_entry.return_value
    entry.data = {CONF_HOST: "wallbox.local", CONF_PORT: 502, CONF_SCAN_INTERVAL: 30}
    entry.options = {CONF_SCAN_INTERVAL: 60}
    await config_flow.ConfigFlow.async_step_reconfigure(flow)
    schema = flow.async_show_form.call_args.kwargs["data_schema"]
    assert (
        schema({CONF_HOST: "wallbox.local", CONF_PORT: 502})[CONF_SCAN_INTERVAL] == 60
    )


@pytest.mark.asyncio
async def test_reconfigure_without_interval_preserves_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct host submissions preserve interval and unrelated options."""
    flow = MagicMock()
    flow.async_set_unique_id = AsyncMock()
    entry = flow._get_reconfigure_entry.return_value
    entry.data = {CONF_HOST: "wallbox.local", CONF_PORT: 502, CONF_SCAN_INTERVAL: 30}
    entry.options = {CONF_SCAN_INTERVAL: 60, CONF_CONTROL_MODE: "power"}
    entry.runtime_data = None
    monkeypatch.setattr(
        config_flow, "validate_input", AsyncMock(return_value={"unique_id": "SERIAL-1"})
    )
    await config_flow.ConfigFlow.async_step_reconfigure(
        flow, {CONF_HOST: "new-wallbox.local", CONF_PORT: 502}
    )
    options = flow.async_update_reload_and_abort.call_args.kwargs["options"]
    assert options == {CONF_SCAN_INTERVAL: 60, CONF_CONTROL_MODE: "power"}


@pytest.mark.asyncio
async def test_reconfigure_does_not_resume_replaced_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reload during validation transfers ownership to a different client."""
    flow = MagicMock()
    entry = flow._get_reconfigure_entry.return_value
    entry.data = {CONF_HOST: "wallbox.local", CONF_PORT: 502}
    entry.options = {}
    old_client = MagicMock()
    old_client.suspend = AsyncMock()
    old_client.resume = AsyncMock()
    entry.runtime_data.client = old_client

    async def validate(*_):
        entry.runtime_data.client = MagicMock()
        raise config_flow.CannotConnect

    monkeypatch.setattr(config_flow, "validate_input", validate)
    await config_flow.ConfigFlow.async_step_reconfigure(
        flow, {CONF_HOST: "wallbox.local", CONF_PORT: 502}
    )
    old_client.suspend.assert_awaited_once_with()
    old_client.resume.assert_not_awaited()


@pytest.mark.parametrize("solar", [False, True])
@pytest.mark.asyncio
async def test_options_offer_control_mode_only_for_solar(solar: bool) -> None:
    """Solar models default to power control and can select current control."""
    flow = MagicMock()
    entry = flow.config_entry
    entry.data = {}
    entry.options = {}
    entry.runtime_data.supports_phase_switching = solar
    await config_flow.AmperfiedOptionsFlow.async_step_init(flow)
    schema = flow.async_show_form.call_args.kwargs["data_schema"]
    data = schema({})
    if solar:
        assert data[CONF_CONTROL_MODE] == "power"
        assert schema({CONF_CONTROL_MODE: "current"})[CONF_CONTROL_MODE] == "current"
        with pytest.raises(vol.Invalid):
            schema({CONF_CONTROL_MODE: "invalid"})
    else:
        assert CONF_CONTROL_MODE not in data


@pytest.mark.asyncio
async def test_options_interval_edit_preserves_control_mode() -> None:
    """Options submissions must retain any fields not present in the form."""
    flow = MagicMock()
    flow.config_entry.options = {CONF_CONTROL_MODE: "power", CONF_SCAN_INTERVAL: 30}
    await config_flow.AmperfiedOptionsFlow.async_step_init(
        flow, {CONF_SCAN_INTERVAL: 60}
    )
    flow.async_create_entry.assert_called_once_with(
        title="", data={CONF_CONTROL_MODE: "power", CONF_SCAN_INTERVAL: 60}
    )


@pytest.mark.asyncio
async def test_successful_reconfigure_verifies_serial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconfigure must reject changing the entry to another physical device."""
    runtime_client = MagicMock()
    runtime_client.suspend = AsyncMock()
    runtime_client.resume = AsyncMock(return_value=True)
    entry = MagicMock()
    entry.data = {CONF_HOST: "192.0.2.10", CONF_PORT: 502}
    entry.options = {}
    entry.runtime_data.client = runtime_client

    flow = MagicMock()
    flow.hass = MagicMock()
    flow._get_reconfigure_entry.return_value = entry
    flow.async_set_unique_id = AsyncMock()
    flow.async_update_reload_and_abort.return_value = {"type": "abort"}
    monkeypatch.setattr(
        config_flow,
        "validate_input",
        AsyncMock(return_value={"unique_id": "SERIAL-1", "title": "Wallbox"}),
    )

    result = await config_flow.ConfigFlow.async_step_reconfigure(
        flow, {CONF_HOST: "192.0.2.20", CONF_PORT: 502}
    )

    assert result == {"type": "abort"}
    flow.async_set_unique_id.assert_awaited_once_with("SERIAL-1")
    flow._abort_if_unique_id_mismatch.assert_called_once_with()
    runtime_client.resume.assert_awaited_once_with()


def _patch_validate(monkeypatch: pytest.MonkeyPatch, **kwargs) -> AsyncMock:
    validate = AsyncMock(**kwargs)
    monkeypatch.setattr(config_flow, "validate_input", validate)
    return validate


def _discovery_flow(entries: list | None = None) -> config_flow.ConfigFlow:
    flow = config_flow.ConfigFlow()
    flow.hass = MagicMock()
    flow.context = {}
    flow._async_current_entries = MagicMock(return_value=entries or [])
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()
    flow.async_show_form = MagicMock(return_value={"type": "form"})
    flow.async_create_entry = MagicMock(return_value={"type": "create_entry"})
    flow.async_abort = MagicMock(return_value={"type": "abort"})
    return flow


async def _discover(flow: config_flow.ConfigFlow, source: str, host: str) -> None:
    if source == "zeroconf":
        await flow.async_step_zeroconf(
            MagicMock(
                host=host,
                hostname="HDM-SMART-CONNECT-F431F2.local.",
                name="HDM-SMART-CONNECT-F431F2._wallbox-grid._tcp.local.",
            )
        )
    else:
        await flow.async_step_dhcp(
            MagicMock(
                ip=host, hostname="hdm-smart-connect-f431f2", macaddress="aabbccf431f2"
            )
        )


def _entry(data: dict, unique_id: str = "S1") -> MagicMock:
    entry = MagicMock()
    entry.entry_id = "entry-1"
    entry.unique_id = unique_id
    entry.data = data
    return entry


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["zeroconf", "dhcp"])
async def test_discovery_connects_only_after_confirmation(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """Discovery must not touch the single Modbus connection by itself."""
    validate = _patch_validate(
        monkeypatch,
        return_value={"title": "Amperfied Wallbox S1", "unique_id": "S1"},
    )
    flow = _discovery_flow()

    await _discover(flow, source, "192.0.2.20")

    validate.assert_not_awaited()
    flow.async_set_unique_id.assert_awaited_once_with("hdm-smart-connect-f431f2")
    flow._abort_if_unique_id_configured.assert_called_once_with()
    assert flow.async_show_form.call_args.kwargs["step_id"] == "discovery_confirm"

    await flow.async_step_discovery_confirm({})
    validate.assert_awaited_once()
    flow.async_set_unique_id.assert_awaited_with("S1", raise_on_progress=False)
    data = flow.async_create_entry.call_args.kwargs["data"]
    assert data[CONF_HOST] == "192.0.2.20"
    assert data[CONF_PORT] == 502
    assert data[CONF_MAC_SUFFIX] == "f431f2"


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["zeroconf", "dhcp"])
async def test_discovery_of_known_wallbox_follows_ip_change_without_probe(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """A configured wallbox is recognized by its MAC suffix, not by connecting."""
    validate = _patch_validate(monkeypatch)
    entry = _entry({CONF_HOST: "192.0.2.10", CONF_PORT: 502, CONF_MAC_SUFFIX: "f431f2"})
    flow = _discovery_flow([entry])

    await _discover(flow, source, "192.0.2.20")

    validate.assert_not_awaited()
    flow.async_abort.assert_called_once_with(reason="already_configured")
    flow.hass.config_entries.async_update_entry.assert_called_once_with(
        entry,
        data={CONF_HOST: "192.0.2.20", CONF_PORT: 502, CONF_MAC_SUFFIX: "f431f2"},
    )
    flow.hass.config_entries.async_schedule_reload.assert_called_once_with("entry-1")


@pytest.mark.asyncio
async def test_discovery_keeps_configured_hostname_and_learns_mac(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wallbox configured by host name is matched without a reload."""
    validate = _patch_validate(monkeypatch)
    entry = _entry({CONF_HOST: "HDM-SMART-CONNECT-F431F2.fritz.box", CONF_PORT: 502})
    flow = _discovery_flow([entry])

    await _discover(flow, "dhcp", "192.0.2.20")

    validate.assert_not_awaited()
    flow.async_abort.assert_called_once_with(reason="already_configured")
    flow.hass.config_entries.async_update_entry.assert_called_once_with(
        entry,
        data={
            CONF_HOST: "HDM-SMART-CONNECT-F431F2.fritz.box",
            CONF_PORT: 502,
            CONF_MAC_SUFFIX: "f431f2",
        },
    )
    flow.hass.config_entries.async_schedule_reload.assert_not_called()


@pytest.mark.asyncio
async def test_discovery_same_host_without_changes_does_not_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated announcements of an unchanged wallbox are silent no-ops."""
    _patch_validate(monkeypatch)
    entry = _entry({CONF_HOST: "192.0.2.20", CONF_PORT: 502, CONF_MAC_SUFFIX: "f431f2"})
    flow = _discovery_flow([entry])

    await _discover(flow, "zeroconf", "192.0.2.20")

    flow.async_abort.assert_called_once_with(reason="already_configured")
    flow.hass.config_entries.async_update_entry.assert_not_called()
    flow.hass.config_entries.async_schedule_reload.assert_not_called()


@pytest.mark.asyncio
async def test_confirm_shows_error_when_wallbox_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A busy or unreachable wallbox keeps the confirm form open for a retry."""
    _patch_validate(monkeypatch, side_effect=config_flow.CannotConnect)
    flow = _discovery_flow()
    await _discover(flow, "dhcp", "192.0.2.20")

    await flow.async_step_discovery_confirm({})

    assert flow.async_show_form.call_args.kwargs["errors"] == {"base": "cannot_connect"}
    flow.async_create_entry.assert_not_called()


@pytest.mark.asyncio
async def test_confirm_updates_legacy_entry_found_by_serial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An entry without a stored MAC suffix is matched by serial after confirm."""
    _patch_validate(
        monkeypatch, return_value={"title": "Amperfied Wallbox S1", "unique_id": "S1"}
    )
    entry = _entry({CONF_HOST: "192.0.2.10", CONF_PORT: 502})
    flow = _discovery_flow([entry])
    await _discover(flow, "dhcp", "192.0.2.20")

    await flow.async_step_discovery_confirm({})

    flow.async_create_entry.assert_not_called()
    flow.async_abort.assert_called_with(reason="already_configured")
    flow.hass.config_entries.async_update_entry.assert_called_once_with(
        entry,
        data={CONF_HOST: "192.0.2.20", CONF_PORT: 502, CONF_MAC_SUFFIX: "f431f2"},
    )


def _keys(tree: dict, prefix: str = "") -> set[str]:
    keys = set()
    for key, value in tree.items():
        path = f"{prefix}.{key}" if prefix else key
        keys.add(path)
        if isinstance(value, dict):
            keys |= _keys(value, path)
    return keys


def test_translations_cover_all_strings_and_flow_reasons() -> None:
    """Every flow result used by the code needs a translated message."""
    base = Path(config_flow.__file__).parent
    strings = json.loads((base / "strings.json").read_text())
    for lang in ("en", "de"):
        translation = json.loads((base / "translations" / f"{lang}.json").read_text())
        assert _keys(translation) == _keys(strings), lang
    assert "unique_id_mismatch" in strings["config"]["abort"]
    assert "invalid_host" in strings["config"]["error"]
    assert "watchdog_timeout" in strings["entity"]["number"]
