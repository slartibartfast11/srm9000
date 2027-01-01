# SRM9000

An open-source Python project for monitoring and controlling Simoco SRM9000-series radios over their MAP27 serial interface.

The aim is to provide a general-purpose software interface to the radio: useful for automated receivers, radio test benches, logging, local applications and experimental radio-control projects. No particular dashboard or front end is required.

## Project status

The current implementation supports **conventional PMR monitoring and verified speaker-volume control**. It has been exercised with SRM9000 hardware at 19200 baud (8N1).

| Available now | Planned or not yet implemented |
| --- | --- |
| MAP27 link establishment, framing and recovery | Explicit channel selection |
| Receiver state and reported channel readback | Scan/vote group selection and control |
| RSSI, firmware and volume readback | Further supported radio controls |
| Reception events and RSSI summaries | Display and position/AVL support |
| Optional speaker-volume setting with readback | PTT, outbound Selcall and radio programming |
| Standalone diagnostic probe and HTTP/SSE service | Broader model and firmware validation |

Not every reported field has a verified meaning in every operating mode. In particular, the monitor preserves the radio's reported channel number while avoiding assumptions about the selected scan/vote group or active channel. The serial-recovery path has offline regression tests; physical fault-recovery behaviour still needs wider testing.

## Quick start

Requires Linux, Python 3.10 or later, a suitable Simoco programming/data cable and an available serial port. Do not connect RS-232 directly to the radio's TTL-level pins.

```sh
git clone https://github.com/slartibartfast11/srm9000.git
cd srm9000
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v
```

Run the diagnostic probe first, replacing the example device path:

```sh
.venv/bin/python probe.py --device /dev/ttyUSB0 --trace
```

It prints decoded radio messages as JSON lines. The probe does not change channel, volume, programming or transmit state.

For continuous operation, stop the probe and start the service:

```sh
.venv/bin/python -m server srm9000 --device /dev/ttyUSB0
```

Use the HTTP interface directly from a shell, script or any HTTP client:

```sh
api=http://127.0.0.1:8215/api/v1
curl -sS "$api/status" | jq
curl -N "$api/events"
```

The service listens on IPv4 loopback. Radio writes are disabled by default when started manually; the optional speaker-volume endpoint is enabled with `--allow-volume-control`. The [API reference](docs/api.md) shows how to set and verify a volume level.

## Documentation

- [Installation, hardware connection and operation](docs/operation.md): diagnostic probe, service options, systemd, multiple radio instances and troubleshooting.
- [HTTP API and events](docs/api.md): status, health, channel semantics, event history, RSSI and verified controls.
- [MAP27 implementation and development](docs/protocol.md): protocol layers, supported PMR messages, recovery, regression testing and extending radio control.

The API includes a few compatibility conventions inherited from an earlier radio-monitoring project; these are documented separately from the core SRM9000 functionality.

## Licence

Original project source code is available under the [MIT License](LICENSE). Referenced vendor documentation and third-party software are not distributed or relicensed by this project.
