"""Tests for the Amperfied Modbus client."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from modbus_connection import (
    IllegalDataAddressError,
    ModbusConnectionError,
    ModbusProtocolError,
    ModbusTimeoutError,
    ServerDeviceFailureError,
)

from custom_components.amperfied_connect import modbus_client as module


class FakeUnit:
    """Controllable stand-in for a unit on Home Assistant's shared connection."""

    def __init__(self) -> None:
        self.connected = True
        self.input_calls: list[tuple[int, int]] = []
        self.holding_calls: list[tuple[int, int]] = []
        self.input_handler = None
        self.holding_handler = None
        self.write_register = AsyncMock(return_value=None)
        self.set_message_spacing = MagicMock()
        self.require_timeout = MagicMock()

    async def disconnect(self) -> None:
        """Drop the link."""
        self.connected = False

    async def read_input_registers(self, address: int, count: int) -> list[int]:
        """Answer from the handler, by default with the register addresses."""
        self.connected = True
        self.input_calls.append((address, count))
        if self.input_handler is not None:
            return await self.input_handler(address, count)
        return list(range(address, address + count))

    async def read_holding_registers(self, address: int, count: int) -> list[int]:
        """Answer from the handler, by default with zeros."""
        self.connected = True
        self.holding_calls.append((address, count))
        if self.holding_handler is not None:
            return await self.holding_handler(address, count)
        return [0] * count


def make_client() -> tuple[module.AmperfiedModbusClient, FakeUnit]:
    """Create a client with a fake Modbus unit."""
    unit = FakeUnit()
    return module.AmperfiedModbusClient(unit, "wallbox.local:502"), unit


@pytest.mark.asyncio
async def test_selected_values_are_read_as_one_contiguous_block() -> None:
    """Adjacent requested registers should use one Modbus transaction."""
    client, unit = make_client()

    data = await client.fetch_selected_data(
        {"charging_state", "current_l1", "current_l2", "current_l3"}
    )

    assert unit.input_calls == [(5, 4)]
    assert data == {
        "charging_state": 5,
        "current_l1": 0.6,
        "current_l2": 0.7,
        "current_l3": 0.8,
    }


@pytest.mark.asyncio
async def test_unit_failure_is_not_converted_to_none() -> None:
    """A dead connection must fail the coordinator poll."""
    client, unit = make_client()

    async def fail(_address: int, _count: int):
        raise ModbusConnectionError("connection reset")

    unit.input_handler = fail

    with pytest.raises(module.AmperfiedConnectionError):
        await client.fetch_selected_data({"charging_state"})


@pytest.mark.asyncio
async def test_illegal_address_isolated_to_optional_key() -> None:
    """An unsupported key should be unknown without masking supported keys."""
    client, unit = make_client()

    async def respond(address: int, count: int):
        if (address, count) == (5000, 2):
            raise IllegalDataAddressError
        if address == 5001:
            raise IllegalDataAddressError
        return [3200]

    unit.input_handler = respond
    data = await client.fetch_selected_data({"max_power_set", "phase_switch_state"})

    assert data == {"max_power_set": 3200, "phase_switch_state": None}
    assert unit.input_calls == [(5000, 2), (5000, 1), (5001, 1)]


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (AsyncMock(return_value=[1]), True),
        (AsyncMock(side_effect=IllegalDataAddressError()), False),
        # Other exception codes or timeouts from unknown models must not block
        # setup forever; they are logged and treated as "not supported".
        (AsyncMock(side_effect=ServerDeviceFailureError()), False),
        (AsyncMock(side_effect=ModbusTimeoutError("no reply")), False),
    ],
)
@pytest.mark.asyncio
async def test_phase_switch_probe_never_blocks_setup(
    handler: AsyncMock, expected: bool
) -> None:
    """Only a valid reply from register 5001 enables phase switching."""
    client, unit = make_client()
    unit.input_handler = handler
    assert await client.probe_phase_switching() is expected


@pytest.mark.parametrize(
    "host",
    ["", "https://wallbox.local", "wallbox.local/path", "wallbox.local\nforged"],
)
def test_connection_params_reject_malformed_hosts(host: str) -> None:
    """Connection targets must be hosts, never URLs or log-control payloads."""
    with pytest.raises(ValueError):
        module.connection_params(host, 502)


@pytest.mark.parametrize("port", [0, 65536, True])
def test_connection_params_reject_invalid_ports(port: int) -> None:
    """Only real TCP ports should reach the shared connection."""
    with pytest.raises(ValueError):
        module.connection_params("wallbox.local", port)


