"""SRM9000 HTTP monitor with optional speaker-volume control."""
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
from volume import VolumeControl

LOG = logging.getLogger("uvicorn.error")
MAX_ESTABLISHMENT_ATTEMPTS = 10
MAX_SERIAL_RETRY = 30


class SerialRecovery(Exception):
    """Protocol progress has stopped; a new serial session is required."""


def resolve(device):
    paths = glob.glob(device)
    if len(paths) != 1 or not Path(paths[0]).is_char_device():
        raise ValueError(f"Expected exactly one serial character device for {device!r}")
    return str(Path(paths[0]).resolve())


async def serial_input(monitor, device, baud=19200, poll=5, trace=False, retry=1, control=None, rx_poll=0.2):
    control = control or VolumeControl()
    clock = asyncio.get_running_loop().time
    retry_delay = retry
    recovering = False
    while True:
        try:
            with serial.Serial(resolve(device), baud, timeout=0, write_timeout=0.2,
                               exclusive=True, rtscts=False, dsrdtr=False, xonxoff=False) as port:
                decoder = Decoder()
                next_poll = 0.0
                last_state = clock()

                def send(wire):
                    if trace:
                        LOG.info("TX %s", wire.hex(" "))
                    if port.write(wire) != len(wire):
                        raise OSError("short serial write")

                def receive(payload):
                    nonlocal last_state, next_poll, retry_delay, recovering
                    if trace:
                        LOG.info("APP RX %s", payload.hex(" "))
                    was_receiving = monitor.reception is not None
                    if monitor.receive(payload):
                        last_state = clock()
                        # Only a valid application state report proves recovery.
                        retry_delay = retry
                        if recovering:
                            LOG.info("MAP27 serial connection recovered on %s", device)
                            recovering = False
                        receiving = monitor.reception is not None
                        if receiving != was_receiving:
                            next_poll = last_state + (min(poll, rx_poll) if receiving else poll)
                    control.receive(payload)

                def transition(ready, reason):
                    nonlocal next_poll
                    monitor.link_ready = ready
                    if ready:
                        monitor.transition("registering")
                        for query in (LOGIN, STATE, PMR_VERSION, VOLUME):
                            link.enqueue(query)
                        next_poll = clock() + poll
                    else:
                        control.disconnect()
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
                    # Allow the final LR its full response interval. Raw bytes
                    # (including repeated NULs) do not establish a MAP27 link.
                    if (not link.ready and
                            link.establishment_attempts >= MAX_ESTABLISHMENT_ATTEMPTS and
                            t >= link.retry_at):
                        raise SerialRecovery(
                            f"MAP27 establishment failed after {link.establishment_attempts} LR attempts")
                    # Transport ACKs and repeated link resets without a valid
                    # PMR state report do not prove a functioning application.
                    if t - last_state > max(20, 4 * poll):
                        raise SerialRecovery("PMR state report timeout")
                    control.pump(link, t)
                    if link.ready and not control.active and t >= next_poll:
                        if not link.queue and link.pending is None:
                            link.enqueue(STATE)
                        next_poll = t + (min(poll, rx_poll) if monitor.reception is not None else poll)
                    link.tick(t)
                    await asyncio.sleep(0.02)
        except (SerialRecovery, OSError, ValueError, serial.SerialException) as exc:
            # The context manager has closed the old port. Do not replay
            # pending application commands on the next connection.
            if isinstance(exc, SerialRecovery):
                monitor.serial_recoveries += 1
                LOG.warning("%s; reopening %s in %g s", exc, device, retry_delay)
            else:
                LOG.warning("Serial unavailable on %s: %s; retry in %g s",
                            device, exc, retry_delay)
            control.disconnect()
            monitor.link_ready = False
            monitor.transition("disconnected", str(exc))
            recovering = True
        await asyncio.sleep(retry_delay)
        retry_delay = min(MAX_SERIAL_RETRY, retry_delay * 2)


def create_app(radio="simoco", name="UHF Omni", *, device=None, baud=19200, poll=5, trace=False, allow_volume_control=False, rx_poll=0.2):
    monitor = Monitor(radio, name)
    control = VolumeControl(allow_volume_control)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(serial_input(monitor, device, baud, poll, trace, control=control, rx_poll=rx_poll)) if device else None
        try:
            yield
        finally:
            control.disconnect()
            monitor.transition("disconnected", "service shutdown")
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="SRM9000 monitor", version="1", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.monitor = monitor
    app.state.volume_control = control
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.get("/api/v1/info")
    async def info():
        return {**monitor.info(), "controls": {"volume": control.enabled}}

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

    @app.post("/api/v1/control/volume")
    async def set_volume(args: dict, x_tait_radio: str | None = Header(default=None)):
        if x_tait_radio != radio:
            raise HTTPException(403, "Set X-Tait-Radio to the configured radio ID")
        if set(args) != {"volume"}:
            raise HTTPException(422, "Expected only volume")
        status, result = await control.set(args["volume"], monitor.phase == "connected")
        return JSONResponse({"radio": radio, "action": "volume", **result},
                            status_code=status, headers={"Cache-Control": "no-store"})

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
    parser.add_argument("--rx-poll", type=float, default=0.2, help="signal state polling interval during RX")
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--allow-volume-control", action="store_true", help="enable explicit speaker volume POST")
    args = parser.parse_args()
    if args.baud <= 0 or not 1 <= args.port <= 65535 or not math.isfinite(args.poll) or args.poll < 0.5:
        parser.error("Expected positive baud, port 1-65535 and poll interval >= 0.5 seconds")
    if not math.isfinite(args.rx_poll) or args.rx_poll < 0.1:
        parser.error("RX polling interval must be at least 0.1 seconds")
    app = create_app(args.radio, args.name, device=args.device, baud=args.baud,
                     poll=args.poll, trace=args.trace, allow_volume_control=args.allow_volume_control, rx_poll=args.rx_poll)
    uvicorn.run(app, host="127.0.0.1", port=args.port, workers=1, proxy_headers=False,
                timeout_graceful_shutdown=3, access_log=False)


if __name__ == "__main__":
    main()
