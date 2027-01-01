"""Exercise the daemon's real serial loop with a fake UART and clock."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import server
from map27 import Decoder, LA, LR, LT, frame
from monitor import Monitor
from probe import STATE
from volume import VolumeControl

IDLE = bytes.fromhex("00 9b 00 01 00 09 00 01")
BUSY = bytes.fromhex("00 9b 00 05 81 2b 00 2a")
LR_WIRE = bytes.fromhex("16 10 02 01 0f 01 01 10 03 b7 c9")


class FakePort:
    def __init__(self, mode, *, state=IDLE, states=None):
        self.mode = mode
        self.state = state
        self.states = states
        self.rx_seq = 1
        self.incoming = bytearray()
        self.writes = []
        self.closed = False
        self.decoder = Decoder()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def read(self, size):
        data = bytes(self.incoming[:size])
        del self.incoming[:size]
        return data

    def write(self, wire):
        self.writes.append(wire)
        body, = self.decoder.feed(wire)
        if self.mode == "nul":
            # Simulate a UART that returns only invalid bytes per LR.
            if body[0] == LR:
                self.incoming.extend(bytes(25))
        elif body[0] == LR:
            self.rx_seq = 1
            self.incoming.extend(frame(bytes((LA, 1, 1, 0))))
        elif body[0] == LT:
            self.incoming.extend(frame(bytes((LA, (body[1] + 1) % 256, 1, 0))))
            if body[4:] == STATE and self.mode == "healthy" and self.states != 0:
                self.incoming.extend(frame(bytes((LT, self.rx_seq, 1, 0)) + self.state))
                self.rx_seq = (self.rx_seq + 1) % 256
                if self.states is not None:
                    self.states -= 1
        return len(wire)


class SerialRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def run_loop(self, planned_ports, stop, *, control=None, on_sleep=None):
        self.monitor = Monitor()
        self.opened = []
        self.delays = []
        self.elapsed = 0.0

        def open_port(*args, **kwargs):
            self.assertTrue(all(port.closed for port in self.opened))
            self.assertEqual(args, ("/dev/ttyUSB4", 19200))
            self.assertTrue(kwargs["exclusive"])
            plan = planned_ports.pop(0)
            if isinstance(plan, Exception):
                raise plan
            self.opened.append(plan)
            return plan

        async def sleep(delay):
            if delay >= 1:
                self.assertTrue(all(port.closed for port in self.opened))
                self.assertFalse(self.monitor.link_ready)
                self.assertFalse(self.monitor.snapshot()["connected"])
                self.assertIsNone(self.monitor.channel)
                self.delays.append(delay)
            self.elapsed += delay
            if on_sleep:
                await on_sleep()
            if stop():
                raise asyncio.CancelledError
            self.assertLess(self.elapsed, 300, "serial loop did not recover")

        fake = SimpleNamespace(
            get_running_loop=lambda: SimpleNamespace(time=lambda: self.elapsed),
            sleep=sleep,
        )
        session = self.monitor.session
        with patch.object(server, "asyncio", fake), \
                patch.object(server, "resolve", return_value="/dev/ttyUSB4"), \
                patch.object(server.serial, "Serial", side_effect=open_port), \
                self.assertLogs(server.LOG, level="INFO") as logs:
            with self.assertRaises(asyncio.CancelledError):
                await server.serial_input(self.monitor, "/dev/serial/by-id/radio", control=control)
        self.assertTrue(all(port.closed for port in self.opened))
        self.assertEqual(self.monitor.session, session)
        return logs.output

    async def test_nul_stream_reopens_after_ten_lr_and_recovers(self):
        broken = FakePort("nul")
        healthy = FakePort("healthy")
        logs = await self.run_loop([broken, healthy],
                                   lambda: self.elapsed >= 60 and self.monitor.phase == "connected")
        self.assertEqual(broken.writes, [LR_WIRE] * 10)
        self.assertGreaterEqual(self.monitor.bytes_seen, 250)
        self.assertEqual(len(self.opened), 2)
        self.assertEqual(self.monitor.health()["serial_recoveries"], 1)
        self.assertEqual(self.delays, [1])
        self.assertTrue(any("establishment failed after 10" in msg for msg in logs))
        self.assertTrue(any("serial connection recovered" in msg for msg in logs))

    async def test_ack_without_state_reopens(self):
        broken = FakePort("ack_only")
        healthy = FakePort("healthy")
        logs = await self.run_loop([broken, healthy],
                                   lambda: self.monitor.phase == "connected")
        self.assertEqual(self.delays, [1])
        self.assertGreaterEqual(self.elapsed, 21)
        self.assertEqual(self.monitor.serial_recoveries, 1)
        self.assertTrue(any("PMR state report timeout" in msg for msg in logs))

    async def test_established_busy_session_loses_state_and_recovers(self):
        broken = FakePort("healthy", state=BUSY, states=1)
        healthy = FakePort("healthy")
        await self.run_loop([broken, healthy],
                            lambda: len(self.opened) == 2 and self.monitor.phase == "connected")
        self.assertEqual(self.delays, [1])
        self.assertEqual(self.monitor.serial_recoveries, 1)
        self.assertFalse(self.monitor.busy)
        events = self.monitor.recent(("receiver.reception",))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["reception"]["reason"], "link_lost")
        self.assertFalse(events[0]["reception"]["complete"])

    async def test_backoff_capped_and_reset_after_actual_state(self):
        good_then_dead = FakePort("healthy", states=1)
        final = FakePort("healthy")
        plans = [OSError("unplugged") for _ in range(7)]
        plans += [good_then_dead, final]
        await self.run_loop(plans, lambda: len(self.opened) == 2 and self.monitor.phase == "connected")
        self.assertEqual(self.delays, [1, 2, 4, 8, 16, 30, 30, 1])
        self.assertEqual(self.monitor.serial_recoveries, 1)

    async def test_pending_volume_not_replayed_on_recovery(self):
        control = VolumeControl(True)
        bad = FakePort("healthy", states=1)
        good = FakePort("healthy")
        task = None

        async def on_sleep():
            nonlocal task
            if self.monitor.phase == "connected" and task is None:
                task = asyncio.create_task(control.set(22, True))
                await asyncio.sleep(0)
                # Simulate a physical disconnect before the write is issued.
                bad.mode = "nul"

        await self.run_loop([bad, good],
                            lambda: len(self.opened) == 2 and self.monitor.phase == "connected",
                            control=control, on_sleep=on_sleep)
        # The existing bounded volume transaction can time out first; either
        # outcome must fail rather than silently replaying a write.
        status, result = await task
        self.assertIn(status, (503, 504))
        self.assertFalse(result["verified"])
        self.assertFalse(control.active)
        for wire in good.writes:
            body, = Decoder().feed(wire)
            self.assertFalse(body[0] == LT and body[4:7] == bytes.fromhex("00 ba 00"))
