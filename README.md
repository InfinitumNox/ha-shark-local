# Shark Local

[![Validate](https://github.com/InfinitumNox/ha-shark-local/actions/workflows/validate.yaml/badge.svg)](https://github.com/InfinitumNox/ha-shark-local/actions/workflows/validate.yaml)
[![Release](https://img.shields.io/github/v/release/InfinitumNox/ha-shark-local)](https://github.com/InfinitumNox/ha-shark-local/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Control your Shark robot vacuum from Home Assistant over your own network. No cloud, no Shark account.

The official Shark IQ integration goes through the Shark cloud and stops working whenever the cloud login changes. Many Shark robots also run a small MQTT broker on the robot itself. Shark Local talks to that broker directly, so the robot keeps working in Home Assistant even when the cloud does not.

## Features

- Start cleaning, stop, and send the robot back to its dock
- Suction power Eco, Normal and Max, also while the robot is cleaning
- Live status (cleaning, returning, docked), pushed by the robot within a second or two
- Battery level and charging state
- Model and serial number on the device page, as soon as the robot reports them
- Setup in the UI with just the IP address
- No cloud connection and no extra Python packages
- Works alongside the Shark app

## Supported robots

Shark Local works with robots that accept connections on TCP port 1883 and speak the `qfeel` protocol.

| Model | Status |
| --- | --- |
| RV2500AWF-EU | Works: status, start, return to dock, suction power |
| RV2310CGUS (Matrix), RV2610BFCA, UR2500SR (AI Ultra), RV1100ARUS | Same protocol, reported working by the [sharklocal](https://github.com/sharkiqlibs/sharklocal) project |
| RV1001AEC, UR2360EEUS | Local interface locked, not supported |

Not sure about yours? Just try it: the setup tells you right away if the robot does not answer. If your model works, please [open an issue](https://github.com/InfinitumNox/ha-shark-local/issues) so it can be added to the list.

## Installation

### Home Assistant 2026.11 and newer

1. Go to **Settings → Marketplace** and select **Add from link**.
2. Enter `https://github.com/InfinitumNox/ha-shark-local`.
3. Download **Shark Local** and restart Home Assistant when asked.

### Older versions with HACS

1. In HACS, open the menu (⋮) and choose **Custom repositories**.
2. Add `https://github.com/InfinitumNox/ha-shark-local` with the type **Integration**.
3. Download **Shark Local** and restart Home Assistant.

### Manual

Copy `custom_components/shark_local` into the `custom_components` folder of your Home Assistant configuration and restart Home Assistant.

## Setup

1. Look up the robot's IP address in your router. Routers often list it under a generic name.
2. Give the robot a fixed IP address there (DHCP reservation), so Home Assistant can always find it.
3. Go to **Settings → Devices & services → Add integration** and choose **Shark Local**.
4. Enter the IP address.

[![Add the integration to My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=shark_local)

If the address changes later, choose **Reconfigure** on the integration and enter the new one.

## Entities

| Entity | Description |
| --- | --- |
| `vacuum.shark` | Start, stop, return to dock and suction power. States: cleaning, returning, docked |
| `sensor.shark_battery` | Battery level in percent |
| `binary_sensor.shark_charging` | On while the robot charges on its dock (diagnostic) |
| `sensor.shark_status_code` | Operating mode as reported by the robot (diagnostic, disabled by default) |

Entity IDs follow the device name, so they change if you rename the robot.

### Suction power

Choose Eco, Normal or Max with `vacuum.set_fan_speed` or in the vacuum's dialog. While the robot cleans, the change applies right away. Otherwise it is used for the next start, the way the Shark app does it. A change made in the Shark app during a run is picked up as well.

### Commands

`vacuum.send_command` accepts `start`, `stop`, `return_to_base` and `request_status`. For experiments there is also `raw`, which sends a payload unchanged:

```yaml
action: vacuum.send_command
target:
  entity_id: vacuum.shark
data:
  command: raw
  params:
    payload: "OgQKAhBLgAEJ"
```

Only send payloads you know. The robot executes whatever it understands.

## How it works

The robot runs an MQTT broker on port 1883. It takes commands on `/qfeel/PbInput` and publishes its state on `/qfeel/PbOutput`. Each message is a protobuf message sent as base64 text.

A command has the form `{7: {1: {2: power}}, 16: operation}`. The power is the suction power in percent (50 Eco, 75 Normal, 100 Max), the operation is 9 to start and 17 to return to the dock. Without an operation, the command only changes the suction power of a running job. The robot's own cloud module uses the same topic, so commands from the Shark app can be read there too.

Shark Local keeps one connection open and updates the entities as soon as the robot reports a change. Every 30 seconds it also asks for a fresh status, which doubles as a connection check. A dropped connection is reopened right away. If the robot cannot be reached, its entities show as unavailable until it is back.

Shark does not document the message format. Shark Local decodes the messages without a schema. Start, return and status come from the [sharklocal](https://github.com/sharkiqlibs/sharklocal) project; suction power and device info were recorded from the Shark app.

## Limitations

- **Stop** also sends the robot back to its dock. As far as known, the protocol uses the same command for both.
- Pause, spot cleaning, room selection and maps are not supported yet.
- Operating modes other than cleaning, returning, docking and docked show as unknown. The status code sensor shows the raw value.
- A firmware update from Shark could close the local interface.

## Security

The broker on the robot has no password. Anyone on your network can control the robot this way, whether or not you use this integration. If that is a concern, put the robot in a separate network for smart home devices.

## Help add more features

Unknown operating modes are logged once with a request to report them. To find out how the Shark app does things like pause or room cleaning:

1. Turn on debug logging: **Settings → Devices & services → Shark Local → ⋮ → Enable debug logging**.
2. Do the action in the Shark app.
3. Download the diagnostics of the integration and attach them to an issue. The `recent_commands` section lists what the app sent to the robot.

## Credits

The first protocol details (start, return to dock, status) come from the [sharklocal](https://github.com/sharkiqlibs/sharklocal) library by sharkiqlibs (MIT license). Shark Local uses its own small MQTT client and does not depend on that library.

## Disclaimer

This project is not affiliated with, endorsed by or connected to SharkNinja. Shark is a trademark of SharkNinja Operating LLC. Use at your own risk.

## License

[MIT](LICENSE)
