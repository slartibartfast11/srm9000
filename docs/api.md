# HTTP API

The SRM9000 service provides a versioned JSON/HTTP interface and a Server-Sent Events (SSE) stream. It is straightforward to use from shell scripts, Python and other applications, without a specialised client.

All paths below are relative to `http://127.0.0.1:8215/api/v1` (or the port supplied with `--port`). The service binds to IPv4 loopback and accepts HTTP Host values of `localhost` or `127.0.0.1`. It does not provide authentication, HTTPS or interactive OpenAPI documentation. Local clients are trusted; secure any remote access separately.

## Endpoints

| Method and path | Purpose |
| --- | --- |
| GET /info | Radio configuration, model, supported monitoring capabilities and enabled controls |
| GET /status | Current radio snapshot, including the last valid state |
| GET /channel | Current interpreted channel object |
| GET /health | Radio connection, counters, timestamps and diagnostics; HTTP 200 or 503 |
| GET /events | Live SSE stream with resumable event IDs |
| GET /events/recent | Bounded recent event history as JSON |
| POST /control/volume | Optional speaker-volume control with verified readback |
| GET /display | Compatibility endpoint; display is always null |
| GET /queries | Compatibility endpoint; channel/display query control is unavailable |

A minimal independent client:

```python
import json
from urllib.request import urlopen

with urlopen("http://127.0.0.1:8215/api/v1/status", timeout=5) as response:
    state = json.load(response)

if state["connected"]:
    print(state["channel"], state["busy"], state["rssi_dbm"])
else:
    print("Radio unavailable:", state["phase"])
```

## Radio identity and capabilities

`GET /info` returns the configured `radio` identifier, `name`, `model`, `source`, a `capabilities` object and a `controls` object. The identifier is a caller-assigned string used to target a particular local service; it is not a radio's on-air identity.

Read `controls.volume` to determine whether speaker-volume control was enabled. The legacy `GET /queries` endpoint always reports query control as unavailable; it is not a capability check for volume control.

## Current state

`GET /status` reports these fields:

| Field | Meaning |
| --- | --- |
| `radio`, `source`, `model` | Configured identifier, serial source and radio model |
| `phase`, `connected` | Application connection state; see health below |
| `id` | Opaque current event cursor |
| `channel` | Interpreted channel object, or null if unknown |
| `reported_channel` | Raw numeric channel/group field received from the radio, or null |
| `busy` | Valid-signal flag, not simply RF carrier; null if unknown |
| `rssi_dbm` | Radio-reported signal strength in dBm |
| `flags` | Radio state bit flags |
| `firmware` | Reported software version string |
| `volume`, `alert_offset`, `data_volume` | Speaker-level and related readback fields |
| `last_radio_error` | Most recently reported radio error code, or null |
| `rx_rssi` | In-progress reception summary, or null |

An unknown value is represented as JSON null rather than a guessed value. Disconnection clears cached radio state; health timestamps and counters retain their diagnostic history. A snapshot's event cursor is not a revision number for every value: RSSI-only polling updates can change the snapshot without generating an event.

### Channel and receiver state

The `channel` object, also returned by `GET /channel`, has four fields. Example (a selected channel):

```json
{"mode":"selected","zone":null,"channel":100,"group":null}
```

| Mode | Interpretation |
| --- | --- |
| `selected` | Radio reports that scan/vote/Multiax is not active; numeric channel is available |
| `scanning` | Scan/vote/Multiax is active and not stopped; active channel is unknown |
| `captured` | Scan/vote/Multiax is active and the radio reports it is stopped; numeric channel is available |

The underlying PMR response exposes a shared scan/vote/Multiax flag, not three independently identified modes. `captured` therefore does not prove conventional scanning was the programmed mode. The raw `reported_channel` value is always retained in state reports, including active scanning; its significance while scanning is not yet verified. `zone` and `group` remain null rather than asserting unverified identities. These are observations, not writable channel selection fields.

`flags` contains these booleans when a state report is available:

