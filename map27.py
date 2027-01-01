"""Minimal single-window MAP27 v1.4 data link, independent of serial I/O."""
from collections import deque

START = b"\x16\x10\x02"
STOP = b"\x10\x03"
LR, LA, LT = 1, 2, 4


def fcs(data):
    """Reflected CRC-16, complemented, low octet first (Appendix A1)."""
    reg = 0xffff
    for byte in data:
        reg ^= byte
        for _ in range(8):
            reg = (reg >> 1) ^ (0xa001 if reg & 1 else 0)
    return (reg ^ 0xffff).to_bytes(2, "little")


def frame(body):
    if len(body) < 4:
        raise ValueError("short header")
    return START + body.replace(b"\x10", b"\x10\x10") + STOP + fcs(body + STOP)


class Decoder:
    def __init__(self):
        self.buffer = bytearray()
        self.rejected = 0

    def feed(self, data):
        self.buffer.extend(data)
        out = []
        while True:
            start = self.buffer.find(START)
            if start < 0:
                # Preserve a split start flag.
                del self.buffer[:-2]
                break
            del self.buffer[:start]
            body = bytearray()
            i = len(START)
            bad = False
            consumed = False
            while i < len(self.buffer):
                b = self.buffer[i]
                if b == 0x10:
                    if i + 1 >= len(self.buffer):
                        break
                    nxt = self.buffer[i + 1]
                    if nxt == 0x03:
                        if i + 4 > len(self.buffer):
                            break
                        if len(body) >= 4 and self.buffer[i+2:i+4] == fcs(body + STOP):
                            out.append(bytes(body))
                        else:
                            self.rejected += 1
                        del self.buffer[:i+4]
                        consumed = True
                        break
                    if nxt != 0x10:
                        bad = True
                        break
                    i += 1
                body.append(b)
                i += 1
                if len(body) > 4100:
                    bad = True
                    break
            if bad:
                self.rejected += 1
                del self.buffer[0]
            elif not consumed:
                break
        return out


class Link:
    """Window one, immediate ACKs; monotonic time and callbacks injected."""
    def __init__(self, send, receive, transition, *, n1=15, t1=1.5):
        self.send = send
        self.receive = receive
        self.transition = transition
        self.n1 = n1
        self.t1 = t1
        self.ready = False
        self.queue = deque()
        self.pending = None
        self.rx = self.tx = 1
        self.credit = 0
        self.retry_at = self.last_rx = self.last_ack = 0.0
        self.attempts = 0
        self.offer = n1
        self.sent_lr = False
        self.establishment_attempts = 0

    def emit(self, body):
        self.send(frame(body))

    def lr(self, now):
        self.emit(bytes((LR, self.offer, 1, 1)))
        self.establishment_attempts += 1
        self.sent_lr = True
        self.retry_at = now + 0.5

    def ack(self, now):
        self.emit(bytes((LA, self.rx, 1, 0)))
        self.last_ack = now

    def reset(self, now, reason="establishing"):
        self.ready = False
        self.queue.clear()
        self.pending = None
        self.rx = self.tx = 1
        self.credit = 0
        self.attempts = 0
        self.offer = self.n1
        self.sent_lr = False
        self.establishment_attempts = 0
        self.transition(False, reason)
        self.lr(now)

    def established(self, now, credit):
        self.ready = True
        self.credit = min(credit, 1)
        self.last_rx = now
        self.ack(now)
        self.transition(True, None)

    def enqueue(self, payload):
        if not self.ready:
            raise RuntimeError("link not ready")
        if not 0 < len(payload) <= 16 * (self.offer + 1):
            raise ValueError("payload exceeds negotiated size")
        if len(self.queue) >= 16:
            raise RuntimeError("application queue full")
        self.queue.append(bytes(payload))

    def retry(self, now):
        if self.attempts >= 10:
            self.reset(now, "acknowledgement timeout")
            return
        self.attempts += 1
        self.emit(self.pending)
        self.retry_at = now + self.t1

    def packet(self, body, now):
        kind, a, b, c = body[:4]
        if kind == LR and len(body) == 4 and b >= 1 and c == 1:
            if self.ready:
                self.reset(now, "peer requested reset")
            chosen = min(a, self.offer)
            if not self.sent_lr or chosen != self.offer:
                self.offer = chosen
                self.lr(now)
            else:
                self.established(now, 0)
            return
        if kind == LA and len(body) == 4 and c == 0:
            if not self.ready:
                if self.sent_lr and a == 1:
                    self.established(now, b)
                return
            self.last_rx = now
            if self.pending is not None and a == self.tx:
                self.pending = None
                self.attempts = 0
            elif self.pending is not None and a == self.pending[1]:
                self.credit = 0
                self.retry(now)
                return
            elif a != self.tx:
                self.reset(now, "invalid acknowledgement sequence")
                return
            self.credit = min(b, 1)
        elif kind == LT and b in (0, 1) and c == 0:
            if not self.ready:
                self.lr(now)
                return
            self.last_rx = now
            if a == self.rx and 4 < len(body) <= 4 + 16 * (self.offer + 1):
                self.rx = (self.rx + 1) % 256
                self.ack(now)
                self.receive(body[4:])
            else:
                self.ack(now)

    def tick(self, now):
        if not self.ready:
            if now >= self.retry_at:
                self.lr(now)
            return
        if now - self.last_rx > 35:
            self.reset(now, "link activity timeout")
            return
        if now - self.last_ack >= 10:
            self.ack(now)
        if self.pending is not None:
            if now >= self.retry_at:
                self.retry(now)
        elif self.credit and self.queue:
            self.pending = bytes((LT, self.tx, 1, 0)) + self.queue.popleft()
            self.tx = (self.tx + 1) % 256
            self.credit = 0
            self.attempts = 0
            self.emit(self.pending)
            self.retry_at = now + self.t1
