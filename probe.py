"""Receive-only SRM9000 PMR bench probe; no RF or configuration commands."""
import argparse
import json
import logging
import time
from datetime import datetime, timezone

from map27 import Decoder, Link

LOG = logging.getLogger("srm9000")
LOGIN = bytes.fromhex("00 b5 00 00 00 01 06")
STATE = bytes.fromhex("00 b9 00")
VERSION = bytes.fromhex("00 6b")
PMR_VERSION = bytes.fromhex("00 b9 01")
VOLUME = bytes.fromhex("00 ba 03")

FLAGS = {
    "carrier": 0, "ctcss_open": 1, "selcall_open": 2, "transmitting": 4,
    "selcall_called": 5, "selcall_on_call": 6, "valid_signal": 7,
    "scan_vote_multiax": 8, "dual_watch": 9, "stopped": 10,
    "talkaround": 11, "low_power": 12,
}


def decode(payload):
    if len(payload) < 2 or payload[0] != 0:
        return {"event": "message.unknown", "raw": payload.hex(" ")}
    if payload[1:3] == b"\x9b\x00" and len(payload) == 8:
        bits = int.from_bytes(payload[3:5], "big")
        flags = {name: bool(bits & (1 << bit)) for name, bit in FLAGS.items()}
        number = int.from_bytes(payload[6:8], "big")
        mode = ("captured" if flags["stopped"] else "scanning") if flags["scan_vote_multiax"] else "selected"
        # Do not claim a scan group ID or a stable capture when actively scanning.
        return {"event": "radio.state", "channel": {
            "mode": mode, "zone": None, "channel": number if mode != "scanning" else None,
            "group": None}, "busy": flags["valid_signal"],
            "rssi_dbm": payload[5] - 130, "reported_channel": number,
            "flags": flags}
    if payload[1:3] == b"\x9b\x01" and len(payload) == 5:
        return {"event": "radio.version", "firmware": f"{payload[3]:02x}.{payload[4]:02x}",
                "raw": payload.hex(" ")}
    if payload[1] == 0x7e and len(payload) >= 8:
        return {"event": "radio.version", "firmware": f"{payload[6]:02x}.{payload[7]:02x}",
                "raw": payload.hex(" ")}
    if payload[1] == 0x9c and len(payload) == 5:
        return {"event": "radio.volume", "volume": payload[2],
                "alert_offset": int.from_bytes(payload[3:4], "big", signed=True),
                "data_volume": payload[4]}
    if payload[1] == 0xc7 and len(payload) == 3:
        return {"event": "radio.error", "error_code": payload[2]}
    if payload[1] == 0x9f and len(payload) == 11:
        return {"event": "selcall.received", "decode_mask": payload[2],
                "raw": payload.hex(" ")}
    return {"event": "message.unknown", "raw": payload.hex(" ")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True)
    parser.add_argument("--baud", type=int, default=19200)
    parser.add_argument("--radio", default="simoco")
    parser.add_argument("--seconds", type=float, default=30,
                        help="run duration; zero means until interrupted")
    parser.add_argument("--poll", type=float, default=5,
                        help="state polling interval; zero disables periodic polling")
    parser.add_argument("--trace", action="store_true", help="raw wire hex on stderr")
    args = parser.parse_args()
    if args.seconds < 0 or args.poll < 0 or args.baud <= 0:
        parser.error("invalid duration, polling interval or baud rate")
    logging.basicConfig(level=logging.DEBUG if args.trace else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    import serial
    decoder = Decoder()
    seen_state = False
    next_poll = 0.0

    def output(record):
        print(json.dumps({"radio": args.radio, "model": "SRM9000", "source": "serial",
                          "timestamp": datetime.now(timezone.utc).isoformat(),
                          **record}), flush=True)

    try:
        # FPP lead must provide the appropriate electrical levels. No flow control.
        with serial.Serial(args.device, args.baud, timeout=0.05, write_timeout=1,
                           exclusive=True, rtscts=False, dsrdtr=False, xonxoff=False) as port:
            def send(wire):
                LOG.debug("TX %s", wire.hex(" "))
                port.write(wire)

            def receive(payload):
                nonlocal seen_state
                LOG.debug("APP RX %s", payload.hex(" "))
                record = decode(payload)
                if record["event"] == "radio.state":
                    seen_state = True
                output(record)

            def transition(ready, reason):
                nonlocal next_poll, seen_state
                seen_state = False
                output({"event": "radio.connected" if ready else "radio.disconnected",
                        "phase": "connected" if ready else "disconnected",
                        "connected": ready, "channel": None, "busy": None, "error": reason})
                if ready:
                    for query in (LOGIN, STATE, VERSION, PMR_VERSION, VOLUME):
                        link.enqueue(query)
                    next_poll = time.monotonic() + args.poll

            # Conservative timeout for worst-case stuffed frames at selected rate.
            link = Link(send, receive, transition, t1=max(1.5, 12000 / args.baud))
            start = time.monotonic()
            link.reset(start)
            while not args.seconds or time.monotonic() - start < args.seconds:
                data = port.read(min(port.in_waiting or 1, 4096))
                now = time.monotonic()
                if data:
                    LOG.debug("RX %s", data.hex(" "))
                    before = decoder.rejected
                    for packet in decoder.feed(data):
                        link.packet(packet, now)
                    if decoder.rejected != before:
                        LOG.warning("Rejected frame(s): %d", decoder.rejected - before)
                if link.ready and args.poll and now >= next_poll:
                    if not link.queue and link.pending is None:
                        link.enqueue(STATE)
                    next_poll = now + args.poll
                link.tick(now)
    except KeyboardInterrupt:
        return 0
    except (OSError, serial.SerialException) as exc:
        LOG.error("%s", exc)
        return 2
    if not seen_state:
        LOG.error("No valid PMR signal state received on the current link")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