@pytest.mark.asyncio
async def test_generic_writer_enforces_allowlist_and_safe_values() -> None:
    """The generic helper must not allow arbitrary or unsafe register writes."""
    client, unit = make_client()

    assert await client._write_using_register_map("charging_state", 1) is False
    assert await client._write_using_register_map("max_current", 100) is False
    assert await client._write_using_register_map("max_current", float("nan")) is False
    unit.write_register.assert_not_awaited()

    assert await client._write_using_register_map("max_current", 16) is True
    unit.write_register.assert_awaited_once_with(261, 160)


def test_device_strings_cannot_inject_control_characters() -> None:
    """Device-controlled identification values must remain safe for logs."""
    decoder = module.REGISTER_MAP["serial_number"].decoder

    assert decoder([0x4142, 0x0A43, 0x0000]) == "AB\N{REPLACEMENT CHARACTER}C"


@pytest.mark.parametrize(
    ("key", "registers", "selected"),
    [
        ("charging_state", [], False),
        ("serial_number", [0x4142], False),
        ("energy_cycle", [1], True),
        ("charging_state", [1, 2], True),
    ],
)
@pytest.mark.asyncio
async def test_malformed_register_lengths_raise_protocol_error(
    key: str, registers: list[int], selected: bool
) -> None:
    """Neither identity nor numeric decoders may accept malformed replies."""
    client, unit = make_client()
    unit.input_handler = AsyncMock(return_value=registers)

    with pytest.raises(module.AmperfiedProtocolError, match="expected .* registers"):
        if selected:
            await client.fetch_selected_data({key})
        else:
            await client._read_using_register_map(key)


@pytest.mark.asyncio
async def test_closed_client_cannot_resume_or_send_requests() -> None:
    """A late flow rollback must never resurrect a permanently closed client."""
    client, unit = make_client()
    await client.suspend()
    await client.close()

    client.resume()
    client.start_heartbeat()
    assert client._heartbeat_task is None
    with pytest.raises(module.AmperfiedConnectionError, match="permanently closed"):
        await client.get_modbus_version()
    assert unit.input_calls == []
    assert not unit.connected


@pytest.mark.asyncio
async def test_suspend_waits_for_request_and_blocks_queued_ones() -> None:
    """A queued request must not reopen the link behind a suspended client."""
    client, unit = make_client()
    running, finish = asyncio.Event(), asyncio.Event()

    async def slow(_address: int, _count: int) -> list[int]:
        running.set()
        await finish.wait()
        return [7]

    unit.input_handler = slow
    active = asyncio.create_task(client.get_charging_state())
    await running.wait()
    suspend = asyncio.create_task(client.suspend())
    queued = asyncio.create_task(client.get_charging_state())
    await asyncio.sleep(0)
    assert unit.connected
    finish.set()

    assert await active == 7
    await suspend
    with pytest.raises(module.AmperfiedConnectionError, match="suspended"):
        await queued
    assert len(unit.input_calls) == 1
    assert not unit.connected


@pytest.mark.asyncio
async def test_suspended_client_resumes_heartbeat_and_closes_cleanly() -> None:
    """Temporary suspension remains reversible without weakening terminal close."""
    client, unit = make_client()
    await client.suspend()
    client.resume()
    heartbeat = client._heartbeat_task
    assert heartbeat is not None
    assert await client.get_charging_state() == 5
    await client.close()
    assert heartbeat.done()
    assert client._heartbeat_task is None
    assert not unit.connected


@pytest.mark.asyncio
async def test_client_configures_the_shared_link() -> None:
    """Pacing and timeout are requested from Home Assistant's connection."""
    _, unit = make_client()
    unit.set_message_spacing.assert_called_once_with(module.MESSAGE_SPACING)
    unit.require_timeout.assert_called_once_with(module.REQUEST_TIMEOUT)


@pytest.mark.asyncio
async def test_single_missing_reply_is_repeated() -> None:
    """One lost reply must not make all entities unavailable."""
    client, unit = make_client()
    unit.input_handler = AsyncMock(side_effect=[ModbusTimeoutError("no reply"), [7]])
    assert await client.get_charging_state() == 7
    assert unit.connected


@pytest.mark.asyncio
async def test_silent_link_is_recycled_after_the_repeat() -> None:
    """A half-open socket must be dropped so the next poll reconnects."""
    client, unit = make_client()
    unit.input_handler = AsyncMock(side_effect=ModbusTimeoutError("no reply"))
    with pytest.raises(module.AmperfiedConnectionError, match="no reply"):
        await client.get_charging_state()
    assert len(unit.input_calls) == 2
    assert not unit.connected


