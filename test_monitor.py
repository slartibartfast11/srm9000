import json
import unittest

from monitor import Monitor


IDLE = bytes.fromhex("00 9b 00 01 00 09 00 01")
CAPTURE = bytes.fromhex("00 9b 00 05 81 2b 00 2a")


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = Monitor()
        self.m.link_ready = True
        self.m.transition("registering")

    def test_initial_scan_and_rssi_poll(self):
        self.assertFalse(self.m.snapshot()["connected"])
        self.assertTrue(self.m.receive(IDLE))
        self.assertTrue(self.m.snapshot()["connected"])
        self.assertEqual(self.m.channel["mode"], "scanning")
        self.assertIsNone(self.m.channel["group"])
        self.assertEqual(self.m.reported_channel, 1)
        count = self.m.sequence
        self.m.receive(bytes.fromhex("00 9b 00 01 00 00 00 01"))
        self.assertEqual(self.m.sequence, count)
        self.assertEqual(self.m.snapshot()["rssi_dbm"], -130)

    def test_capture_order(self):
        self.m.receive(IDLE)
        n = self.m.sequence
        self.m.receive(CAPTURE)
        events = self.m.recent(after=n)
        self.assertEqual([e["event"] for e in events], ["channel.captured", "receiver.busy"])
        self.assertFalse(events[0]["busy"])
        self.assertTrue(events[1]["busy"])
        self.assertEqual(events[1]["channel"]["channel"], 42)
        n = self.m.sequence
        self.m.receive(IDLE)
        self.assertEqual([e["event"] for e in self.m.recent(after=n)],
                         ["receiver.idle", "channel.scanning"])

    def test_initial_capture(self):
        self.m.receive(CAPTURE)
        events = self.m.recent(("channel.*", "receiver.*"))
        self.assertIsNone(events[0]["busy"])
        self.assertTrue(events[1]["busy"])

    def test_disconnect_clears_stale_state(self):
        self.m.receive(CAPTURE)
        self.m.receive(bytes.fromhex("00 9b 01 06 33"))
        self.m.receive(bytes.fromhex("00 9c 15 00 00"))
        self.m.link_ready = False
        self.m.transition("disconnected", "unplugged")
        snap = self.m.snapshot()
        for key in ("channel", "busy", "rssi_dbm", "flags", "firmware", "volume"):
            self.assertIsNone(snap[key])
        self.assertFalse(snap["connected"])
        self.assertEqual(self.m.health()["error"], "unplugged")

    def test_firmware_volume_and_error(self):
        self.m.receive(IDLE)
        self.m.receive(bytes.fromhex("00 9b 01 06 33"))
        self.m.receive(bytes.fromhex("00 9c 15 ff 00"))
        self.m.receive(bytes.fromhex("00 c7 01"))
        self.assertEqual(self.m.firmware, "06.33")
        self.assertEqual(self.m.volume, 21)
        self.assertEqual(self.m.alert_offset, -1)
        self.assertEqual(self.m.last_radio_error, 1)

    async def test_snapshot_and_resume(self):
        self.m.receive(IDLE)
        stream = self.m.events()
        first = await anext(stream)
        await stream.aclose()
        self.assertIn("event: radio.snapshot", first)
        cursor = self.m.snapshot()["id"]
        self.m.receive(CAPTURE)
        stream = self.m.events(cursor, ("receiver.*",))
        first = await anext(stream)
        await stream.aclose()
        self.assertIn("event: receiver.busy", first)
        self.assertTrue(json.loads(first.split("data: ")[1])["busy"])

    async def test_expired_cursor(self):
        m = Monitor(history=1)
        m.receive(IDLE)
        m.receive(CAPTURE)
        stream = m.events("0", ("receiver.*",))
        first = await anext(stream)
        await stream.aclose()
        self.assertIn("event: radio.reset", first)


if __name__ == "__main__":
    unittest.main()
