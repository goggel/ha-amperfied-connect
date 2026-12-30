# Amperfied Wallbox Connect - Home Assistant Integration

This is a custom Home Assistant integration for the Amperfied Wallbox Connect Series (home, business, solar, solar pro) using Modbus TCP communication.

## Highlights

- **Solar charging (Solar / Solar Pro)** - Switch the **Charging Strategy** to *Solar/Eco*, or drive the wallbox from your own surplus automation with **Maximum Power Target**: set the power in Watts and the wallbox switches between 1-phase and 3-phase charging by itself. The **Phase Switch State** sensor shows what it is doing.
- **Full charging control** - Set the **Maximum Current** (6-16 A), **Stop Charging** with one button (the previous limit comes back after you unplug), and **Remote Lock** the wallbox.
- **Reliable Modbus handling** - The integration shares the wallbox's single Modbus connection safely, keeps the wallbox's watchdog fed, and falls back to your **Failsafe Current** if Home Assistant becomes unreachable. Invalid current values are rejected before they reach the wallbox.
- **Easy setup** - The wallbox is discovered automatically (zeroconf and DHCP). Model, firmware layout and optional features such as the MID meter are detected for you, and only the entities your wallbox supports are created.
- **Know what you charged** - Energy per charging session and total energy, plus billing-grade MID meter values if your wallbox has one.

## Features

### Everyday use

- **Charging State** - Whether a vehicle is connected, charging, or waiting
- **Power** - Current charging power
- **Energy Charge Cycle** - Energy of the current charging session
- **Energy Since Installation** - Total energy charged (MID meter if available)
- **Maximum Current** - Charging limit (0 A to stop, 6-16 A for charging)
- **Stop Charging** - End the running session; the previous limit is restored after the vehicle is unplugged (current control mode only)
- **Remote Lock** - Lock/unlock the wallbox remotely
- **Failsafe Current** - Fallback current if communication is lost

### Solar charging (Solar / Solar Pro only)

- **Charging Strategy** - Select Manual or Solar/Eco mode
- **Maximum Power Target** - Target power in Watts; the wallbox switches phases automatically
- **Phase Switch State** - Current phase configuration
- **Disconnect Simulation** - Trigger a momentary disconnect simulation (not persistent)

### Advanced and diagnostic

These are mostly useful for troubleshooting or fine tuning, and many are disabled by default.

- **Per-phase values** - Current, voltage and power for L1, L2 and L3
- **Temperature** - Internal wallbox temperature
- **Energy Since Power On** - Energy since the last wallbox restart
- **MID meter sensors** - Power, energy (forward, reverse) and per-phase current/voltage of the internal MID meter (only where the meter is fitted; detected automatically)
- **Standby Function** - Enable/disable the wallbox standby (power saving) mode; disabled by default, only shown if the wallbox implements it
- **Watchdog timeout** - Read and set the wallbox watchdog (disabled by default)
- **Disconnect Simulation Active** - Optional diagnostic status (disabled by default)

## Installation

Requires Home Assistant 2026.10 or newer.

### HACS (Recommended)

1. Open HACS in Home Assistant
2. Go to "Integrations"
3. Click the three dots in the top right corner
4. Select "Custom repositories"
5. Add this repository URL: `https://github.com/goggel/ha-amperfied-connect`
6. Select "Integration" as the category
7. Click "Add"
8. Click "Install" on the Amperfied Wallbox Connect integration
9. Restart Home Assistant

### Manual Installation

1. Copy the `custom_components/amperfied_connect` directory to your Home Assistant `custom_components` directory
2. Restart Home Assistant

## Configuration

1. Go to **Settings** → **Devices & Services**
2. Click **+ Add Integration**
3. Search for "Amperfied Wallbox Connect"
4. Enter your wallbox connection details:
   - **IP Address or Hostname**: The IP address of your wallbox (or hostname like `hdm-smart-connect-XXXXXX.fritz.box`)
   - **Port**: Modbus TCP port (default: 502)
   - **Scan Interval**: How often to poll the wallbox in seconds (default: 10)

### Finding Your Wallbox

The wallbox can be found by:

- **IP Address**: Check your router for the device IP (recommended to set a static IP)
- **Hostname**: `HDM-SMART-CONNECT-XXXXXX` where XXXXXX is the last 6 characters of the MAC address
- On some routers (e.g., FRITZ!Box), you can use: `hdm-smart-connect-xxxxxx.fritz.box`

## Modbus TCP Configuration

- **Port**: 502 (default Modbus TCP port)
- **Only one connection** can be active at a time on port 502
- The connection is managed by Home Assistant's built-in Modbus integration (no YAML setup needed). Other integrations that use the same mechanism share it instead of competing for it; tools outside Home Assistant and `modbus:` entries in `configuration.yaml` still open their own connection
- If you have a `modbus:` block in `configuration.yaml`, it must be valid: when the Modbus integration fails to start, Home Assistant does not load the wallbox either
- The integration uses the official Modbus TCP register layout (versions 1.0.8 - 2.0.4)

## Important Notes

### Current Control

