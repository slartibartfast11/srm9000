# MAP27 implementation and development

SRM9000 is intended to be a general software interface to Simoco radios. It currently implements a subset of the MAP27 data link and conventional PMR application interface rather than a complete general-purpose MAP27 stack or replacement for the vendor programmer.

## Architecture

| Component | Responsibility |
| --- | --- |
| [map27.py](../map27.py) | Serial-transport-independent framing, FCS, incremental decoding and MAP27 link state machine |
| [probe.py](../probe.py) | PMR request constants and application-message decoding; standalone diagnostic CLI |
| [monitor.py](../monitor.py) | Radio state, health, reception observations and bounded event history |
| [volume.py](../volume.py) | A bounded, verified speaker-volume transaction |
| [server.py](../server.py) | Serial device lifecycle, polling, recovery and local HTTP/SSE API |
| [systemd/srm9000.service](../systemd/srm9000.service) | Example deployment unit |

The probe and the HTTP service use the same framing/link implementation and application decoder. The data-link code takes injected send, receive and link-transition callbacks and monotonic time values. It does not depend on pySerial, the HTTP service or any user interface.

The service is currently one serial owner per process. All MAP27 application requests, including explicit control requests, pass through that owner's link queue, so concurrent HTTP clients do not independently write to the radio.

The modules can be exercised directly in Python, including without hardware. The project does not yet provide a packaged, stable Python SDK or generic raw-MAP27 write API. The versioned HTTP interface in [api.md](api.md) is the documented interface for independent client applications.

## Data link

Frame handling uses the MAP27 start and stop sequences, DLE byte stuffing and a reflected, complemented CRC-16/FCS (low byte first). The incremental decoder handles fragmented and concatenated frames, validates FCS, and discards malformed framing before delivering a body to the link state machine.

The link negotiates a single-packet window. It implements LR (link request), LA (link acknowledgement) and LT (link transfer), maintains transmit/receive sequence numbers and peer credit, acknowledges receives, retransmits pending transfers and sends idle acknowledgements. Queued application payloads are bounded and the link resets on invalid acknowledgement sequence, peer reset, retry exhaustion or inactivity. This is a deliberately limited implementation for the supported radio interface; it is not a claim of compliance with every MAP27 operating mode or optional feature.

An offline framing example:

```python
from map27 import Decoder, frame

body = bytes.fromhex("01 0f 01 01")
wire = frame(body)
decoder = Decoder()
assert decoder.feed(wire[:4]) == []
assert decoder.feed(wire[4:]) == [body]
```

The frame/body example is a link request, not a radio application write. See the protocol tests for known FCS vectors, sequence handling, fragmentation and actual supported-format frame examples.

## PMR application messages

The following table describes the implemented subset, not the entire radio command set. Hex values show application payloads unless noted otherwise; a MAP27 LT frame carries the payload.

| Request or response | Implementation |
| --- | --- |
| `00 B5 00 00 00 01 06` | DTE registration at link establishment |
| `00 B9 00` | Request signal state |
| `00 9B 00 …` | Decode an 8-byte signal-state response: flags, RSSI and reported numeric channel |
| `00 B9 01` | Request PMR firmware version |
| `00 9B 01 …` | Decode firmware response; version bytes formatted in hex |
| `00 6B` / `00 7E …` | Legacy version query in the probe / recognised software-version report; query was transport-acknowledged but no application reply observed during initial testing |
| `00 BA 03` / `00 9C …` | Request / decode speaker volume, signed alert offset and data volume |
| `00 BA 00 level` | Explicit speaker-volume set (level 0–31), followed by a fresh readback |
| `00 C7 code` | Recognise radio error report |
| `00 9F …` | Recognise incoming Selcall report (decode mask and raw payload; not a full Selcall interpretation) |

Application messages with unknown types or unexpected lengths are not interpreted as current state. The probe reports them as unknown raw payloads. A transport ACK confirms link transfer, not that the radio accepted, applied or understood an application request.

In a recognised signal-state report, the flags are a big-endian 16-bit field, RSSI is decoded as the report byte minus 130 dBm, and the reported channel is a big-endian 16-bit number. The channel and receiver observations exposed by the API are described [here](api.md#channel-and-receiver-state). In particular, the shared scan/vote/Multiax flag and stopped flag allow an observation of active scanning or capture, but not verified identification of the active scan group or the channel number while scanning.

Hardware interoperability has been established in conventional PMR mode at 19200 baud; a firmware version of 06.33 was confirmed via the PMR version request. Other radio variants, configurations, firmware and protocol modes need independent validation.

## Session recovery

The persistent service, unlike the diagnostic probe, supervises the physical serial connection as well as the protocol link:

1. Resolve the configured serial device each time it is opened. Configure 8N1 with flow control disabled and exclusive serial ownership.
2. Create a fresh decoder/link; negotiate MAP27, register the DTE and request signal state, firmware and volume.
3. Treat the transport as established when the link negotiates successfully, but do not consider the radio connected until a valid PMR signal-state report arrives.
4. Poll at the configured idle interval or faster during receive activity. Polling is scheduled only when the link is available and no volume transaction is active. This preserves a single owner and avoids accumulating repeated polls.
5. If ten link requests fail to establish a session (approximately five seconds in the normal retry case), or no valid PMR state arrives for the greater of 20 seconds and four times the idle polling interval, close and reopen the serial port. Raw bytes and transport ACKs do not satisfy the application-health timeout.
6. Also retry device lookup, open, read and write failures. Reconnect delay starts at one second and doubles up to 30 seconds, resetting to one second only upon a valid PMR state report.

A new serial session has a new decoder and data-link state, while the HTTP service and its in-memory event history remain running. Pending application commands are not replayed on reconnection. An active reception is terminated as incomplete when its link is lost. Recovery warnings and successful reconnections are logged; health includes a separate protocol-triggered serial-recovery counter.

Synthetic serial-loop regression tests exercise repeated invalid serial input, successful reconnection, application timeout despite transport ACKs, loss of PMR state after a working session, bounded retries and prevention of volume-command replay. These do not prove recovery from every electrical, driver or radio failure; physical validation remains necessary.

## Extending radio control

The current volume transaction is an example of how to develop an independently usable control:

- Establish the application command and response semantics using documentation and hardware evidence.
- Keep the radio model's native values and unknown fields separate from any UI-facing interpretation.
- Validate requests and route them through the serial owner's bounded link queue, not through a second serial client.
- Distinguish transport acknowledgement from application completion. Where the radio supports it, request fresh state and compare it against the requested result.
- Fail explicitly on timeout, rejection or ambiguous state. Avoid automatically replaying writes after link loss. Document uncertain outcomes where a radio might already have applied the request.
- Add offline synthetic protocol tests and verify behaviour with the intended radio/firmware before treating a command as supported.

Planned areas include explicit channel selection and readback, scan/vote control and additional radio functions where the MAP27 interface supports them. They are not implemented merely because the existing service can report corresponding state. Programming, PTT, outbound Selcall and AVL are outside the current implemented scope. The goal is a practical software-controlled radio interface, not a replacement for a particular front end.

Run the full offline test suite after changes:

```sh
.venv/bin/python -m unittest -v
```

## Protocol references

- MAP27 specification v1.4, sections 3–4 and Appendix A1 (framing, data link and FCS).
- TMC TNM-EIS-E-0003, SRM9000 Serial Commands Definitions, revision 1.19, pages 10–20, 34, 36–37 and 50 (PMR application interface).

Original vendor documents and binaries are not included. The implementation is independent Python code, not a port of the proprietary Windows DLL.
