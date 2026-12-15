"""One bounded speaker-volume transaction, owned by the serial loop."""
import asyncio
from probe import VOLUME


class VolumeControl:
    def __init__(self, enabled=False):
        self.enabled = enabled
        self.job = None

    @property
    def active(self):
        return self.job is not None

    def finish(self, status, **details):
        if not self.job:
            return
        job, self.job = self.job, None
        result = {"requested": job["level"], "change_attempted": job["attempted"],
                  "verified": status == 200, **details}
        if not job["future"].done():
            job["future"].set_result((status, result))

    def disconnect(self):
        self.finish(503, detail="Link lost; volume may have changed. Read status before retrying.")

    async def set(self, level, connected):
        if not self.enabled:
            return 403, {"detail": "Volume control disabled", "change_attempted": False}
        if type(level) is not int or not 0 <= level <= 31:
            return 422, {"detail": "Volume must be an integer from 0 to 31", "change_attempted": False}
        if not connected:
            return 503, {"detail": "Radio disconnected", "change_attempted": False}
        if self.active:
            return 409, {"detail": "Another volume transaction is active", "change_attempted": False}
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.job = {"level": level, "stage": "queued", "attempted": False,
                    "deadline": loop.time() + 5, "future": future}
        # The serial loop owns the transaction even if HTTP client disconnects.
        return await asyncio.shield(future)

    def pump(self, link, now):
        job = self.job
        if job is None:
            return
        if now >= job["deadline"]:
            attempted = job["attempted"]
            self.finish(504, detail="Volume readback timed out; inspect status before retrying")
            if attempted:
                # Flush outstanding packets, preventing a late set retry.
                link.reset(now, "volume transaction timeout")
            return
        if not link.ready or link.pending is not None or link.queue or not link.credit:
            return
        if job["stage"] == "queued":
            job["attempted"] = True
            job["stage"] = "set"
            link.enqueue(bytes((0, 0xba, 0, job["level"])))
        elif job["stage"] == "set":
            # The set has been transport-acknowledged. Query actual radio state.
            job["stage"] = "readback"
            link.enqueue(VOLUME)

    def receive(self, payload):
        job = self.job
        if not job:
            return
        if job["attempted"] and len(payload) == 3 and payload[:2] == b"\x00\xc7":
            self.finish(409, detail="Radio reported an error", error_code=payload[2])
        elif job["stage"] == "readback" and len(payload) == 5 and payload[:2] == b"\x00\x9c":
            level = payload[2]
            fields = {"volume": level, "alert_offset": int.from_bytes(payload[3:4], "big", signed=True),
                      "data_volume": payload[4]}
            if level == job["level"]:
                self.finish(200, **fields)
            else:
                self.finish(409, detail="Radio volume differs from request", **fields)
