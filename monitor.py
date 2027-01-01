"""Radio snapshots, reception observations and bounded event history for one SRM9000."""
import asyncio
import json
from collections import deque
from datetime import datetime, timezone
from uuid import uuid4

from probe import decode


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Monitor:
    def __init__(self, radio="simoco", name="UHF Omni", history=512):
        self.radio = radio
        self.name = name
        self.phase = "starting"
        self.error = None
        self.session = uuid4().hex
        self.sequence = 0
        self.history = deque(maxlen=history)
        self.changed = asyncio.Event()
        self.started = now()
        self.bytes_seen = self.rejected = self.frames = self.link_resets = 0
        self.serial_recoveries = 0
        self.last_byte = self.last_progress = self.last_state = None
        self.last_receiver = self.last_channel = None
        self.link_ready = False
        self.reception = None
        self.clear()

    def clear(self):
        self.channel = self.busy = self.rssi_dbm = self.reported_channel = None
        self.flags = self.firmware = self.volume = self.alert_offset = self.data_volume = None
        self.last_radio_error = None

    def info(self):
        return {"radio": self.radio, "name": self.name, "model": "SRM9000",
                "source": "serial", "capabilities": {
                    "receiver_activity": "enabled", "channel_reporting": "enabled",
                    "display": "unsupported", "position": "disabled", "rssi": "enabled"}}

    def snapshot(self):
        return {"radio": self.radio, "source": "serial", "model": "SRM9000",
                "phase": self.phase, "connected": self.phase == "connected",
                "id": f"{self.session}:{self.sequence}",
                "channel": self.channel, "busy": self.busy, "rssi_dbm": self.rssi_dbm,
                "reported_channel": self.reported_channel, "flags": self.flags,
                "firmware": self.firmware, "volume": self.volume,
                "alert_offset": self.alert_offset, "data_volume": self.data_volume,
                "last_radio_error": self.last_radio_error,
                "rx_rssi": self.reception_stats()}

    def health(self):
        return {"radio": self.radio, "source": "serial", "phase": self.phase,
                "connected": self.phase == "connected", "link_ready": self.link_ready,
                "started_at": self.started, "bytes_seen": self.bytes_seen,
                "rejected": self.rejected, "frames": self.frames,
                "link_resets": self.link_resets, "serial_recoveries": self.serial_recoveries,
                "last_byte_at": self.last_byte,
                "last_progress_at": self.last_progress, "last_state_at": self.last_state,
                "last_receiver_change_at": self.last_receiver,
                "last_channel_change_at": self.last_channel, "last_position_at": None,
                "error": self.error, "capture": {"mode": "off"}}

    def publish(self, event, **details):
        self.sequence += 1
        item = dict(self.snapshot(), event=event, timestamp=now(), **details)
        self.history.append((self.sequence, item))
        self.changed.set()
        self.changed = asyncio.Event()

    def reception_stats(self):
        if self.reception is None:
            return None
        r = self.reception
        return {**r, "average_dbm": round(r["sum_dbm"] / r["samples"], 2)}

    def finish_reception(self, stamp, reason):
        if self.reception is None:
            return
        stats = self.reception_stats()
        self.reception = None
        stats.update(end=stamp, reason=reason,
                     complete=stats["complete"] and reason in ("idle", "channel_change"))
        self.publish("receiver.reception", reception=stats)

    def sample_reception(self, record, stamp):
        channel = record["channel"]
        receiving = record["busy"] and not record["flags"]["transmitting"]
        # An unknown scan member is never treated as a known channel.
        label = channel["channel"] if channel["mode"] in ("selected", "captured") else None
        identity = {"channel": label, "zone": channel["zone"] if label is not None else None}
        if self.reception is not None:
            old = self.reception
            if not receiving or old["channel"] != identity:
                self.finish_reception(stamp, "tx" if record["flags"]["transmitting"] else
                                      "idle" if not receiving else "channel_change")
        if not receiving:
            return
        value = record["rssi_dbm"]
        if self.reception is None:
            self.reception = {"start": stamp, "channel": identity,
                              "complete": self.busy is not None and not (self.flags or {}).get("transmitting", False),
                              "initial_dbm": value, "min_dbm": value, "peak_dbm": value,
                              "sum_dbm": value, "samples": 1}
        else:
            r = self.reception
            r["samples"] += 1
            r["sum_dbm"] += value
            r["min_dbm"] = min(r["min_dbm"], value)
            r["peak_dbm"] = max(r["peak_dbm"], value)

    def transition(self, phase, error=None):
        if phase != "connected":
            self.finish_reception(now(), "link_lost")
            self.clear()
        if self.phase != phase or self.error != error:
            self.phase, self.error = phase, error
            self.publish("radio." + phase)

    def receive(self, payload):
        record = decode(payload)
        kind = record["event"]
        if kind == "message.unknown":
            return False
        self.last_progress = now()
        if kind == "radio.state":
            self.last_state = self.last_progress
            if self.phase != "connected":
                self.transition("connected")
            self.sample_reception(record, self.last_progress)
            old_flags = self.flags
            new_busy = record["busy"]
            new_channel = record["channel"]
            self.rssi_dbm = record["rssi_dbm"]
            self.reported_channel = record["reported_channel"]
            self.flags = record["flags"]
            # End an old reception before moving to another channel. For a new
            # capture publish the channel first, then busy, so clients can attribute it correctly.
            if self.busy is True and not new_busy:
                self.busy = False
                self.last_receiver = self.last_progress
                self.publish("receiver.idle")
            changed = self.channel != new_channel
            if changed:
                self.channel = new_channel
                self.last_channel = self.last_progress
                self.publish("channel." + new_channel["mode"])
            if self.busy != new_busy:
                self.busy = new_busy
                self.last_receiver = self.last_progress
                self.publish("receiver.busy" if new_busy else "receiver.idle")
            elif not changed and old_flags != self.flags:
                self.publish("radio.state")
            # RSSI-only changes update GET /status, not event history.
            return True
        if kind == "radio.version":
            if self.firmware != record["firmware"]:
                self.firmware = record["firmware"]
                self.publish(kind)
        elif kind == "radio.volume":
            keys = ("volume", "alert_offset", "data_volume")
            if any(getattr(self, k) != record[k] for k in keys):
                for k in keys:
                    setattr(self, k, record[k])
                self.publish(kind)
        elif kind == "radio.error":
            self.last_radio_error = record["error_code"]
            self.publish(kind, error_code=self.last_radio_error)
        elif kind == "selcall.received":
            self.publish(kind, selcall={"decode_mask": record["decode_mask"],
                                       "raw": record["raw"]})
        return False

    def recent(self, filters=(), after=0):
        return [item for seq, item in self.history if seq > after and (
            not filters or any(item["event"].startswith(f[:-1]) if f.endswith(".*")
                               else item["event"] == f for f in filters))]

    def cursor(self, last_id):
        if last_id == "0":
            return 0
        prefix, _, number = (last_id or "").partition(":")
        if prefix == self.session and number.isascii() and number.isdigit() and len(number) <= 20:
            return int(number)
        return -1

    async def events(self, last_id=None, filters=(), heartbeat=15):
        cursor = self.cursor(last_id)
        initial = not last_id
        while True:
            wake = self.changed
            end = self.sequence
            if not end - len(self.history) <= cursor <= end:
                batch = [dict(self.snapshot(), event="radio.snapshot" if initial else "radio.reset",
                              timestamp=now())]
            else:
                batch = self.recent(filters, after=cursor)
            cursor = end
            initial = False
            for item in batch:
                yield f"id: {item['id']}\nevent: {item['event']}\ndata: {json.dumps(item)}\n\n"
            try:
                await asyncio.wait_for(wake.wait(), timeout=heartbeat)
            except asyncio.TimeoutError:
                yield ": heartbeat\n\n"
