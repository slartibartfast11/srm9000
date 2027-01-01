# SRM9000

Native Python MAP27 monitoring for the Simoco SRM9000 series in conventional PMR mode. The Linux daemon provides a [Tait-compatible monitor API](https://github.com/slartibartfast11/tait/blob/main/docs/service.md) over HTTP and Server-Sent Events (SSE), with a standalone bench probe for diagnostics.

## Current capabilities

- MAP27 link negotiation, framing, CRC validation, acknowledgements and retransmission.
- Receiver state, reported channel and scan/capture status, firmware and RSSI readback.
- Per-reception RSSI summaries and bounded, resumable event history.
- Optional speaker-volume control with verified radio readback.
- Automatic serial-port recovery and systemd deployment.

The conventional PMR monitor has been tested with SRM9000 hardware at 19200 baud.
The serial-recovery logic has offline regression tests; physical recovery under
all adapter and radio failure conditions remains to be verified. Channel
selection, scan control, PTT, programming and AVL are not implemented.

## Bench test

Use a suitable FPP programming cable and a free serial port. Do not connect RS232 directly to the radio's TTL pins. Opening the port can change modem control lines; DTE registration may affect the local control head. This probe does not send PTT, Selcall, channel changes or programming commands.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v
sudo fuser -v /dev/ttyUSB5
.venv/bin/python probe.py --device /dev/ttyUSB5 --baud 19200 --trace
```

If no MAP27 response, check the cable, radio mode, front socket/power and baud rate; retry at 9600. The initial SRM9000 hardware session confirmed 19200 8N1, including link establishment, unsolicited and polled signal state and volume responses. The 6B software version request received a link ACK but no application response; the probe now also requests PMR software version via B9 01. Do not run two serial clients at once. If permission is denied, use the appropriate dialout group.

JSON lines go to stdout; wire traces and errors go to stderr. Default duration 30 seconds; use --seconds 0 for continuous operation. --poll 0 disables periodic state requests. Exit 1 indicates no signal state on the current link, 2 indicates serial failure. No RF is transmitted intentionally.

The link negotiates a one-packet window and performs CRC checking, DLE unstuffing, sequence tracking, acknowledgements, retransmission and keepalives. After link establishment it sends DTE registration, state, firmware and volume requests. A transport ACK is not application success.

## Compatibility and limits

Channel objects follow Tait's mode/zone/channel/group schema. Simoco reports a numeric field; while scanning/voting/Multiax is active and not stopped, its meaning is not yet verified (likely group number). We retain it as reported_channel and leave group and channel null. When stopped, captured is the common Tait-compatible representation; it does not imply the programmed mode was scanning rather than voting or Multiax. The shared flag is retained verbatim. Busy uses the valid-signal flag, not raw carrier (both are retained). RSSI and state flags are Simoco-specific extensions. The bench probe remains available; the HTTP daemon below provides the monitoring contract. No AVL or audio changes.

References: MAP27 v1.4 sections 3–4 and Appendix A1; TMC TNM-EIS-E-0003 revision 1.19 pages 10–20, 34, 36–37, 50. Original proprietary documents and binaries are not included. Implementation is independent, not a port of the Windows DLL. Basic hardware interoperability verified at 19200 baud; firmware 06.33 confirmed via B9 01; extended link reliability and unresolved scan/channel semantics remain areas for further testing.


## HTTP monitor

Stop the probe before opening the same serial device. Substitute the actual serial device for the example path below; a stable device symlink is recommended for deployment.

```sh
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v
.venv/bin/python -m server simoco --device /dev/ttyUSB5 --port 8215
```

In a second terminal:

```sh
api=http://127.0.0.1:8215/api/v1
curl -sS "$api/info" | jq
curl -sS "$api/status" | jq
curl -sS "$api/channel" | jq
curl -sS "$api/health" | jq
curl -sS "$api/events/recent?types=channel.*,receiver.*,radio.*&limit=20" | jq
curl -N "$api/events?types=channel.*,receiver.*,radio.*"
```

The API listens only on loopback. It uses the Tait channel and event shapes, a 512-event in-memory history, opaque resumable SSE IDs, snapshots/resets and 15-second idle heartbeats. RSSI-only polling changes are visible via status without generating events. Busy means valid signal, not merely carrier. The radio is connected only after a valid signal-state response; health returns 503 while disconnected/registering. After ten failed MAP27 link requests (about five seconds), or no valid PMR state for max(20 seconds, 4 × --poll), the monitor closes and reopens the serial port with a fresh decoder and protocol session. Device lookup/open/read/write failures are retried too. Reconnect delay starts at one second and doubles up to 30 seconds; a valid PMR state report resets it to one second. This also covers link loss after startup, including transport ACKs without PMR reports. Recovery and successful reconnection are logged; /health exposes a cumulative serial_recoveries count for protocol-triggered port recycling. Firmware and volume are read on registration. The sole optional write endpoint sets normal speaker volume; channel and display compatibility query endpoints remain disabled/unavailable. No position processing, RF controls or persistent capture yet.

Optional systemd service after stopping the foreground process:

```sh
sudo install -m 0644 systemd/srm9000.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start srm9000
journalctl -u srm9000 -n 30
curl -sS http://127.0.0.1:8215/api/v1/health | jq
```

The unit assumes /opt/srm9000, /dev/ttyUSB5, a dialout-accessible device and free port 8215. Review before starting. The example unit explicitly enables volume control; omit --allow-volume-control to disable it. Use a stable device symlink in production. Starting does not enable at boot. Stop with sudo systemctl stop srm9000. To use the companion Tait panel, configure an SRM9000 monitor source pointing to this loopback API.

## Speaker volume control

Start the server with --allow-volume-control (included in the example systemd unit). Default is disabled for manual invocation. The endpoint accepts only an integer 0–31 and requires an explicit target header. It never changes volume at startup, on reconnect, or on a GET request. Normal speaker volume only; alert and data settings are not written.

```sh
api=http://127.0.0.1:8215/api/v1
curl -sS "$api/status" | jq .volume
curl -sS -X POST "$api/control/volume" \
  -H 'X-Tait-Radio: simoco' -H 'Content-Type: application/json' \
  -d '{"volume":20}' | jq
```

The serial loop sends 00 BA 00 level, waits for its link ACK, then sends 00 BA 03. A fresh 9C report must match the requested level; a transport ACK alone is not success. An unchanged volume is still verified by a fresh report. Only one transaction at a time; busy/mismatch/radio error returns 409, disconnected 503, timeout 504. A failed transaction with change_attempted=true may already have changed speaker volume; inspect status before retrying. No automatic replay on reconnection. The existing MAP27 link may retransmit an unacknowledged packet within the transaction. A client disconnect does not undo an accepted request. The control is loopback-only, with the same target header convention as Tait; local clients are trusted.

With speaker-level recording, test small changes near the current calibrated value. This is radio volume readback, not a measurement of analogue recording gain. No guarantee of retention across power cycles or control-head attachment.

## Reception RSSI

Idle state requests remain at --poll (5 s); during valid RX, --rx-poll defaults
to 0.2 s (minimum 0.1 s). Requests are queued only when the MAP27 link is free,
and volume transactions retain priority. Every valid receive state report
contributes one sample; idle and TX reports do not. RSSI is the radio's
reported value, not a calibrated external measurement.

GET /status includes rx_rssi (null outside reception). Each completed observed
burst emits receiver.reception with reception.start/end (UTC), channel (number
or null and zone), initial_dbm, min_dbm, peak_dbm, sum_dbm, samples, average_dbm,
complete and reason. Average is the arithmetic mean of reported dBm samples,
not mean linear RF power. A capture change splits a burst; a link loss, TX
interruption or initial busy state yields a partial observation. Sample count
is actual reports, not an estimate of how many should have arrived. No
RSSI-only SSE events are emitted. The panel can archive the summary by event ID;
daemon history is bounded and in memory.

## Licence

The project's original source code is available under the [MIT License](LICENSE).
Referenced vendor documentation and third-party software are not distributed or relicensed by this project.
