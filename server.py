"""Read-only SRM9000 HTTP monitor. One serial owner, one loopback worker."""
import argparse
import asyncio
import glob
import logging
import math
import re
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import serial
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from map27 import Decoder, Link
from monitor import Monitor, now
from probe import LOGIN, STATE, PMR_VERSION, VOLUME

LOG = logging.getLogger("uvicorn.error")


def resolve(device):
    paths = glob.glob(device)
    if len(paths) != 1 or not Path(paths[0]).is_char_device():
        raise ValueError(f"Expected exactly one serial character device for {device!r}")
    return str(Path(paths[0]).resolve())


async def serial_input(monitor, device, baud=19200, poll=5, trace=False, retry=3):
    clock = asyncio.get_running_loop().time
    while True:
        try:
            with serial.Serial(resolve(device), baud, timeout=0, write_timeout=0.2,
                               exclusive=True, rtscts=False, dsrdtr=False, xonxoff=False) as port:
                decoder = Decoder()
                next_poll = 0.0
                last_state = 0.0

                def send(wire):
                    if trace:
                        LOG.info("TX %s", wire.hex(" "))
                    if port.write(wire) != len(wire):
                        raise OSError("short serial write")

                def receive(payload):
                    nonlocal last_state
                    if trace:
                        LOG.info("APP RX %s", payload.hex(" "))
                    if monitor.receive(payload):
                        last_state = clock()

                def transition(ready, reason):
                    nonlocal next_poll, last_state
                    monitor.link_ready = ready
                    last_state = clock()
                    if ready:
                        monitor.transition("registering")
                        for query in (LOGIN, STATE, PMR_VERSION, VOLUME):
                            link.enqueue(query)
                        next_poll = clock() + poll
                    else:
                        monitor.link_resets += 1
                        monitor.transition("disconnected", reason)

                link = Link(send, receive, transition, t1=max(1.5, 12000 / baud))
                link.reset(clock())
                while True:
                    data = port.read(4096)
                    t = clock()
                    if data:
                        if trace:
                            LOG.info("RX %s", data.hex(" "))
                        monitor.bytes_seen += len(data)
                        monitor.last_byte = now()
                        before = decoder.rejected
                        packets = decoder.feed(data)
                        monitor.rejected += decoder.rejected - before
                        for packet in packets:
                            monitor.frames += 1
                            link.packet(packet, t)
                    # Transport ACKs do not prove a functioning application.
                    # A silent PMR state stream invalidates the snapshot.
                    if link.ready and t - last_state > max(20, 4 * poll):
                        link.reset(t, "PMR state report timeout")
                    if link.ready and t >= next_poll:
                        if not link.queue and link.pending is None:
                            link.enqueue(STATE)
                        next_poll = t + poll
                    link.tick(t)
                    await asyncio.sleep(0.02)
        except (OSError, ValueError, serial.SerialException) as exc:
            if monitor.error != str(exc):
                LOG.warning("Serial unavailable: %s", exc)
            monitor.link_ready = False
            monitor.transition("disconnected", str(exc))
        await asyncio.sleep(retry)


def create_app(radio="simoco", name="UHF Omni", *, device=None, baud=19200, poll=5, trace=False):
    monitor = Monitor(radio, name)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(serial_input(monitor, device, baud, poll, trace)) if device else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="SRM9000 monitor", version="1", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.monitor = monitor
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.get("/api/v1/info")
    async def info():
        return monitor.info()

    @app.get("/api/v1/status")
    async def status():
        return monitor.snapshot()

    @app.get("/api/v1/channel")
    async def channel():
        return {"radio": radio, "channel": monitor.channel}

    @app.get("/api/v1/health")
    async def health():
        return JSONResponse(monitor.health(), status_code=200 if monitor.phase == "connected" else 503)

    @app.get("/api/v1/queries")
    async def queries():
        return {"radio": radio, "connected": monitor.phase == "connected",
                "enabled": False, "queue_depth": 0, "control": False,
                "scan_target": None, "queries": {"channel": "unavailable", "display": "unavailable"}}

    @app.get("/api/v1/display")
    async def display():
        return {"radio": radio, "display": None}

    def parse_filters(types):
        filters = types.split(",") if types else []
        if len(filters) > 16 or any(not re.fullmatch(
                r"(radio|channel|receiver|position|ani|selcall)\.(\*|[a-z_]+)", f) for f in filters):
            raise HTTPException(400, "Invalid event filter")
        return filters

    @app.get("/api/v1/events/recent")
    async def recent(types: str = "", limit: int = Query(default=20, ge=1, le=512)):
        return monitor.recent(parse_filters(types))[-limit:]

    @app.get("/api/v1/events")
    async def events(types: str = "", last_event_id: str | None = Header(default=None)):
        return StreamingResponse(monitor.events(last_event_id, parse_filters(types)),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("radio", nargs="?", default="simoco")
    parser.add_argument("--name", default="UHF Omni")
    parser.add_argument("--device", required=True)
    parser.add_argument("--baud", type=int, default=19200)
    parser.add_argument("--port", type=int, default=8215)
    parser.add_argument("--poll", type=float, default=5)
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()
    if args.baud <= 0 or not 1 <= args.port <= 65535 or not math.isfinite(args.poll) or args.poll < 0.5:
        parser.error("Expected positive baud, port 1-65535 and poll interval >= 0.5 seconds")
    app = create_app(args.radio, args.name, device=args.device, baud=args.baud,
                     poll=args.poll, trace=args.trace)
    uvicorn.run(app, host="127.0.0.1", port=args.port, workers=1, proxy_headers=False,
                timeout_graceful_shutdown=3, access_log=False)


if __name__ == "__main__":
    main()