`carrier`, `ctcss_open`, `selcall_open`, `transmitting`, `selcall_called`, `selcall_on_call`, `valid_signal`, `scan_vote_multiax`, `dual_watch`, `stopped`, `talkaround`, `low_power`.

Receiver busy follows `valid_signal`. Use `carrier` when you specifically need carrier detection; use `transmitting` to distinguish transmit state. Reception RSSI statistics exclude transmit samples.

## Health and recovery

`GET /health` returns HTTP 200 only once a valid PMR signal-state report has been received for the current connection. Other phases return HTTP 503, including when the HTTP process itself is running successfully:

| Phase | Meaning |
| --- | --- |
| `starting` | Service is initialising |
| `disconnected` | No usable application connection; establishing or recovering |
| `registering` | MAP27 link established; awaiting application state |
| `connected` | Valid PMR state received |

The response includes `link_ready` separately from `connected`. An established link or traffic at the serial port does not itself establish radio application health.

Diagnostics include:

| Field | Meaning |
| --- | --- |
| `started_at` | Monitor process start time (UTC) |
| `bytes_seen` | All received serial bytes, including noise |
| `frames` | CRC-valid decoded MAP27 frames, not necessarily application state |
| `rejected` | Decoder framing/FCS rejections; not every noise byte is a rejected frame |
| `link_resets` | Link establishment/reset transitions, including initial establishment |
| `serial_recoveries` | Protocol-triggered serial port recycle count |
| `last_byte_at` | Time of most recent received bytes |
| `last_progress_at` | Time of most recent recognised PMR application message |
| `last_state_at` | Time of most recent valid signal-state report |
| `last_receiver_change_at`, `last_channel_change_at` | Last reported receiver or channel change |
| `error` | Current connection error/reason, or null |
| `last_position_at`, `capture` | Reserved compatibility fields; position is unavailable and capture is off |

