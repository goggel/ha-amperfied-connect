"""End-to-end tests against a TCP server that behaves like the wallbox."""

from __future__ import annotations

import asyncio
import socket
import struct
import time
from collections.abc import AsyncIterator

import pytest
from homeassistant.components.modbus.connection import DATA_MODBUS_CONNECTIONS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components import amperfied_connect as integration
from custom_components.amperfied_connect import config_flow, modbus_client
from custom_components.amperfied_connect.const import DOMAIN

SERIAL = "SERIAL-1"


class FakeWallbox:
    """Minimal Modbus TCP server that accepts only one connection at a time."""

    def __init__(self) -> None:
        self.input = {4: 0x204, 5: 7, 100: 16, 101: 6}
        serial = SERIAL.encode().ljust(36, b"\0")
        for index in range(18):
            self.input[1000 + index] = int.from_bytes(
                serial[index * 2 : index * 2 + 2], "big"
            )
        self.holding = {257: 15000, 261: 160}
        self.port = 0
        self.open = 0
        self.idle = asyncio.Event()
        self.accepted = 0
        self.rejected = 0
        self.unit_ids: set[int] = set()
        # Addresses that never get a reply, and how long a closed socket
        # keeps the only connection slot busy.
        self.silent: set[int] = set()
        self.release_delay = 0.0
        self._free_at = 0.0
        self._writers: list[asyncio.StreamWriter] = []

    async def handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Serve one connection and turn away any other."""
        if self.open or time.monotonic() < self._free_at:
            self.rejected += 1
            writer.close()
            return
        self.open += 1
        self.idle.clear()
        self.accepted += 1
        self._writers.append(writer)
        try:
            while True:
                tid, _, length, unit_id = struct.unpack(
                    ">HHHB", await reader.readexactly(7)
                )
                self.unit_ids.add(unit_id)
                pdu = await reader.readexactly(length - 1)
                if int.from_bytes(pdu[1:3], "big") in self.silent:
                    continue
                reply = self._reply(pdu)
                writer.write(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit_id))
                writer.write(reply)
        except asyncio.IncompleteReadError, ConnectionError:
            pass
        finally:
            self.open -= 1
            self._free_at = time.monotonic() + self.release_delay
            self.idle.set()
            writer.close()

    def _reply(self, pdu: bytes) -> bytes:
        function, address, value = struct.unpack(">BHH", pdu)
        if function == 6:
            self.holding[address] = value
            return pdu
        store = self.input if function == 4 else self.holding
        registers = [store.get(address + i, 0) for i in range(value)]
        return struct.pack(f">BB{value}H", function, value * 2, *registers)

    def drop_connections(self) -> None:
        """Close all connections from the wallbox side."""
        for writer in self._writers:
            writer.close()


@pytest.fixture
async def wallbox(socket_enabled: None) -> AsyncIterator[FakeWallbox]:
    """Run the fake wallbox on a local port."""
    box = FakeWallbox()
    server = await asyncio.start_server(box.handle, "127.0.0.1", 0)
    box.port = server.sockets[0].getsockname()[1]
    yield box
    box.drop_connections()
    server.close()


@pytest.fixture
async def entry(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    wallbox: FakeWallbox,
) -> MockConfigEntry:
    """Set up the integration through Home Assistant."""
    monkeypatch.setattr(integration, "SOCKET_RELEASE_DELAY", 0.05)
    monkeypatch.setattr(config_flow, "SOCKET_RELEASE_DELAY", 0.05)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=SERIAL,
        data={
            CONF_HOST: "127.0.0.1",
            CONF_PORT: wallbox.port,
            CONF_SCAN_INTERVAL: 3600,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _wait_closed(wallbox: FakeWallbox) -> None:
    async with asyncio.timeout(2):
        await wallbox.idle.wait()


async def test_setup_write_reload_and_unload_use_one_connection(
    hass: HomeAssistant, entry: MockConfigEntry, wallbox: FakeWallbox
) -> None:
    """The entry's whole life must never need a second connection."""
    assert entry.state is ConfigEntryState.LOADED
    assert len(hass.data[DATA_MODBUS_CONNECTIONS]) == 1
    assert wallbox.accepted == 1
    assert wallbox.unit_ids == {1}

    assert await entry.runtime_data.client.set_failsafe_current(8)
    assert wallbox.holding[262] == 80

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert wallbox.accepted == 2
    assert wallbox.open == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await _wait_closed(wallbox)
    assert not hass.data[DATA_MODBUS_CONNECTIONS]
    assert wallbox.rejected == 0


async def test_lost_link_reopens_on_the_next_poll(
    hass: HomeAssistant, entry: MockConfigEntry, wallbox: FakeWallbox
) -> None:
    """A wallbox restart must recover without reloading the entry."""
    lost = asyncio.Event()
    entry.runtime_data.client._unit.on_connection_lost(lost.set)
    wallbox.drop_connections()
    async with asyncio.timeout(2):
        await lost.wait()

    coordinator = entry.runtime_data.coordinator
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert wallbox.accepted == 2


async def test_silent_register_does_not_block_setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    wallbox: FakeWallbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After dropping a silent link, setup must wait for the wallbox's socket."""
    monkeypatch.setattr(modbus_client, "REQUEST_TIMEOUT", 0.2)
    monkeypatch.setattr(modbus_client, "SOCKET_RELEASE_DELAY", 0.5, raising=False)
    monkeypatch.setattr(integration, "SOCKET_RELEASE_DELAY", 0.5)
    wallbox.release_delay = 0.2
    wallbox.silent = {5001}
    wallbox.input[3000] = 1

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert wallbox.rejected == 0
    assert not entry.runtime_data.supports_phase_switching
    assert entry.runtime_data.supports_mid_meter


async def test_user_flow_shares_the_link_of_a_loaded_entry(
    hass: HomeAssistant, entry: MockConfigEntry, wallbox: FakeWallbox
) -> None:
    """Adding a configured wallbox again must not disturb the running entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_HOST: "127.0.0.1", CONF_PORT: wallbox.port},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert wallbox.accepted == 1
    assert wallbox.open == 1


async def test_reconfigure_to_another_name_of_the_same_wallbox(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    wallbox: FakeWallbox,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The old link must make room before the new address is validated."""
    address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", wallbox.port))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: [address])
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "wallbox.local", CONF_PORT: wallbox.port}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "wallbox.local"
    assert entry.state is ConfigEntryState.LOADED
    assert [key[1] for key in hass.data[DATA_MODBUS_CONNECTIONS]] == ["wallbox.local"]
    assert wallbox.open == 1
    assert wallbox.rejected == 0
    # Initial setup, validation of the new address and exactly one reload.
    assert wallbox.accepted == 3
    assert "update listener" not in caplog.text


async def test_changed_options_reload_the_entry_once(
    hass: HomeAssistant, entry: MockConfigEntry, wallbox: FakeWallbox
) -> None:
    """New options must take effect without an update listener."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 60}
    )
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    update_interval = entry.runtime_data.coordinator.update_interval
    assert update_interval.total_seconds() == 60
    assert wallbox.accepted == 2


async def test_failed_setup_releases_the_connection(
    hass: HomeAssistant, entry: MockConfigEntry, wallbox: FakeWallbox
) -> None:
    """A retrying entry must not keep the wallbox's only connection."""
    wallbox.input.update(dict.fromkeys(range(1000, 1018), 0))
    await hass.config_entries.async_reload(entry.entry_id)
    await _wait_closed(wallbox)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not hass.data[DATA_MODBUS_CONNECTIONS]