- Setting **Maximum Current** to `0A` will stop charging
- Valid charging range: `6.0A - 16.0A` (depending on your hardware configuration)
- Values between `0.1A and 5.9A` are **rejected**; use `0A` explicitly to stop charging
- After changing current, it's recommended to keep the value stable for at least 20 seconds

### Stop Charging

The **Stop charging** button writes `0 A` to the Maximum Current register and remembers the previous limit. Once the wallbox reports that no vehicle is connected, the limit is restored so the next session (for example after RFID authorization) can start normally. You can turn the restore off under **Configure** (*Restore charging current after unplugging*).

- If you set a new current yourself while a stop is pending, the remembered value is discarded and your value is kept.
- The pending value is kept in memory only: after a Home Assistant restart while stopped, set the Maximum Current manually.
- This is separate from **Remote Lock**, which blocks the wallbox as a whole.
- The button is unavailable in *Automatic power control* mode, like Maximum Current.

### Standby Function

Register 258 controls the wallbox's power saving standby. With the **Standby function** switch off, the wallbox stays awake and reachable over Modbus. The switch is created only if the wallbox answers on register 258 and is disabled by default.

### Diagnostics

Use **Download diagnostics** on the integration page when reporting an issue. It contains the detected model and features, the options and the last data read from the wallbox. Host, serial number and production date are redacted. No additional Modbus requests are sent.

### Watchdog Timer

If the wallbox sees no successful Modbus request within the **Watchdog timeout** (register 257, default 15 s, `0` = off), it switches to the **Failsafe Current**. Regular polling already counts as communication. The integration only sends an extra keep-alive request when the connection has been idle for 60 % of the watchdog timeout, for example with a long scan interval. With the watchdog off, no keep-alive is sent.

The **Watchdog timeout** entity (disabled by default, under Configuration) reads and sets the value. Allowed values are `0` (off) or `5`–`65` s. The wallbox keeps the value across power cycles.

### Phase Switching (Solar/Solar Pro Only)

Select **Control mode** in the integration's **Options**:

- **Automatic power control** (default for Solar/Solar PRO): use Maximum Power Target. Maximum Current is unavailable.
- **Current control**: use Maximum Current. Maximum Power Target is unavailable.

Other wallbox models use current control.

The wallbox protocol forbids combining the power target command (register 500) with current commands (register 261) or manual phase commands (register 501). The integration rejects writes to the inactive control. Failsafe Current remains available in both modes. Changing modes reloads the integration; it does not send additional charging commands. Update existing automations to use the selected control.

- Only available on `connect.solar` and `connect.solar pro` models
- **Automatic phase switching** based on available power
- Set the **Maximum Power Target** in Watts, and the wallbox automatically switches between 1-phase and 3-phase charging
- Monitor the current phase state via the **Phase Switch State** sensor
- Works in conjunction with **Charging Strategy** (Manual or Solar/Eco mode)

### Disconnect Simulation (Solar/Solar Pro Only)

Disconnect simulation is **not persistent**. Pressing the button sends the momentary command value `1` to register 505. It does not enable a lasting configuration setting, and no follow-up write of `0` is needed. The optional diagnostic binary sensor reports the simulation's current status.

### Energy Meters

If your wallbox has an internal MID power meter (register 3000 reports it, layout 2.0.0 or newer), the **MID meter** sensors are created and are suitable for billing purposes. The other energy and power values are for informational use only. Only MID meter power and energy are enabled by default; the reverse energy and per-phase values are disabled by default.

## Supported Models

- Amperfied Wallbox Connect Home (≥ V1.0.8)
- Amperfied Wallbox Connect Business (≥ V2.0.0)
- Amperfied Wallbox Connect Solar (≥ V2.0.1)
- Amperfied Wallbox Connect Solar Pro (≥ V2.0.1)

## Troubleshooting

### Cannot Connect

- Verify the IP address and port are correct
- Ensure only one Modbus connection is active (close any other Modbus tools)
- Check that port 502 is not blocked by a firewall
- Try pinging the wallbox to ensure network connectivity

### Sensors Show "Unavailable"

- Check the scan interval isn't too short
- Verify the wallbox is powered on and connected to the network
- Check Home Assistant logs for specific error messages

### Updates are Slow

- Increase the scan interval in the integration configuration
- Remember that only one Modbus connection can be active at a time

## Support

For issues and feature requests, please visit:

- GitHub Issues: https://github.com/goggel/ha-amperfied-connect/issues
- Official Amperfied Documentation: https://wallbox.amperfied.com/support/wissensdatenbank/connect-series/

## License

The integration code and project documentation are licensed under the [MIT License](LICENSE).

This is an independent community integration, not officially affiliated with or endorsed by Amperfied GmbH. Use at your own risk.

## Credits

Based on the [official Amperfied Wallbox Connect Series Modbus TCP documentation](https://wallbox.amperfied.com/support/wissensdatenbank/connect-series/) (Version 1.0.8 - 2.0.4). Manufacturer manuals and logos are not distributed with this project; the integration icon is a generic charger symbol.
