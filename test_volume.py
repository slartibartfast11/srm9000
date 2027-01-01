import asyncio
import unittest
from collections import deque
from volume import VolumeControl


class FakeLink:
    ready = True
    credit = 1
    pending = None

    def __init__(self):
        self.queue = deque()
        self.resets = []

    def enqueue(self, payload):
        self.queue.append(payload)

    def reset(self, now, reason):
        self.queue.clear()
        self.pending = None
        self.resets.append(reason)


class VolumeTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, level=20):
        c = VolumeControl(True)
        link = FakeLink()
        task = asyncio.create_task(c.set(level, True))
        await asyncio.sleep(0)
        return c, link, task

    async def test_verified_readback(self):
        c, link, task = await self.start()
        c.pump(link, 0)
        self.assertEqual(link.queue.popleft(), bytes.fromhex("00 ba 00 14"))
        link.pending = b"set"
        c.pump(link, 0)
        self.assertFalse(link.queue)
        c.receive(bytes.fromhex("00 9c 14 00 00"))
        self.assertFalse(task.done())
        link.pending = None
        c.pump(link, 0)
        self.assertEqual(link.queue.popleft(), bytes.fromhex("00 ba 03"))
        c.receive(bytes.fromhex("00 9c 14 ff 00"))
        status, result = await task
        self.assertEqual(status, 200)
        self.assertTrue(result["verified"])
        self.assertEqual(result["alert_offset"], -1)

    async def test_mismatch(self):
        c, link, task = await self.start()
        c.pump(link, 0)
        link.queue.clear()
        c.pump(link, 0)
        link.queue.clear()
        c.receive(bytes.fromhex("00 9c 15 00 00"))
        status, result = await task
        self.assertEqual(status, 409)
        self.assertFalse(result["verified"])
        self.assertEqual(result["volume"], 21)

    async def test_disconnect_and_no_replay(self):
        c, link, task = await self.start()
        c.pump(link, 0)
        link.queue.clear()
        c.disconnect()
        status, result = await task
        self.assertEqual(status, 503)
        self.assertTrue(result["change_attempted"])
        c.pump(link, 0)
        self.assertFalse(link.queue)

    async def test_timeout_flush(self):
        c, link, task = await self.start()
        c.pump(link, 0)
        c.pump(link, c.job["deadline"] + 1)
        status, result = await task
        self.assertEqual(status, 504)
        self.assertTrue(result["change_attempted"])
        self.assertFalse(link.queue)
        self.assertEqual(len(link.resets), 1)

    async def test_disabled_invalid_disconnected_busy(self):
        self.assertEqual((await VolumeControl().set(20, True))[0], 403)
        c = VolumeControl(True)
        for value in (True, -1, 32, "20", 20.0):
            self.assertEqual((await c.set(value, True))[0], 422)
        self.assertEqual((await c.set(20, False))[0], 503)
        c, link, task = await self.start()
        self.assertEqual((await c.set(21, True))[0], 409)
        c.disconnect()
        self.assertEqual((await task)[0], 503)

    async def test_radio_error(self):
        c, link, task = await self.start()
        c.pump(link, 0)
        link.queue.clear()
        c.receive(bytes.fromhex("00 c7 01"))
        self.assertEqual((await task)[0], 409)


if __name__ == "__main__":
    unittest.main()