@pytest.mark.asyncio
async def test_connect_timeout_is_not_repeated() -> None:
    """An unreachable wallbox must fail the poll after one connect timeout."""
    client, unit = make_client()

    async def fail(_address: int, _count: int) -> list[int]:
        unit.connected = False
        raise ModbusTimeoutError("could not connect")

    unit.input_handler = fail
    with pytest.raises(module.AmperfiedConnectionError):
        await client.get_charging_state()
    assert len(unit.input_calls) == 1


@pytest.mark.parametrize(
    "error",
    [
        IllegalDataAddressError(),
        ServerDeviceFailureError(),
        ModbusProtocolError("corrupt frame"),
    ],
)
@pytest.mark.asyncio
async def test_device_errors_are_protocol_errors(error: Exception) -> None:
    """Answers that cannot be used are not reported as a lost connection."""
    client, unit = make_client()
    unit.input_handler = AsyncMock(side_effect=error)
    with pytest.raises(module.AmperfiedProtocolError):
        await client.get_charging_state()


@pytest.mark.asyncio
async def test_failed_write_returns_false() -> None:
    """Entities report a failed write themselves."""
    client, unit = make_client()
    unit.write_register.side_effect = ModbusConnectionError("offline")
    assert await client.set_max_current(10) is False


@pytest.mark.parametrize(
    ("mode", "key", "value", "allowed"),
    [
        ("current", "max_current", 10, True),
        ("current", "max_power_target", 3200, False),
        ("power", "max_current", 0, False),
        ("power", "max_current", 10, False),
        ("power", "phase_switch_control", 1, False),
        ("power", "max_power_target", 3200, True),
        ("power", "failsafe_current", 6, True),
    ],
)
@pytest.mark.asyncio
async def test_control_modes_prevent_conflicting_register_writes(
    mode: str,
    key: str,
    value: int,
    allowed: bool,
) -> None:
    """Current/phase commands and automatic power commands are exclusive."""
    client, unit = make_client()
    client.control_mode = mode
    assert await client._write_using_register_map(key, value) is allowed
    assert unit.write_register.await_count == int(allowed)


@pytest.mark.parametrize(
    ("value", "allowed"),
    [(0, True), (4.9, False), (5, True), (15, True), (65, True), (66, False)],
)
@pytest.mark.asyncio
async def test_watchdog_timeout_writes_are_limited(value: float, allowed: bool) -> None:
    """Too-short watchdogs would trip FailSafe mode; values are written in ms."""
    client, unit = make_client()
    assert await client.set_watchdog_timeout(value) is allowed
    if allowed:
        unit.write_register.assert_awaited_once_with(257, round(value * 1000))
        assert client.watchdog_timeout == value
    else:
        unit.write_register.assert_not_awaited()


@pytest.mark.asyncio
async def test_current_writes_respect_hardware_limits() -> None:
    """Registers 100/101 narrow the documented 6-16 A range."""
    client, _ = make_client()
    client.hw_min_current = 8
    client.hw_max_current = 10
    assert await client.set_max_current(7) is False
    assert await client.set_max_current(11) is False
    assert await client.set_failsafe_current(10.5) is False
    assert await client.set_max_current(0) is True
    assert await client.set_failsafe_current(8) is True


@pytest.mark.parametrize(
    ("watchdog", "interval"),
    [(None, 9.0), (15.0, 9.0), (5.0, 3.0), (0.5, 1.0), (0.0, None)],
)
@pytest.mark.asyncio
async def test_heartbeat_interval_follows_watchdog(
    watchdog: float | None, interval: float | None
) -> None:
    """The keep-alive is derived from register 257 and disabled with it."""
    client, _ = make_client()
    client._watchdog_timeout = watchdog
    assert client.heartbeat_interval == pytest.approx(interval)


@pytest.mark.asyncio
async def test_device_info_reads_watchdog_and_limits() -> None:
    """Setup learns the watchdog so the heartbeat matches the wallbox."""
    client, unit = make_client()

    async def holding(address: int, count: int):
        return [30000] if address == 257 else [0] * count

    unit.holding_handler = holding
    data = await client.fetch_device_info()

    assert {"hw_min_current", "hw_max_current", "modbus_version"} <= data.keys()
    assert data["watchdog_timeout"] == 30.0
    assert client.watchdog_timeout == 30.0
    assert (257, 1) in unit.holding_calls


async def _run_heartbeat(
    monkeypatch: pytest.MonkeyPatch, watchdog: float, busy: bool
) -> list[tuple[int, int]]:
    monkeypatch.setattr(module, "MIN_HEARTBEAT_INTERVAL", 0.01)
    client, unit = make_client()
    client._watchdog_timeout = watchdog
    client.start_heartbeat()
    for _ in range(25):
        if busy:
            await client.get_charging_state()
        await asyncio.sleep(0.01)
    await client.close()
    return [call for call in unit.input_calls if call == (4, 1)]


