# SRM9000

Native Python MAP27 monitoring for the Simoco SRM9000 series in conventional PMR mode. Intended to converge on the [Tait monitor API](https://github.com/slartibartfast11/tait/blob/main/docs/service.md).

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

Channel objects follow Tait's mode/zone/channel/group schema. Simoco reports the current channel number, not a zone or scan group ID; we retain the raw reported number and avoid labelling an active scan as a capture. Busy uses the valid-signal flag, not raw carrier (both are retained). RSSI and state flags are Simoco-specific extensions. JSON event lines are bench output, not yet the HTTP/SSE contract; the next milestone is a loopback daemon with /api/v1/info, /status, /channel, /health and events. No AVL or audio changes.

References: MAP27 v1.4 sections 3–4 and Appendix A1; TMC TNM-EIS-E-0003 revision 1.19 pages 10–20, 34, 36–37, 50. Original proprietary documents and binaries are not included. Implementation is independent, not a port of the Windows DLL. Basic hardware interoperability verified at 19200 baud; extended link reliability and scan/channel semantics remain to be tested.