Timestamps are UTC strings or null if never observed. Counters are process-lifetime values. The serial port is reopened after sustained protocol failure without restarting the HTTP service. See [session recovery](protocol.md#session-recovery) for timing and limits.

## Events and reception statistics

Connect to the SSE stream using a normal HTTP client:

```sh
api=http://127.0.0.1:8215/api/v1
curl -N "$api/events?types=radio.*,channel.*,receiver.*"
curl -sS "$api/events/recent?types=receiver.*&limit=20" | jq
```

The optional `types` parameter accepts up to 16 comma-separated exact event names or namespace wildcards such as `receiver.*`. Omit it for all events. Recent history defaults to 20 records and supports a limit from 1 to 512; results are in chronological order.

Every delivered event includes a snapshot, `event` name, `id`, UTC `timestamp` and any event-specific information. SSE sends standard `id:`, `event:` and `data:` lines. A new stream starts with `radio.snapshot`. A client can supply its last delivered cursor as the `Last-Event-ID` header to resume. If the cursor is from another process or is outside the retained window, the server sends `radio.reset` with current state instead of pretending to recover missing events. Snapshot/reset events are sent even if they do not match the filter. An idle stream sends a comment heartbeat after 15 seconds without an event wakeup.

Event IDs are opaque. The daemon retains up to 512 events in memory; restarting it loses history. Clients needing a longer history should persist received events themselves. Neither history endpoint nor heartbeat is confirmation of current radio health.

### Event types

| Event | Meaning |
| --- | --- |
| `radio.snapshot`, `radio.reset` | Initial/current state for stream synchronisation |
| `radio.connected`, `radio.registering`, `radio.disconnected` | Application phase transition |
| `radio.state` | Radio-state flag change when no separate channel/receiver change event is published |
| `radio.version`, `radio.volume`, `radio.error` | Firmware, volume readback or radio error report |
| `channel.selected`, `channel.scanning`, `channel.captured` | Channel observation changed |
| `receiver.busy`, `receiver.idle` | Valid-signal state changed |
| `receiver.reception` | End of a reception observation; includes a reception summary |
| `selcall.received` | Recognised incoming Selcall report, including decode mask and raw payload |

Connection and channel/receiver transitions may arrive as separate events; a `radio.connected` event can precede fully populated state. Use the following events or GET /status for the complete current snapshot. A newly captured channel is published before a new busy event; a finished reception is published before the transition to a different channel or idle state.

### RSSI summaries

Idle state requests default to 5 seconds; valid receive bursts use a faster requested interval (default 0.2 seconds). Actual report timing depends on link availability and radio responses, and control transactions take priority. RSSI-only updates appear in GET /status without emitting individual SSE events.

`rx_rssi` contains the current burst's summary. The completed `receiver.reception` event contains `reception`, with:

- `start`, `end`: UTC observation bounds (`end` is present for a finished observation).
- `channel`: observed channel number and zone, or null fields when the channel is unknown.
- `initial_dbm`, `min_dbm`, `peak_dbm`, `sum_dbm`, `samples`, `average_dbm`: statistics over the actual radio reports. The average is the arithmetic mean of dBm values, not mean linear RF power.
- `complete`: whether the observation has a known start and a qualifying observed end; initial busy state, link loss or TX interruption may produce a partial burst.
- `reason`: `idle`, `channel_change`, `tx` or `link_lost` (finished observations only).

A capture change splits observations. RSSI is the radio's reported value, not a calibrated external measurement. The sample count is the number received, not an estimate of how many would have arrived.

## Speaker-volume control

This is currently the only supported write operation. Enable it explicitly when starting the service:

```sh
.venv/bin/python -m server srm9000 --device /dev/ttyUSB0 --allow-volume-control
```

The API requires a matching radio identifier in the `X-Tait-Radio` header and only an integer `volume` field in the JSON request body. Valid values are 0–31.

```sh
api=http://127.0.0.1:8215/api/v1
curl -sS "$api/status" | jq .volume
curl -sS -X POST "$api/control/volume" \
  -H 'X-Tait-Radio: srm9000' \
  -H 'Content-Type: application/json' \
  -d '{"volume":20}' | jq
```

The service sends a speaker-volume write, waits for its transport acknowledgement, requests a fresh volume report, and compares the reported level with the requested level. Only a matching readback is success; it also verifies requests to set the already-reported value.

| HTTP status | Result |
| --- | --- |
| 200 | Requested level verified by fresh radio readback |
| 403 | Control disabled or target header missing/incorrect |
| 409 | Another volume transaction active, radio error, or readback mismatch |
| 422 | Invalid request structure, value, or type |
| 503 | Radio disconnected or session lost during the transaction |
| 504 | Readback transaction timed out |

Responses to accepted transactions include `requested`, `change_attempted`, and `verified` in addition to radio/action information. Successful readback includes `volume`, `alert_offset` and `data_volume`; early validation errors may contain only error details. A failed request with `change_attempted: true` **may have changed the radio**. Inspect fresh status before retrying; do not assume a negative result means the previous volume was preserved.

One transaction is active at a time, with a five-second deadline. An accepted transaction may continue even if the HTTP client disconnects. The MAP27 link can retry an unacknowledged packet within a transaction, but pending writes are not replayed after re-establishment or serial recovery. The radio reads volume at startup/reconnection; it does not restore a saved setting or change volume automatically.

Only speaker volume is written. Alert-offset and data-volume values are read back but not changed. No guarantee is made about persistence across power cycles or local control-head attachment. In speaker-level audio installations, adjust carefully around the current calibrated setting.

## Compatibility conventions

The API's channel object, event names and target header originated in the [Tait radio-monitoring project](https://github.com/slartibartfast11/tait). They were retained to make it possible to use the same clients with more than one radio family.

In particular, `X-Tait-Radio` is a legacy name for the explicit target identifier, not a dependency on Tait software or hardware. No dashboard is needed. The read-only display/query placeholders likewise allow existing clients to detect unavailable features. These names and the v1 contract are preserved for current integrations; new radio-specific functionality can be added separately as it is understood.