@pytest.mark.asyncio
async def test_heartbeat_only_runs_when_the_connection_is_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regular polls satisfy the watchdog, so no extra requests are sent."""
    assert await _run_heartbeat(monkeypatch, watchdog=0.25, busy=False)
    assert not await _run_heartbeat(monkeypatch, watchdog=0.25, busy=True)
    assert not await _run_heartbeat(monkeypatch, watchdog=0.0, busy=False)


def test_layout_version_is_formatted_from_hex_digits() -> None:
    """Register 4 encodes 1.0.8 as 0x108."""
    assert module.format_layout_version(0x108) == "1.0.8"
    assert module.format_layout_version(None) == "unknown"


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (AsyncMock(return_value=[1]), True),
        (AsyncMock(return_value=[0]), False),
        (AsyncMock(side_effect=IllegalDataAddressError()), False),
        (AsyncMock(side_effect=ModbusTimeoutError("no reply")), False),
    ],
)
@pytest.mark.asyncio
async def test_mid_meter_probe_requires_availability_flag(
    handler: AsyncMock, expected: bool
) -> None:
    """Register 3000 must report 1; every failure means 'not fitted'."""
    client, unit = make_client()
    unit.input_handler = handler
    assert await client.probe_mid_meter() is expected
    assert set(unit.input_calls) == {(3000, 1)}


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (AsyncMock(return_value=[0]), True),
        (AsyncMock(return_value=[4]), True),
        (AsyncMock(return_value=[2]), False),
        (AsyncMock(side_effect=IllegalDataAddressError()), False),
    ],
)
@pytest.mark.asyncio
async def test_standby_probe_reads_register_258(
    handler: AsyncMock, expected: bool
) -> None:
    client, unit = make_client()
    unit.holding_handler = handler
    assert await client.probe_standby() is expected
    assert unit.holding_calls == [(258, 1)]


@pytest.mark.asyncio
async def test_mid_meter_is_read_in_two_blocks_skipping_register_3010() -> None:
    """Reverse power (3010) is unimplemented and must never be read."""
    client, unit = make_client()

    async def handler(address: int, count: int) -> list[int]:
        values = {
            3001: [105, 0, 0, 230, 231, 232, 2400, 0x0001, 0x0000],
            3011: [0x0000, 0x0007],
        }
        return values[address]

    unit.input_handler = handler
    data = await client.fetch_selected_data(
        {
            "mid_current_l1",
            "mid_voltage_l3",
            "mid_power",
            "mid_energy_forward",
            "mid_energy_reverse",
        }
    )
    assert unit.input_calls == [(3001, 9), (3011, 2)]
    assert data["mid_current_l1"] == 10.5
    assert data["mid_voltage_l3"] == 232
    assert data["mid_power"] == 2400
    assert data["mid_energy_forward"] == 65536  # Wh, converted by the sensor
    assert data["mid_energy_reverse"] == 7


@pytest.mark.asyncio
async def test_optional_features_are_only_fetched_when_detected() -> None:
    client, unit = make_client()
    plain = await client.fetch_all_data()
    assert not any(key.startswith("mid_") for key in plain)
    assert "standby_control" not in plain

    full = await client.fetch_all_data(features=frozenset({"mid_meter", "standby"}))
    assert "mid_power" in full
    assert "standby_control" in full
    assert "mid_available" not in full
    assert (3010, 1) not in unit.input_calls


@pytest.mark.parametrize(("enabled", "raw"), [(True, 0), (False, 4)])
@pytest.mark.asyncio
async def test_standby_writes_only_documented_values(enabled: bool, raw: int) -> None:
    client, unit = make_client()
    assert await client.set_standby_enabled(enabled) is True
    unit.write_register.assert_awaited_once_with(258, raw)
    assert await client._write_using_register_map("standby_control", 2) is False


@pytest.mark.asyncio
async def test_lost_link_reopens_only_after_the_release_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reconnecting at once would be refused while the old socket lingers."""
    monkeypatch.setattr(module, "SOCKET_RELEASE_DELAY", 0.2)
    client, unit = make_client()
    unit.input_handler = AsyncMock(side_effect=ModbusTimeoutError("no reply"))
    with pytest.raises(module.AmperfiedConnectionError):
        await client.get_charging_state()

    unit.input_handler = AsyncMock(return_value=[7])
    start = time.monotonic()
    assert await client.get_charging_state() == 7
    assert time.monotonic() - start >= 0.15

    start = time.monotonic()
    assert await client.get_charging_state() == 7
    assert time.monotonic() - start < 0.15
