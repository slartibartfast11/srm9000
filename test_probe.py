import unittest

from map27 import Decoder, Link, fcs, frame
from probe import decode, LOGIN


class ProtocolTests(unittest.TestCase):
    def test_published_fcs_vector(self):
        self.assertEqual(fcs(b"\x3b"), b"\x01\x6c")

    def test_fragmented_stuffed_frame(self):
        body = b"\x04\x10\x01\x00\x00\x10\x03"
        d = Decoder()
        packets = []
        for octet in frame(body):
            packets.extend(d.feed(bytes((octet,))))
        self.assertEqual(packets, [body])

    def test_multiple_and_bad_crc(self):
        body = b"\x02\x01\x01\x00"
        bad = bytearray(frame(body))
        bad[-1] ^= 1
        d = Decoder()
        self.assertEqual(d.feed(b"noise" + bad + frame(body) * 2), [body, body])
        self.assertEqual(d.rejected, 1)

    def test_link_login_ack_and_duplicate(self):
        tx, rx, transitions = [], [], []
        link = Link(tx.append, rx.append, lambda ready, reason: transitions.append(ready))
        link.reset(0)
        link.packet(b"\x01\x0f\x01\x01", 0.1)
        self.assertTrue(link.ready)
        link.enqueue(LOGIN)
        link.tick(0.2)
        self.assertIsNone(link.pending)
        link.packet(b"\x02\x01\x01\x00", 0.3)
        link.tick(0.4)
        self.assertEqual(Decoder().feed(tx[-1]), [b"\x04\x01\x01\x00" + LOGIN])
        link.packet(b"\x02\x02\x01\x00", 0.5)
        self.assertIsNone(link.pending)
        incoming = b"\x04\x01\x01\x00\x00\x9b"
        link.packet(incoming, 0.6)
        link.packet(incoming, 0.7)
        self.assertEqual(rx, [b"\x00\x9b"])
        link.packet(b"\x01\x0f\x01\x01", 0.8)
        self.assertTrue(link.ready)
        self.assertEqual(transitions, [False, True, False, True])

    def test_state_report(self):
        report = decode(bytes.fromhex("00 9b 00 00 00 06 00 64"))
        self.assertEqual(report["channel"]["channel"], 100)
        self.assertEqual(report["rssi_dbm"], -124)
        self.assertFalse(report["busy"])
        report = decode(bytes.fromhex("00 9b 00 05 81 2b 00 2a"))
        self.assertEqual(report["channel"]["mode"], "captured")
        self.assertTrue(report["busy"])
        self.assertEqual(report["rssi_dbm"], -87)

    def test_live_frames(self):
        # Frames from successful 19200 baud hardware session.
        d = Decoder()
        self.assertEqual(d.feed(bytes.fromhex("16 10 02 01 0e 01 01 10 03 8a 09")), [bytes.fromhex("01 0e 01 01")])
        p, = d.feed(bytes.fromhex("16 10 02 04 02 01 00 00 9b 00 01 00 09 00 01 10 03 a4 4d"))
        self.assertEqual(decode(p[4:])["rssi_dbm"], -121)
        p, = d.feed(bytes.fromhex("16 10 02 04 03 01 00 00 9c 15 00 00 10 03 4c 2a"))
        self.assertEqual(decode(p[4:])["volume"], 21)

    def test_pmr_version(self):
        self.assertEqual(decode(bytes.fromhex("00 9b 01 05 25"))["firmware"], "05.25")

    def test_no_false_scan_capture(self):
        report = decode(bytes.fromhex("00 9b 00 01 00 00 00 2a"))
        self.assertIsNone(report["channel"]["channel"])
        self.assertEqual(report["reported_channel"], 42)


if __name__ == "__main__":
    unittest.main()
