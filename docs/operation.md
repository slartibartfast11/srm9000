# Installation and operation

SRM9000 can be used as a standalone serial diagnostic tool or as a continuously running radio interface with a local HTTP API. Each service instance owns one radio's serial connection.

## Hardware

Use a suitable SRM9000 FPP/programming cable providing the correct electrical levels for the radio's front interface. A USB-to-serial adapter is suitable if used with the appropriate cable; never connect RS-232 directly to the radio's TTL-level pins.

- Tested line settings: 19200 baud, 8 data bits, no parity, 1 stop bit (8N1), no hardware or software flow control.
- Opening the serial port can change modem-control line states. DTE registration may affect the local control head.
- Use a single serial client at a time. Stop the probe or any other application before starting the daemon.
- Check serial permissions (commonly the `dialout` group). Prefer appropriate permissions over running the Python application as root.
- For permanent deployments, prefer the device's stable symlink under `/dev/serial/by-id/` rather than assuming a particular `ttyUSB` number.

## Installation

From the repository directory:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v
```

Python 3.10+ is required by the HTTP service. The dependencies are pySerial, FastAPI and Uvicorn.

## Diagnostic probe

Replace `/dev/ttyUSB0` with your radio's serial device:

```sh
sudo fuser -v /dev/ttyUSB0
.venv/bin/python probe.py --device /dev/ttyUSB0 --baud 19200 --trace
```

This is a standalone command-line diagnostic. It establishes a MAP27 link, registers a DTE and requests state, firmware and volume. It does not change radio volume, channel, programming or transmit state.

| Option | Default | Meaning |
| --- | --- | --- |
| `--device` | Required | Serial character device |
| `--baud` | 19200 | Serial line rate |
| `--radio` | `simoco` | Local identifier attached to JSON output |
| `--seconds` | 30 | Run duration; 0 runs until interrupted |
| `--poll` | 5 | State poll interval in seconds; 0 disables periodic polls |
| `--trace` | Off | Wire-level diagnostics on stderr |

JSON messages are written one per line to stdout. Diagnostics and errors are written to stderr. On normal completion, exit 0 means a valid PMR state was seen on the current link, exit 1 means no valid PMR state was seen, and exit 2 means a serial failure. Interrupting the probe with Ctrl-C exits normally. The probe's link-connected event signifies transport establishment, not necessarily valid PMR state.

## Continuous service

Stop the probe. The following example uses the local radio identifier `srm9000`:

```sh
.venv/bin/python -m server srm9000 \
  --name "Workshop receiver" \
  --device /dev/ttyUSB0
```

The identifier is an application label, not an over-the-air radio ID. Start the service with `--allow-volume-control` to permit the optional speaker-volume write operation.

| Option | Default | Meaning |
| --- | --- | --- |
| Positional radio ID | `simoco` | Local radio identifier; used by the HTTP API |
| `--name` | `UHF Omni` | Human-readable label for the radio |
| `--device` | Required | Device path or glob matching exactly one character device |
| `--baud` | 19200 | Serial line rate (positive integer) |
| `--port` | 8215 | Local HTTP port (1–65535) |
| `--poll` | 5 | Idle state poll interval in seconds (minimum 0.5) |
| `--rx-poll` | 0.2 | Faster state poll interval during reception (minimum 0.1) |
| `--trace` | Off | Wire and application message diagnostics |
| `--allow-volume-control` | Off | Enable explicitly requested speaker-volume writes |

The service runs one serial loop and one HTTP worker; it binds to `127.0.0.1` only. No front end is needed. To monitor several radios, run a separate instance per radio with a different device, local ID and HTTP port.

Inspect the interface with:

```sh
api=http://127.0.0.1:8215/api/v1
curl -sS "$api/info" | jq
curl -sS "$api/status" | jq
curl -sS "$api/health" | jq
curl -N "$api/events"
```

Use the [API reference](api.md) for scripting and integration. Health reports a functioning PMR application connection, not simply a running process or an open serial port.

## systemd

An example service unit is supplied in [systemd/srm9000.service](../systemd/srm9000.service). It assumes the application and virtual environment are installed in `/opt/srm9000`, a dialout-accessible serial device at `/dev/ttyUSB5`, and HTTP port 8215.

Review and customise `ExecStart` before installation. In particular, substitute the actual stable serial device and intended radio identifier. The example unit enables volume control: remove `--allow-volume-control` for monitoring only. The service uses a dynamic user with supplemental dialout membership and basic filesystem protection.

Stop any foreground instance, then from the repository directory:

```sh
sudo install -m 0644 systemd/srm9000.service /etc/systemd/system/
sudoedit /etc/systemd/system/srm9000.service
sudo systemctl daemon-reload
sudo systemctl enable --now srm9000
journalctl -u srm9000 -n 30 --no-pager
curl -sS http://127.0.0.1:8215/api/v1/health | jq
```

Stop the service with `sudo systemctl stop srm9000` before using the diagnostic probe. Multiple radios need separate units or equivalent instance configuration; the supplied unit is not a multi-instance template.

The HTTP API is unauthenticated and trusts local clients. A radio identifier in a request is a targeting check, not a credential. Do not expose the control interface directly to untrusted networks; any remote-access layer must provide its own access control.

## Troubleshooting

1. **No serial device:** inspect the available devices and permissions. Confirm no other process owns the port.
2. **No MAP27 link:** check radio power, the cable and its electrical levels, front socket and interface configuration. Confirm baud rate; 9600 is an alternative to try if 19200 does not work.
3. **Link established but no PMR state:** a transport acknowledgement alone is not proof that application interrogation works. Look for a decoded state report in probe output or inspect `last_state_at` in service health.
4. **Invalid bytes or repeated handshake failures:** run the probe or service with `--trace` temporarily. An opened port can still deliver corrupt serial data.
5. **Service running but offline:** `GET /health` under `/api/v1` returns 503 when the radio is disconnected or registering. Inspect the service journal and health counters. The service normally recycles the serial port automatically after sustained protocol failure; see [recovery behaviour](protocol.md#session-recovery).

For a bench session, use the probe before changing service configuration. Firmware and hardware variants, cable/interface configurations and all fault conditions have not been exhaustively tested. Raw traces can contain radio activity and should be reviewed before sharing.
